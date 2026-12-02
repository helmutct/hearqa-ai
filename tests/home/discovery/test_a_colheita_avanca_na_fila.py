"""A varredura de colheita ANDA na fila, em vez de girar nos mesmos três.

⚠️ MEDIDO NA PRIMEIRA CORRIDA REAL DESTE BANCO. A varredura existia, nunca
havia rodado aqui, e rodou assim:

    1ª execução   considerou 3, colheu 1, 21 faixas
    2ª execução   considerou 3, colheu 1,  7 faixas
    3ª a 5ª       considerou 3, colheu 0,  0 faixas

Com **17 canais livres mais abaixo na lista**. Dois defeitos somados:

1. `shallow_channels` é pura e não sabe o que já foi colhido; `run_sweep`
   cortava os `MAX_CHANNELS_PER_RUN` primeiros ANTES de consultar a reclamação,
   então pegava sempre os mesmos três.
2. Os dois primeiros eram canais **`- Topic`** — os que o YouTube gera
   automaticamente para um artista e que **não têm playlist de uploads**. A
   derivação `UC…` → `UU…` aponta para nada e a API devolve **404**. Como o
   canal "não rendeu", `release_harvest_claim` o devolvia à fila, e a execução
   seguinte tentava os mesmos dois.

Medido: **12 dos 35** canais rasos deste banco são `- Topic`.

⚠️ E O `- Topic` É MANTIDO DE PROPÓSITO (§2.4: tirar o sufixo subia o falso
negativo), então o conserto não é limpar o nome — é distinguir "vazio desta
vez" de "nunca será enumerável".
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.home.discovery import harvest_sweep


def _linhas(por_artista: dict[str, int]) -> list[dict]:
    """Linhas do índice: `n` faixas por artista, cada uma com channelId."""
    fora = []
    for artista, n in por_artista.items():
        for i in range(n):
            fora.append({
                "artistKey": artista,
                "candidates": [{"channelId": f"UC_{artista}_{i}"}],
            })
    return fora


class TestAFilaAnda:
    def test_pula_o_que_ja_foi_colhido_e_desce_na_lista(self) -> None:
        """⚠️ O DEFEITO MEDIDO: com os 3 primeiros trancados, a varredura
        colhia ZERO em vez de descer para o quarto."""
        linhas = _linhas({f"a{i}": 1 for i in range(10)})

        tentados: list[str] = []

        async def _colhe(channel_id, *, channel_title, max_tracks):
            tentados.append(channel_id)
            # os 3 primeiros já foram colhidos: rendem zero
            return 0 if len(tentados) <= 3 else 5

        with patch.object(harvest_sweep, "harvest_and_bank", new=_colhe), patch.object(
            harvest_sweep.song_store, "iter_all", new=AsyncMock(return_value=linhas)
        ):
            import asyncio

            r = asyncio.run(harvest_sweep.run_sweep())

        assert r["harvested"] == harvest_sweep.MAX_CHANNELS_PER_RUN, (
            f"colheu {r['harvested']} com 10 canais na fila — a varredura "
            "parou nos primeiros em vez de descer"
        )
        assert len(tentados) > harvest_sweep.MAX_CHANNELS_PER_RUN, (
            "não tentou além do teto: a fila não andou"
        )

    def test_o_teto_e_de_COLHEITAS_nao_de_tentativas(self) -> None:
        """Senão uma lista cheia de já-colhidos viraria varredura sem fim."""
        linhas = _linhas({f"a{i}": 1 for i in range(50)})

        async def _nunca_rende(channel_id, *, channel_title, max_tracks):
            return 0

        with patch.object(
            harvest_sweep, "harvest_and_bank", new=_nunca_rende
        ), patch.object(
            harvest_sweep.song_store, "iter_all", new=AsyncMock(return_value=linhas)
        ):
            import asyncio

            r = asyncio.run(harvest_sweep.run_sweep())

        assert r["harvested"] == 0
        assert r["considered"] == 50, (
            "percorreu a fila inteira e isso é certo — o teto é de colheitas"
        )

    def test_para_no_teto_quando_os_canais_rendem(self) -> None:
        linhas = _linhas({f"a{i}": 1 for i in range(20)})

        async def _sempre_rende(channel_id, *, channel_title, max_tracks):
            return 7

        with patch.object(
            harvest_sweep, "harvest_and_bank", new=_sempre_rende
        ), patch.object(
            harvest_sweep.song_store, "iter_all", new=AsyncMock(return_value=linhas)
        ):
            import asyncio

            r = asyncio.run(harvest_sweep.run_sweep())

        assert r["harvested"] == harvest_sweep.MAX_CHANNELS_PER_RUN
        assert r["considered"] == harvest_sweep.MAX_CHANNELS_PER_RUN, (
            "tentou mais do que precisava — gastou relógio de graça"
        )

    def test_declara_quantos_estao_NA_FILA(self) -> None:
        """"Tentei 9 para colher 3" é informação; esconder atrás do teto não."""
        linhas = _linhas({f"a{i}": 1 for i in range(12)})

        async def _rende(channel_id, *, channel_title, max_tracks):
            return 3

        with patch.object(harvest_sweep, "harvest_and_bank", new=_rende), patch.object(
            harvest_sweep.song_store, "iter_all", new=AsyncMock(return_value=linhas)
        ):
            import asyncio

            r = asyncio.run(harvest_sweep.run_sweep())

        assert r["na_fila"] == 12


class TestOCanalSemUploadsNaoVoltaParaAFila:
    """O 404 do `- Topic` é permanente; "não rendeu" é passageiro."""

    def test_o_404_e_registrado_como_sem_uploads(self) -> None:
        import httpx

        from hearqa_ai.home.providers import youtube

        cid = "UC_sem_uploads_teste"
        assert not youtube.nao_tem_uploads(cid)

        resp = httpx.Response(404, request=httpx.Request("GET", "http://x"))
        erro = httpx.HTTPStatusError("404", request=resp.request, response=resp)
        assert youtube._e_404(erro)

        youtube._SEM_UPLOADS.add(cid)
        try:
            assert youtube.nao_tem_uploads(cid)
        finally:
            youtube._SEM_UPLOADS.discard(cid)

    def test_erro_de_transporte_NAO_marca_sem_uploads(self) -> None:
        """⚠️ Um tempo esgotado é passageiro. Marcar o canal como inenumerável
        por causa dele o aposentaria para sempre — o oposto do que
        `release_harvest_claim` existe para evitar."""
        import httpx

        from hearqa_ai.home.providers import youtube

        assert not youtube._e_404(httpx.ConnectTimeout("demorou"))
        resp = httpx.Response(500, request=httpx.Request("GET", "http://x"))
        assert not youtube._e_404(
            httpx.HTTPStatusError("500", request=resp.request, response=resp)
        )

    @pytest.mark.asyncio
    async def test_a_colheita_nao_devolve_a_reclamacao_de_canal_sem_uploads(
        self,
    ) -> None:
        from hearqa_ai.home.discovery import harvest
        from hearqa_ai.home.providers import youtube

        cid = "UC_topic_teste"
        youtube._SEM_UPLOADS.add(cid)
        devolvidas: list[str] = []

        async def _devolve(channel_id):
            devolvidas.append(channel_id)

        try:
            # Mesma precondição do irmão abaixo: sem este patch o teste passa
            # por SAÍDA ANTECIPADA (sem chave de YouTube nada roda, e
            # `got == 0` + `devolvidas == []` é exatamente o que a saída
            # antecipada produz). MEDIDO por mutação: sem ele, remover a guarda
            # `youtube_sem_uploads` deixava este teste VERDE.
            with patch.object(
                harvest, "youtube_unavailable", return_value=False
            ), patch.object(
                harvest.song_store, "claim_harvest", new=AsyncMock(return_value=True)
            ), patch.object(
                harvest.song_store, "release_harvest_claim", new=_devolve
            ), patch.object(
                harvest, "harvest_channel", new=AsyncMock(return_value=[])
            ):
                got = await harvest.harvest_and_bank(cid, channel_title="Topico")
        finally:
            youtube._SEM_UPLOADS.discard(cid)

        assert got == 0
        assert devolvidas == [], (
            "devolveu a reclamação de um canal que nunca será enumerável — "
            "ele volta ao topo da fila e a varredura gira em falso"
        )

    @pytest.mark.asyncio
    async def test_canal_VAZIO_continua_devolvendo_a_reclamacao(self) -> None:
        """O outro lado: um canal que não rendeu HOJE pode render amanhã."""
        from hearqa_ai.home.discovery import harvest

        devolvidas: list[str] = []

        async def _devolve(channel_id):
            devolvidas.append(channel_id)

        # `harvest_and_bank` sai em `if youtube_unavailable()` quando não há
        # chave de YouTube — e o `.env` que a tem é gitignored, então sem este
        # patch o teste passa aqui e falha num clone limpo. Em `harvest`, não
        # em `youtube`: o import liga o nome no módulo que importa.
        with patch.object(
            harvest, "youtube_unavailable", return_value=False
        ), patch.object(
            harvest.song_store, "claim_harvest", new=AsyncMock(return_value=True)
        ), patch.object(
            harvest.song_store, "release_harvest_claim", new=_devolve
        ), patch.object(harvest, "harvest_channel", new=AsyncMock(return_value=[])):
            await harvest.harvest_and_bank("UC_vazio", channel_title="Vazio")

        assert devolvidas == ["UC_vazio"], (
            "não devolveu: um canal que não rendeu desta vez foi aposentado "
            "para sempre"
        )
