"""O LLM roda quando o CONTEÚDO é novo, não quando alguém abre a tela.

A REGRA, nas palavras do fundador
=================================
    "this app shouldn't use llm, unless the first times when warming new iptv
     sources registered recently"
    "não é tirar, é entender a utilidade dele"

Contando as linhas de cache em produção, os sítios de LLM têm DUAS naturezas:

    IPTV#GENRE      537 linhas   por FONTE     -> a regra encaixa exata
    IPTV#CHANDESC   533 linhas   por CANAL     -> idem
    IPTV#LIVEEVENT 1886 linhas   por PROGRAMA  -> a EXCEÇÃO

O classificador de esportes lê TÍTULOS DE PROGRAMA, e o guia rola
continuamente — `refresh_source` já diz "the guide turns over (new
programmes)". Programas novos aparecem para sempre, não só no cadastro.

⚠️ MAS ISSO NÃO O COLOCA NA REQUISIÇÃO. Quem busca e grava esses programas é o
refresh, a cada 3 h. `classify_titles` tinha um único chamador: a requisição do
usuário. O trabalho estava do lado errado da linha.

O cache global já provava o desenho: 1.886 títulos, dos quais 1.395 são
NEGATIVOS (filler de estúdio nunca reclassificado), compartilhados entre TODOS
os usuários.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import live_now, refresher


class TestOAquecimentoAconteceNoRefresh:
    @pytest.mark.asyncio
    async def test_o_refresh_classifica_o_guia(self, monkeypatch) -> None:
        """⚠️ O CERNE: depois de gravar programas novos, o refresh aquece."""
        aquecidas: list[str] = []

        async def _warm(source_id: str, _now: int) -> list[dict]:
            aquecidas.append(source_id)
            return []

        monkeypatch.setattr(live_now, "live_now_for_source", _warm)

        await _roda_o_trecho_final(programme_count=120, guide_unchanged=False, monkeypatch=monkeypatch)

        assert aquecidas == ["s1"], (
            "o refresh gravou programas novos e não classificou o guia — a "
            "conta do LLM volta para a requisição do usuário"
        )

    @pytest.mark.asyncio
    async def test_guia_INALTERADO_nao_reclassifica(self, monkeypatch) -> None:
        """⚠️ O PORTÃO QUE JÁ EXISTE E FUNCIONA.

        Com `guide_unchanged`, o bloco de EPG do refresh nem roda — o guia é
        byte-idêntico ao da última vez. Reclassificar aqui seria pagar de novo,
        a cada 3 h, por um conteúdo que não mudou.
        """
        aquecidas: list[str] = []

        async def _warm(source_id: str, _now: int) -> list[dict]:
            aquecidas.append(source_id)
            return []

        monkeypatch.setattr(live_now, "live_now_for_source", _warm)

        await _roda_o_trecho_final(programme_count=120, guide_unchanged=True, monkeypatch=monkeypatch)

        assert aquecidas == [], (
            "reclassificou um guia inalterado — custo de LLM recorrente por "
            "conteúdo idêntico, a cada varredura"
        )

    @pytest.mark.asyncio
    async def test_fonte_SEM_guia_nao_aquece(self, monkeypatch) -> None:
        """⚠️ A FONTE PEQUENA, que é a maioria.

        M3U live-only sem XMLTV e stalker (que não tem XMLTV em v1) escrevem
        `programme_count = 0`. Não há título nenhum para classificar, e chamar
        assim mesmo gastaria uma leitura de canais + uma de EPG por nada.
        """
        aquecidas: list[str] = []

        async def _warm(source_id: str, _now: int) -> list[dict]:
            aquecidas.append(source_id)
            return []

        monkeypatch.setattr(live_now, "live_now_for_source", _warm)

        await _roda_o_trecho_final(programme_count=0, guide_unchanged=False, monkeypatch=monkeypatch)

        assert aquecidas == []


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_uma_falha_no_aquecimento_nao_derruba_o_import(
        self, monkeypatch
    ) -> None:
        """⚠️ O IMPORT É O PRODUTO; o aquecimento é um bônus.

        Uma falha aqui (Bedrock fora, throttle) não pode transformar um
        cadastro bem-sucedido em erro na cara do usuário. O custo real de
        pular é pequeno e temporário: o trilho de esportes fica sem cards até a
        próxima varredura, e `_compute_source` já descarta o não classificado.
        """
        async def _explode(_sid: str, _now: int):
            raise RuntimeError("bedrock fora do ar")

        monkeypatch.setattr(live_now, "live_now_for_source", _explode)

        # Não pode levantar.
        await _roda_o_trecho_final(programme_count=120, guide_unchanged=False, monkeypatch=monkeypatch)

    def test_o_aquecimento_e_AWAITED_nunca_create_task(self) -> None:
        """⚠️ A CLASSE DE BUG QUE ESTE REPOSITÓRIO JÁ PAGOU CINCO VEZES.

        O serviço roda atrás do Lambda Web Adapter, que CONGELA o ambiente
        assim que a resposta é liberada. Uma tarefa solta no fim de um handler
        é suspensa e perdida — `tests/shared/test_deferred_work.py` documenta
        os casos, e o mais recente (a revalidação dos rails) ficou 44 DIAS sem
        rodar sem que nada acusasse.

        E também não pode ser `wait_for`: a classificação grava no fim, então
        um prazo descartaria chamadas de LLM já pagas. O trabalho é limitado
        ANTES de começar, pela própria seleção de `_compute_source`.
        """
        import inspect

        fonte = inspect.getsource(refresher._cache_channels)
        codigo = "\n".join(
            l for l in fonte.split("\n") if not l.strip().startswith("#")
        )
        assert "create_task" not in codigo and "ensure_future" not in codigo, (
            "o aquecimento virou tarefa solta — no Lambda ela nunca roda, e "
            "nada registra a diferença"
        )
        assert "wait_for" not in codigo, (
            "um prazo aqui descarta classificações já pagas ao LLM sem gravar "
            "nenhuma"
        )


class _Canal:
    """O mínimo que `_cache_channels` lê de um canal."""

    def __init__(self, i: int) -> None:
        self.name = f"Canal {i}"
        self.tvg_id = f"c{i}"
        self.group = "Esportes"
        self.url = f"http://x/{i}"
        self.logo = None
        self.alt_urls: list[str] = []
        self.tv_archive = False
        self.tv_archive_days = 0


async def _roda_o_trecho_final(
    *, programme_count: int, guide_unchanged: bool, monkeypatch
) -> None:
    """Chama a FUNÇÃO REAL, isolando só o que sai do processo.

    ⚠️ A PRIMEIRA VERSÃO DESTE HELPER COPIAVA O `if` DE PRODUÇÃO, e por isso
    não testava nada: a cópia continuaria verde com o código real deletado.
    Um teste que reimplementa o que mede só prova que eu sei escrever o mesmo
    `if` duas vezes.
    """
    existente = {"bodyHash": "hash-antigo", "channelCount": 3}
    if guide_unchanged:
        # O portão real: mesmo xmltvHash E já havia programas gravados.
        existente = {**existente, "xmltvHash": "xml-igual", "programmeCount": 99}

    async def _meta(_sid: str):
        return existente

    async def _classify(chaves):
        return {}

    async def _write_channels(*_a, **_k):
        return 3

    async def _prune(*_a, **_k):
        return 0

    async def _write_programmes(_sid, gen):
        for _ in gen:      # consome o gerador como o código real faz
            pass
        return programme_count

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(refresher, "get_source_meta", _meta)
    # ⚠️ `classify_groups` (e o aquecimento) são importados DENTRO da função,
    # então não existem como atributo do módulo do refresher — isolar ali
    # levanta `AttributeError`. É o mesmo motivo pelo qual os testes remendam
    # `live_now.live_now_for_source`, e não um nome no refresher: um remendo
    # em nome inexistente é a forma silenciosa de um teste parar de testar.
    from hearqa_ai.iptv import genre as _genre
    monkeypatch.setattr(_genre, "classify_groups", _classify)
    monkeypatch.setattr(refresher, "write_channels", _write_channels)
    monkeypatch.setattr(refresher, "prune_stale_channels", _prune)
    monkeypatch.setattr(refresher, "write_programmes", _write_programmes)
    monkeypatch.setattr(refresher, "upsert_source_meta", _noop)
    monkeypatch.setattr(refresher, "set_import_progress", _noop)

    await refresher._cache_channels(
        "s1",
        user_id="u1",
        channels=[_Canal(i) for i in range(3)],
        xml_body=None if guide_unchanged else b"<tv></tv>",
        has_xmltv=not guide_unchanged,
        stored_m3u="http://x/list.m3u",
        stored_xmltv=None,
        source_kind="m3u",
        scrub_secret=None,
        access="server",
        body_hash="hash-novo",
        xmltv_hash="xml-igual" if guide_unchanged else "xml-novo",
    )
