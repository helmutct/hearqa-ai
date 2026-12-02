"""Ler o guia de N canais baixava o MESMO objeto N vezes.

A chave do S3 é por FONTE (``epg/{source_id}.json.gz``) — o docstring do módulo
até promete que uma leitura de guia é *"1 GetObject (instead of a Query per
channel window)"*. Mas ``read_epg_window`` é por CANAL, e todo chamador percorre
canais em laço:

    live_now._compute_source ... até 80 canais de esporte, em `gather`
    router `/epg/bulk` ......... N canais pedidos, em `gather`
    recommend.py ............... um laço de candidatos

MEDIDO EM PRODUÇÃO:

    blob da fonte do fundador ........ 856 KB comprimido
    /v1/iptv/live-now no navegador ... 26.857 ms
    Lambda, mediana por invocação .... 26.695 ms

São ~68 MB baixados e 80 ``gzip.decompress`` do mesmo conteúdo — e como o
``gather`` dispara tudo junto, os 80 blobs coexistem na memória.

⚠️ A ECONOMIA EXISTIA NO DESENHO E ERA DESFEITA PELO LAÇO DE QUEM CHAMA. Este é
o tipo de defeito que nenhum teste de unidade dos chamadores pega: cada um
estava certo isoladamente.
"""

from __future__ import annotations

import gzip
import json

import pytest

from hearqa_ai.iptv import epg_s3_store


def _blob(programas: list[dict]) -> bytes:
    return gzip.compress(json.dumps(programas).encode())


PROGS = [
    {"channel_id": "c1", "start_epoch": 100, "stop_epoch": 200, "title": "Jogo A"},
    {"channel_id": "c2", "start_epoch": 100, "stop_epoch": 200, "title": "Jogo B"},
    {"channel_id": "c3", "start_epoch": 100, "stop_epoch": 200, "title": "Jogo C"},
]


@pytest.fixture(autouse=True)
def _limpa_cache():
    epg_s3_store._blob_cache.clear()
    yield
    epg_s3_store._blob_cache.clear()


class TestOBlobEBaixadoUmaVez:
    @pytest.mark.asyncio
    async def test_n_canais_um_download(self, monkeypatch) -> None:
        """⚠️ O CERNE. Três canais da mesma fonte = UM GetObject."""
        chamadas = []

        async def _get(_bucket, key):
            chamadas.append(key)
            return _blob(PROGS)

        monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "b")

        for cid in ("c1", "c2", "c3"):
            await epg_s3_store.read_epg_window("s1", cid, 0, 1000)

        assert len(chamadas) == 1, (
            f"{len(chamadas)} downloads para 3 canais da mesma fonte — com os 80 "
            "canais de esporte reais isso são ~68 MB e 26s de latência"
        )

    @pytest.mark.asyncio
    async def test_cada_canal_recebe_so_o_seu(self, monkeypatch) -> None:
        """⚠️ A CORREÇÃO NÃO PODE MISTURAR CANAIS. Compartilhar o blob é o
        objetivo; compartilhar o RESULTADO seria um bug muito pior que o
        original — cada canal mostraria a grade de outro."""
        async def _get(_b, _k):
            return _blob(PROGS)

        monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "b")

        for cid, titulo in (("c1", "Jogo A"), ("c2", "Jogo B"), ("c3", "Jogo C")):
            rows = await epg_s3_store.read_epg_window("s1", cid, 0, 1000)
            assert [r["title"] for r in rows] == [titulo], f"{cid} recebeu a grade de outro canal"

    @pytest.mark.asyncio
    async def test_fontes_diferentes_nao_se_misturam(self, monkeypatch) -> None:
        """A chave do cache é o `source_id` — duas fontes têm guias distintos."""
        por_fonte = {
            "s1": _blob([{"channel_id": "c1", "start_epoch": 100, "stop_epoch": 200, "title": "da s1"}]),
            "s2": _blob([{"channel_id": "c1", "start_epoch": 100, "stop_epoch": 200, "title": "da s2"}]),
        }

        async def _get(_b, key):
            return por_fonte["s1" if "s1" in key else "s2"]

        monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "b")

        a = await epg_s3_store.read_epg_window("s1", "c1", 0, 1000)
        b = await epg_s3_store.read_epg_window("s2", "c1", 0, 1000)
        assert a[0]["title"] == "da s1"
        assert b[0]["title"] == "da s2", "o cache serviu o guia da fonte errada"

    @pytest.mark.asyncio
    async def test_uma_falha_nao_e_cacheada(self, monkeypatch) -> None:
        """⚠️ CACHEAR `[]` DE UMA FALHA seria pior que não ter cache: um erro de
        rede transitório faria a fonte inteira parecer sem guia por 60 s."""
        tentativas = []

        async def _falha(_b, _k):
            tentativas.append(1)
            raise RuntimeError("S3 fora do ar")

        monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _falha)
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "b")

        assert await epg_s3_store.read_epg_window("s1", "c1", 0, 1000) == []
        assert await epg_s3_store.read_epg_window("s1", "c1", 0, 1000) == []
        assert len(tentativas) == 2, "uma falha foi cacheada — a fonte fica sem guia até o TTL expirar"

    @pytest.mark.asyncio
    async def test_a_busca_reusa_o_mesmo_blob(self, monkeypatch) -> None:
        """`search_epg` já lia uma vez por chamada, mas costuma vir logo
        depois de uma leitura de guia — reusar evita baixar 856 KB de novo."""
        chamadas = []

        async def _get(_b, key):
            chamadas.append(key)
            return _blob(PROGS)

        monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "b")

        await epg_s3_store.read_epg_window("s1", "c1", 0, 1000)
        await epg_s3_store.search_epg("s1", "Jogo", 0, 1000)
        assert len(chamadas) == 1, "a busca baixou o blob de novo em vez de reusar"

    @pytest.mark.asyncio
    async def test_o_cache_tem_teto(self, monkeypatch) -> None:
        """Um dicionário sem limite é um vazamento esperando por um caso que não
        previmos — o container do Lambda é reusado entre requisições."""
        async def _get(_b, _k):
            return _blob(PROGS)

        monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "b")

        for i in range(20):
            await epg_s3_store.read_epg_window(f"s{i}", "c1", 0, 1000)
        assert len(epg_s3_store._blob_cache) <= 8, (
            f"{len(epg_s3_store._blob_cache)} blobs de 856 KB retidos — "
            "vazamento de memória no container"
        )

    @pytest.mark.asyncio
    async def test_bucket_ausente_vence_o_cache(self, monkeypatch) -> None:
        """⚠️ ESTA ORDEM QUEBROU UM TESTE EXISTENTE, e o vermelho estava certo.

        Na primeira versão eu consultava o cache ANTES da guarda de bucket — e
        aí, com o armazenamento desconfigurado, um blob que já estivesse em
        memória continuava sendo servido. "Sem armazenamento configurado" passa
        a significar "sem armazenamento, exceto pelo que sobrou de antes", que é
        um estado que ninguém pediu.
        """
        async def _get(_b, _k):
            return _blob(PROGS)

        monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "b")
        assert await epg_s3_store.read_epg_window("s1", "c1", 0, 1000)

        # agora o bucket some — o cache NÃO pode mascarar isso
        monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "")
        assert await epg_s3_store.read_epg_window("s1", "c1", 0, 1000) == [], (
            "o cache serviu o guia com o armazenamento desconfigurado"
        )
