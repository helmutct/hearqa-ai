"""O trilho de esportes da Home levava 22 segundos.

MEDIDO no navegador, contra produção, numa carga real da tela inicial:

    /v1/iptv/live-now .......... 22.297 ms
    /v1/auth/refresh ...........  1.073 ms
    /v1/iptv/sources/…/epg .....    991 ms
    /v1/prefs/content ..........    684 ms
    /v1/catalog/rails ..........    421 ms
    (todos os outros) .......... < 500 ms

Um endpoint 22× mais lento que o segundo colocado. Duas causas independentes:

1. O CACHE POR FONTE MORRIA EM 10 MINUTOS, e o aquecimento acontece a cada
   ~6-9 h. Medido no CloudWatch: `iptv_livenow_warmed` apareceu 4 vezes em 7
   dias — correto, porque o gate é "só quando o guia MUDOU". Mas com TTL de 600 s
   o aquecimento cobria os primeiros 10 min de uma janela de 7 h: ~97% das
   aberturas da Home repagavam a varredura de EPG + a classificação.

   ⚠️ E O TTL NEM ERA A DEFESA CONTRA GUIA VELHO — a chave já inclui o
   `bodyHash`. O que ele realmente protegia era o campo derivado `state`
   (live/upcoming/final), que envelhece. `_state` é uma função PURA de
   `(start, stop, now)`, então recalculá-la na leitura resolve isso por
   microssegundos e libera o cache para viver o intervalo entre refreshes.

2. OS LOTES DE LLM CORRIAM EM SÉRIE. 80 canais × 9 h ≈ 400-700 títulos, em
   lotes de 30 = 14-24 chamadas, uma após a outra.

   ⚠️ O MESMO DEFEITO, NO MESMO ARQUIVO, já tinha sido corrigido no laço de
   `team_aliases` — cujo comentário registra a medição: 4289 ms → 332 ms. Um
   `await` em série foi corrigido num laço e deixado no outro.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from hearqa_ai.iptv import live_now


class TestOCacheSobreviveEntreDoisRefreshes:
    def test_o_ttl_nao_passa_da_janela_do_blob(self) -> None:
        """⚠️ O TESTE QUE FALTAVA, e a ausência dele deixou passar um bug que
        ESVAZIOU a fileira de esportes.

        Eu tinha posto 12 h aqui, com uma asserção que só exigia `>= 6h`. Mas o
        blob não é "a lista de eventos": `_compute_source` FILTRA pela janela
        `(-3h, +6h)` no instante em que computa. Passado `_WINDOW_FWD`, o fim do
        blob encontra o início da janela nova e a interseção é VAZIA — a fileira
        some da tela. Relatado como *"ontem abria com evento na primeira linha,
        não mostra mais"*.

        O teto não é uma preferência: é uma propriedade da janela.
        """
        assert live_now._RESULT_TTL < live_now._WINDOW_FWD, (
            f"TTL de {live_now._RESULT_TTL}s contra uma janela para frente de "
            f"{live_now._WINDOW_FWD}s: um blob desse idade não tem NENHUM evento "
            "válido para a hora em que é servido, e a fileira de esportes some"
        )

    def test_o_ttl_ainda_evita_recomputar_a_cada_abertura(self) -> None:
        """⚠️ A FRONTEIRA DO OUTRO LADO. O valor anterior — 600 s — fazia ~97%
        das aberturas repagarem a varredura de EPG + LLM (medido: 22 s no
        endpoint). Corrigir o teto não pode reintroduzir aquilo."""
        assert live_now._RESULT_TTL >= 30 * 60, (
            f"TTL de {live_now._RESULT_TTL}s é curto demais — volta a recomputar "
            "em quase toda abertura da Home, que era o defeito dos 22s"
        )

    def test_o_estado_e_recalculado_na_leitura(self) -> None:
        """⚠️ É ISTO QUE PERMITE O TTL LONGO. Sem recalcular, um cache de 12 h
        serviria "ao vivo" para um jogo que terminou há horas."""
        agora = 1_000_000
        eventos = [
            {"start": agora - 3600, "stop": agora + 3600, "state": "upcoming", "title": "acontecendo"},
            {"start": agora + 7200, "stop": agora + 10800, "state": "live", "title": "ainda vem"},
            # ⚠️ `tv_archive` é o que mantém um jogo ENCERRADO na lista: sem
            # catch-up ele seria um cartão morto, e `_compute_source` já o
            # descarta. O teste tinha de modelar isso, senão media outra coisa.
            {"start": agora - 7200, "stop": agora - 3600, "state": "live",
             "title": "terminou", "tv_archive": True},
        ]
        out = live_now._refresh_states(eventos, agora)
        por_titulo = {e["title"]: e["state"] for e in out}
        assert por_titulo["acontecendo"] == "live", "um jogo em andamento não foi marcado ao vivo"
        assert por_titulo["ainda vem"] == "upcoming", "um jogo futuro ficou marcado como ao vivo"
        assert por_titulo["terminou"] == "final", "um jogo encerrado continuou ao vivo"

    def test_o_que_saiu_da_janela_e_descartado(self) -> None:
        """A janela DESLIZA. Um resultado de 12 h atrás contém jogos que já
        saíram dela pelos dois lados."""
        agora = 1_000_000
        eventos = [
            {"start": agora - 100, "stop": agora + 100, "state": "live", "title": "dentro"},
            {"start": agora - 99999, "stop": agora - 4 * 3600, "state": "final", "title": "velho demais"},
            {"start": agora + 7 * 3600, "stop": agora + 8 * 3600, "state": "upcoming", "title": "longe demais"},
        ]
        titulos = [e["title"] for e in live_now._refresh_states(eventos, agora)]
        assert titulos == ["dentro"], f"a janela não foi respeitada: {titulos}"

    def test_encerrado_sem_catchup_e_descartado(self) -> None:
        """⚠️ A REGRA QUE EU QUASE PERDI. `_compute_source` descarta um jogo
        encerrado quando o canal não tem catch-up — seria um cartão que não dá
        para assistir. Com o cache vivendo 12 h em vez de 10 min, uma cópia que
        não aplicasse essa regra acumularia jogos mortos ao longo do dia."""
        agora = 1_000_000
        eventos = [
            {"start": agora - 7200, "stop": agora - 60, "title": "sem catchup"},
            {"start": agora - 7200, "stop": agora - 60, "title": "com catchup", "tv_archive": True},
        ]
        titulos = [e["title"] for e in live_now._refresh_states(eventos, agora)]
        assert titulos == ["com catchup"], f"cartão morto sobreviveu: {titulos}"

    def test_a_ordem_e_preservada(self) -> None:
        """Ao vivo primeiro, depois os próximos, depois os encerrados — a mesma
        ordenação de `_compute_source`, senão o cache serve uma tela diferente
        da que a primeira carga mostrou."""
        agora = 1_000_000
        eventos = [
            {"start": agora - 7200, "stop": agora - 60, "state": "x", "title": "final",
             "tv_archive": True},
            {"start": agora + 3600, "stop": agora + 7200, "state": "x", "title": "proximo"},
            {"start": agora - 60, "stop": agora + 60, "state": "x", "title": "aovivo"},
        ]
        titulos = [e["title"] for e in live_now._refresh_states(eventos, agora)]
        assert titulos == ["aovivo", "proximo", "final"], f"ordem errada: {titulos}"


class TestOsLotesDeLlmNaoRodamEmSerie:
    @pytest.mark.asyncio
    async def test_os_lotes_correm_em_paralelo(self, monkeypatch) -> None:
        """⚠️ O TESTE MEDE CONCORRÊNCIA REAL, não a presença de `gather`.

        Cada chamada falsa registra quantas estavam em voo ao mesmo tempo. Em
        série o pico é 1; em paralelo é > 1. É a diferença que o usuário sente.
        """
        em_voo = 0
        pico = 0

        class _Fake:
            async def run(self, _prompt: str):
                nonlocal em_voo, pico
                em_voo += 1
                pico = max(pico, em_voo)
                await asyncio.sleep(0.01)
                em_voo -= 1
                raise RuntimeError("sem saída estruturada — o teste mede o tempo, não o conteúdo")

        monkeypatch.setattr(live_now, "_class_agent", lambda: _Fake())

        titulos = [f"jogo {i}" for i in range(live_now._BATCH * 8)]
        t0 = time.monotonic()
        out = await live_now._classify_llm(titulos)
        gasto = time.monotonic() - t0

        assert pico > 1, (
            f"os {len(titulos) // live_now._BATCH} lotes rodaram em SÉRIE (pico de "
            "concorrência = 1). Com 400-700 títulos isso são 14-24 chamadas de LLM "
            "enfileiradas — os 22s medidos em produção"
        )
        # ⚠️ A PROVA É `pico > 1`, E NÃO O RELÓGIO. A concorrência OBSERVADA
        # (dois lotes vivos ao mesmo tempo) é o que distingue paralelo de
        # série; o tempo de parede mede a máquina. Com a suíte em `-n 8` os
        # workers competem por CPU e uma margem de 60ms sobre um `sleep(0.01)`
        # falha sem que nada tenha regredido — este teste ficou vermelho
        # exatamente assim ao paralelizar a suíte.
        #
        # A folga é generosa DE PROPÓSITO: ela ainda pega o caso real (N lotes
        # em série seriam N x 10ms mais o overhead), e deixa de reprovar por
        # escalonamento.
        assert gasto < 1.0, f"tempo de série, não de paralelo: {gasto:.3f}s"
        assert len(out) == len(titulos), "um lote sumiu no caminho"

    @pytest.mark.asyncio
    async def test_a_concorrencia_tem_teto(self, monkeypatch) -> None:
        """⚠️ NÃO TROCAR LENTIDÃO POR THROTTLING. Não há teto no número de
        títulos, então um `gather` solto dispararia 24+ chamadas simultâneas ao
        Bedrock."""
        pico = 0
        em_voo = 0

        class _Fake:
            async def run(self, _prompt: str):
                nonlocal em_voo, pico
                em_voo += 1
                pico = max(pico, em_voo)
                await asyncio.sleep(0.01)
                em_voo -= 1
                raise RuntimeError("idem")

        monkeypatch.setattr(live_now, "_class_agent", lambda: _Fake())
        await live_now._classify_llm([f"t{i}" for i in range(live_now._BATCH * 20)])
        # ⚠️ TETO ABSOLUTO, não `<= _CLASSIFY_CONCURRENCY`. A primeira versão
        # comparava com a própria constante que a mutação altera — SOBREVIVEU a
        # `_CLASSIFY_CONCURRENCY = 999`, porque 20 <= 999. Uma asserção ancorada
        # no valor configurado só prova que o semáforo funciona, nunca que o
        # valor é sensato. O número aqui vem do risco real (throttling do
        # Bedrock com 24+ chamadas de uma vez), não do código.
        assert pico <= 10, (
            f"{pico} chamadas simultâneas ao Bedrock — com 400-700 títulos isso "
            "dispara dezenas de uma vez e troca lentidão por throttling"
        )
        assert pico > 1, "o semáforo serializou tudo — o ganho sumiu"

    @pytest.mark.asyncio
    async def test_um_lote_que_falha_nao_derruba_os_outros(self, monkeypatch) -> None:
        """O comportamento da versão em série tinha de ser preservado: o `except`
        era por lote, e os títulos daquele lote caíam em `_empty_class()`."""
        chamadas = 0

        class _Fake:
            async def run(self, _prompt: str):
                nonlocal chamadas
                chamadas += 1
                raise RuntimeError("estourou")

        monkeypatch.setattr(live_now, "_class_agent", lambda: _Fake())
        titulos = [f"t{i}" for i in range(live_now._BATCH * 3)]
        out = await live_now._classify_llm(titulos)
        assert chamadas == 3, "nem todos os lotes foram tentados"
        assert len(out) == len(titulos), "títulos sumiram quando o lote falhou"
        assert all(v["is_event"] is False for v in out.values()), (
            "um lote que falhou não caiu em `_empty_class()`"
        )


class TestUmBlobQueNaoServeMaisEHONESTAMENTERECOMPUTADO:
    """⚠️ O TTL SOZINHO NÃO BASTA, e supor que bastava foi o erro.

    Um blob DENTRO do prazo ainda pode não ter nada para a hora atual: a janela
    deslizou, ou foi uma madrugada sem jogos. Servir vazio nesse caso faz a
    fileira desaparecer — indistinguível de "não há esportes agora".
    """

    def test_releitura_vazia_dispara_recomputo(self, monkeypatch) -> None:
        import asyncio

        agora = 1_000_000
        # Um blob VÁLIDO (dentro do TTL, mesmo bodyHash) cujos eventos já saíram
        # da janela — exatamente o estado encontrado em produção: computado às
        # 02:00, lido às 12:00.
        velho = json.dumps([
            {"start": agora - 40000, "stop": agora - 36000, "state": "live", "title": "acabou"},
        ])
        recomputou = []

        async def _meta(_sid):
            return {"bodyHash": "h"}

        async def _get(_pk, _sk):
            return {"expiresAt": agora + 600, "bodyHash": "h", "eventsJson": velho}

        async def _compute(_sid, _now):
            recomputou.append(True)
            return [{"start": _now - 60, "stop": _now + 60, "state": "live", "title": "agora"}]

        async def _noop(*_a, **_k):
            return None

        monkeypatch.setattr(live_now, "get_source_meta", _meta)
        monkeypatch.setattr(live_now, "get_item", _get)
        monkeypatch.setattr(live_now, "_compute_source", _compute)
        monkeypatch.setattr(live_now, "put_item", _noop)
        monkeypatch.setattr(live_now, "_persist_events", _noop)

        out = asyncio.run(live_now.live_now_for_source("s1", agora))

        assert recomputou, (
            "o blob dentro do TTL ficou vazio na releitura e NÃO foi recomputado "
            "— a fileira de esportes some da tela"
        )
        assert [e["title"] for e in out] == ["agora"], "não devolveu o resultado recomputado"

    def test_blob_util_NAO_recomputa(self, monkeypatch) -> None:
        """⚠️ A FRONTEIRA: um blob que ainda serve não pode disparar a varredura
        cara. Sem esta asserção, "recomputar quando vazio" viraria "recomputar
        sempre" sem ninguém notar."""
        import asyncio

        agora = 1_000_000
        bom = json.dumps([
            {"start": agora - 60, "stop": agora + 3600, "state": "upcoming", "title": "rolando"},
        ])
        recomputou = []

        async def _meta(_sid):
            return {"bodyHash": "h"}

        async def _get(_pk, _sk):
            return {"expiresAt": agora + 600, "bodyHash": "h", "eventsJson": bom}

        async def _compute(_sid, _now):
            recomputou.append(True)
            return []

        monkeypatch.setattr(live_now, "get_source_meta", _meta)
        monkeypatch.setattr(live_now, "get_item", _get)
        monkeypatch.setattr(live_now, "_compute_source", _compute)

        out = asyncio.run(live_now.live_now_for_source("s1", agora))
        assert not recomputou, "recomputou apesar de o blob ainda servir — o custo de 22s volta"
        assert [e["title"] for e in out] == ["rolando"]
        assert out[0]["state"] == "live", "o state não foi recalculado na leitura"
