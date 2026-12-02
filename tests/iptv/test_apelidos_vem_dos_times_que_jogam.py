"""Perguntar "passa o jogo do mengão" era uma chamada de LLM ilimitada.

O DEFEITO
=========
`find_live_game` expandia os apelidos da FRASE do usuário::

    aliases = {a for a in await team_aliases(q) if a}

`team_aliases` guarda em `IPTV#TEAMALIAS` com chave `fold_text(frase)`. Então
"flamengo", "o jogo do Flamengo" e "passa o jogo do mengão" são TRÊS linhas
para um único time — e cada frase inédita é uma chamada de modelo BLOQUEANTE
dentro de um turno de conversa (763-1110 ms medidos por time não cacheado).

⚠️ E O CACHE NUNCA CONVERGE, porque cresce com as MANEIRAS DE PERGUNTAR, que
são infinitas. Não é um cache que esquenta; é um que incha.

A RESPOSTA JÁ ESTAVA EM MÃOS
============================
`events` traz `side_a`/`side_b` já classificados e em cache global
(`IPTV#LIVEEVENT`). Os times que PODEM casar são exatamente os que estão no ar
— conjunto pequeno, conhecido e quente. Perguntar por eles troca uma chamada
ilimitada por leituras limitadas pela grade.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import live_now as L


class TestAFraseNaoViraChaveDeCache:
    @pytest.mark.asyncio
    async def test_uma_frase_INEDITA_nao_expande_a_pergunta(self, monkeypatch) -> None:
        """⚠️ O CERNE: o que for perguntado ao `team_aliases` tem de ser um
        TIME, nunca a frase crua."""
        perguntados = _instrumenta(monkeypatch, eventos=[_jogo("Flamengo", "Vasco")])

        await L.find_live_game("u1", "passa aí o jogo do mengão agora")

        assert "passa ai o jogo do mengao agora" not in perguntados, (
            "a FRASE do usuário virou chave de cache — cada maneira de "
            "perguntar vira uma linha nova e uma chamada de modelo"
        )
        assert all(p in ("flamengo", "vasco") for p in perguntados), (
            f"perguntou algo que não é um time da grade: {perguntados}"
        )

    @pytest.mark.asyncio
    async def test_o_nome_DIRETO_nao_gasta_nada(self, monkeypatch) -> None:
        """O caso mais comum tem de ser grátis: se a pergunta já casa com um
        lado por substring, não há o que expandir."""
        perguntados = _instrumenta(monkeypatch, eventos=[_jogo("Flamengo", "Vasco")])

        achado = await L.find_live_game("u1", "flamengo")

        assert achado is not None, "não achou o jogo pelo nome direto"
        assert perguntados == [], (
            f"gastou consulta de apelidos com um casamento direto: {perguntados}"
        )

    @pytest.mark.asyncio
    async def test_um_APELIDO_ainda_encontra_o_jogo(self, monkeypatch) -> None:
        """⚠️ O VALOR QUE NÃO PODE SER PERDIDO. A expansão existe porque
        "mengão" e "Clube de Regatas do Flamengo" são o mesmo time — trocar a
        origem dos apelidos não pode custar essa capacidade."""
        _instrumenta(
            monkeypatch,
            eventos=[_jogo("Clube de Regatas do Flamengo", "Vasco")],
            apelidos={"clube de regatas do flamengo": ["mengao", "flamengo"]},
        )

        achado = await L.find_live_game("u1", "mengao")

        assert achado is not None, (
            "o apelido deixou de encontrar o jogo — a expansão multilíngue é a "
            "razão de este módulo não usar regex"
        )
        assert achado["side_a"] == "Clube de Regatas do Flamengo"


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_competicao_continua_casando_pela_frase(self, monkeypatch) -> None:
        """⚠️ "champions", "nba", "wimbledon" NÃO são times e não têm tabela de
        apelidos. Se o casamento passasse a exigir um time, perguntar por uma
        competição pararia de funcionar."""
        _instrumenta(monkeypatch, eventos=[_jogo("Real Madrid", "Bayern",
                                                 competicao="Champions League")])

        achado = await L.find_live_game("u1", "champions")

        assert achado is not None, (
            "perguntar pela competição parou de encontrar — só times ganharam "
            "casamento"
        )

    @pytest.mark.asyncio
    async def test_o_TITULO_ainda_encontra_quando_os_lados_estao_vazios(
        self, monkeypatch
    ) -> None:
        """⚠️ CLASSIFICAÇÃO PARCIAL É NORMAL, e a versão antiga cobria isto de
        graça porque casava a frase contra `title` junto com os lados.

        O classificador devolve `side_a`/`side_b` vazios quando não consegue
        separar os competidores (mojibake severo, formato inesperado) — mas o
        título cru ainda contém o nome. Se o casamento passasse a exigir os
        lados preenchidos, esses jogos sumiriam da busca sem nada indicar.
        """
        _instrumenta(monkeypatch, eventos=[{
            **_jogo("", ""), "title": "Flamengo x Vasco - Brasileirao",
        }])

        assert await L.find_live_game("u1", "flamengo") is not None, (
            "um evento com lados vazios deixou de ser encontrado pelo título — "
            "classificação parcial é comum e o nome ainda está lá"
        )

    @pytest.mark.asyncio
    async def test_grade_GRANDE_tem_teto_de_consultas(self, monkeypatch) -> None:
        """⚠️ O TRABALHO É LIMITADO ANTES DE COMEÇAR, nunca por prazo.

        Sem teto, uma grade com centenas de partidas viraria centenas de
        leituras (e, para times inéditos, de chamadas de modelo) num turno de
        conversa. Um `wait_for` não serviria: descartaria expansões já pagas.
        """
        muitos = [_jogo(f"Time A{i}", f"Time B{i}") for i in range(60)]
        perguntados = _instrumenta(monkeypatch, eventos=muitos)

        await L.find_live_game("u1", "uma pergunta que nao casa com ninguem")

        assert len(perguntados) <= L._ALIAS_SIDES_MAX, (
            f"consultou {len(perguntados)} times numa grade de 120 lados — sem "
            "teto, uma grade grande trava o turno de conversa"
        )

    @pytest.mark.asyncio
    async def test_sem_eventos_devolve_None_sem_perguntar_nada(
        self, monkeypatch
    ) -> None:
        perguntados = _instrumenta(monkeypatch, eventos=[])

        assert await L.find_live_game("u1", "flamengo") is None
        assert perguntados == []


def _jogo(a: str, b: str, *, competicao: str = "Brasileirão") -> dict:
    return {
        "channel_id": "c1", "channel_name": "Canal", "logo": None,
        "title": f"{a} x {b}", "sport": "soccer", "side_a": a, "side_b": b,
        "competition": competicao, "start": 0, "stop": 0, "state": "live",
        "stream_id": None, "tv_archive": False, "is_team_match": False,
    }


def _instrumenta(monkeypatch, *, eventos: list[dict], apelidos: dict | None = None):
    """Conta O QUE foi perguntado ao `team_aliases` — o número sozinho não
    distingue "perguntou o time" de "perguntou a frase", que é o defeito."""
    perguntados: list[str] = []
    tabela = apelidos or {}

    async def _fontes(_user_sub: str):
        return [{"sourceId": "s1"}]

    async def _por_fonte(_sid: str, _now: int):
        return eventos

    async def _aliases(termo: str):
        chave = L._norm(termo)
        perguntados.append(chave)
        return tabela.get(chave, [chave])

    monkeypatch.setattr(L, "list_user_sources", _fontes)
    monkeypatch.setattr(L, "live_now_for_source", _por_fonte)
    monkeypatch.setattr(L, "team_aliases", _aliases)
    return perguntados
