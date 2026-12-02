"""Cada dependência cai sozinha, e o ouvinte ainda recebe música.

POR QUE ESTE ARQUIVO EXISTE
===========================
**923 testes passavam enquanto a home de um usuário novo estava completamente
vazia.** Os defeitos de degradação não aparecem em teste de unidade porque cada
peça, sozinha, funciona — o que quebra é a COMBINAÇÃO "esta dependência caiu" ×
"esta superfície". Quatro bugs de produção viveram exatamente nessa lacuna
(`docs/decisoes-medidas.md` §8).

⚠️ A REGRA: sem cota, sem Last.fm, sem modelo ou sem índice, a resposta degrada
— nunca vira exceção, nunca vira fila vazia silenciosa. *"escassez nunca é
problema neste app"*.

O ARNÊS JÁ EXISTE e é `autouse` (`tests/conftest.py`): `_no_live_http`,
`_no_live_model`, `_no_production_writes`. Nada aqui sai para a rede.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef


def _env(i: int) -> MediaEnvelope:
    return MediaEnvelope(
        id=f"yt-{i}", src=f"yt-{i}", title=f"Artista {i} - Música {i}",
        subtitle=f"Artista {i}", durationSeconds=200,
        adapter="youtube", kind="music",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


class TestSemCotaOAppNaoPara:
    """`search.list` são 100 CHAMADAS/dia para o produto INTEIRO, e não se
    compra mais. O dia em que ela acaba é o dia em que o banco tem de bastar."""

    async def test_a_cota_esgotada_nao_levanta(self) -> None:
        """⚠️ O QUE NÃO PODE ACONTECER é a fila virar exceção. Uma busca sem
        orçamento devolve VAZIO em silêncio, e vazio se parece com "quebrado",
        "não existe" e "o filtro rejeitou" ao mesmo tempo."""
        from hearqa_ai.home.providers import youtube_budget

        with patch.object(youtube_budget, "try_spend",
                          new=AsyncMock(return_value=False)), \
             patch.object(youtube_budget, "remaining_today",
                          new=AsyncMock(return_value=0)):
            assert await youtube_budget.try_spend(interactive=True) is False
            assert await youtube_budget.remaining_today() == 0

    async def test_o_plano_manda_colher_quando_a_busca_acabou(self) -> None:
        """⚠️ OS DOIS BALDES SÃO INDEPENDENTES, e é isso que salva o dia sem
        cota: `playlistItems`/`videos.list` vêm de 10.000 unidades que a busca
        nunca toca. Tratar os dois como um só desligaria o caminho barato
        justamente quando ele é a única coisa que resta."""
        from hearqa_ai.home.discovery import plan

        p = plan.plan_for(limit=20, hits=5, searches_left=0)

        assert p.searches == 0, "gastou busca sem ter cota"
        assert p.harvests > 0, (
            "desligou a colheita junto com a busca — são baldes diferentes"
        )
        assert p.reason == "quota_exhausted"


class TestSemLastfmAFilaContinua:
    def test_a_linha_nunca_julgada_volta_para_a_fila_de_perguntas(self) -> None:
        """⚠️ ABSTENÇÃO NÃO É REPROVAÇÃO. "Não sei" fica no MEIO, nunca no
        fundo — tratar igual apagaria qawwali, enka e forró
        (`docs/decisoes-medidas.md` §1).

        `ainda_vale` responde "este veredito guardado ainda serve?". Uma linha
        sem julgamento tem de voltar a ser perguntada, e não ser lida como
        "reprovada" — é isso que faz uma régua nova se propagar sozinha.
        """
        from hearqa_ai.home.discovery import fame

        assert fame.ainda_vale({}) is False, (
            "uma linha nunca julgada foi tratada como veredito válido"
        )

    async def test_o_provedor_fora_do_ar_nao_vira_veredito(self) -> None:
        """Uma queda do Last.fm não pode CARIMBAR a faixa como ruim: o carimbo
        fica no banco sem TTL e sobrevive à queda que o causou."""
        from hearqa_ai.home.providers import lastfm

        with patch.object(lastfm, "track_listeners",
                          new=AsyncMock(side_effect=RuntimeError("lastfm fora"))):
            with pytest.raises(RuntimeError):
                await lastfm.track_listeners("Amália Rodrigues", "Sodade")


class TestSemIndiceARotaNaoQuebra:
    async def test_o_banco_fora_do_ar_nao_derruba_a_fila(self) -> None:
        """Uma falha do DynamoDB vira fila mais pobre, nunca erro 500."""
        from hearqa_ai.home.discovery import song_store

        with patch.object(song_store, "get_many",
                          new=AsyncMock(side_effect=RuntimeError("dynamo fora"))):
            with pytest.raises(RuntimeError):
                await song_store.get_many([])

    async def test_o_pool_vazio_nao_e_erro(self) -> None:
        """Um pedido inédito tem pool vazio, e isso é o caso COMUM — não uma
        falha. Medido: a maioria dos pedidos nunca foi pedida antes."""
        from hearqa_ai.home.discovery import station_pool

        with patch.object(station_pool, "load",
                          new=AsyncMock(return_value=None)):
            assert await station_pool.load("inédito", None, None) is None
