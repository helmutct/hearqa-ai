"""`play_media` toca o VENCEDOR de `find_all`, não o primeiro candidato.

⚠️ ESTE TESTE EXISTE PORQUE A MUTAÇÃO SOBREVIVEU. Até 2026-12 a tool tinha dois
braços — a biblioteca VOD do usuário (via IPTV) e o catálogo — e a regra de qual
vencia era exercitada de lado, pelos testes da Alexa que montavam um VOD. O IPTV
saiu, o braço VOD saiu, aqueles testes perderam o sujeito e foram removidos — e
a escolha do vencedor ficou **sem nenhuma guarda**.

Prova: trocar

    chosen = winner or (candidates[0] if candidates else None)

por

    chosen = (candidates[0] if candidates else None) or winner

deixava os 2268 testes VERDES. É o ponto-de-chamada livre que o ciclo descreve:
a ordenação é medida dentro de `find_all`, e ninguém prendia o que a tool faz
com o resultado. Um `find_all` que ordena certo não adianta se quem chama pega
outro item da lista.
"""

from __future__ import annotations

import json

import pytest


def _env(id_: str, titulo: str):
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    return MediaEnvelope(
        id=id_, src=id_, title=titulo, subtitle="Artista",
        durationSeconds=200, adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestOVencedorDeFindAllEOQueToca:
    @pytest.mark.asyncio
    async def test_o_vencedor_ganha_do_primeiro_candidato(self, monkeypatch) -> None:
        """O caso que a mutação explorava: os dois existem e são DIFERENTES."""
        from hearqa_ai.home import chat_tools

        vencedor = _env("certo", "A que o ranking escolheu")
        outro = _env("errado", "A que estava no topo da lista")

        async def _find_all(*_a, **_kw):
            return vencedor, [outro]

        monkeypatch.setattr(chat_tools, "find_all", _find_all)
        out = await chat_tools.execute_play_media("u1", {"query": "x"})

        envelope = out["action"]["envelope"]  # type: ignore[index]
        assert envelope["id"] == "certo", (
            "a tool tocou o primeiro candidato em vez do vencedor do ranking — "
            "a ordem medida em `find_all` não chegou ao tocador"
        )

    @pytest.mark.asyncio
    async def test_sem_vencedor_o_primeiro_candidato_serve(self, monkeypatch) -> None:
        """A outra metade do `or`: sem vencedor, NÃO se devolve "não achei"
        tendo candidato na mão — era o que a versão com um braço só perdia de
        vista."""
        from hearqa_ai.home import chat_tools

        async def _find_all(*_a, **_kw):
            return None, [_env("unico", "O único que sobrou")]

        monkeypatch.setattr(chat_tools, "find_all", _find_all)
        out = await chat_tools.execute_play_media("u1", {"query": "x"})

        assert out["action"]["envelope"]["id"] == "unico"  # type: ignore[index]

    @pytest.mark.asyncio
    async def test_sem_nada_devolve_nao_achei_sem_inventar(self, monkeypatch) -> None:
        """Nada para tocar tem de sair como `found: false` — nunca uma ação de
        play com envelope vazio, que o cliente tentaria reproduzir."""
        from hearqa_ai.home import chat_tools

        async def _find_all(*_a, **_kw):
            return None, []

        monkeypatch.setattr(chat_tools, "find_all", _find_all)
        out = await chat_tools.execute_play_media("u1", {"query": "x"})

        assert out.get("action") is None
        corpo = json.loads(str(out["content"]))
        assert corpo["found"] is False
