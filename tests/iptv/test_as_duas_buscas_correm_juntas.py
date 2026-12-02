"""Duas buscas independentes esperavam uma pela outra no cadastro.

O DEFEITO
=========
`refresh_xtream_live` buscava as categorias e depois os canais::

    cats = await fetch_live_categories(creds, country=country)
    streams = await fetch_live_streams(creds, country=country)

Nenhuma alimenta a outra — `build_live_channels(streams, cats, ...)` consome as
duas — e ambas são um GET contra o mesmo painel. Serializadas, quem está
cadastrando espera por nada.

Medido contra um provedor real: **1038 ms sequencial contra 455 ms em paralelo**,
com dados idênticos (55 categorias, 3.400 canais).

⚠️ O ARGUMENTO É A FORMA, NÃO O NÚMERO. "Duas chamadas independentes em série" é
verdade para qualquer provedor; os 583 ms economizados são deste, e outro
provedor dará outro número.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from hearqa_ai.iptv import refresher, xtream

# ⚠️ ISOLAR EM `xtream`, NÃO EM `refresher`. As buscas são importadas DENTRO de
# `refresh_xtream_live`, então nunca existem como atributo do módulo do
# refresher — remendá-las lá levanta `AttributeError`, que é barulhento e
# correto: um remendo em nome inexistente é a forma silenciosa de um teste parar
# de testar.


class TestAsDuasBuscasCorremJuntas:
    @pytest.mark.asyncio
    async def test_as_duas_entram_ao_MESMO_tempo(self, monkeypatch) -> None:
        """⚠️ MEDE A SOBREPOSIÇÃO, NUNCA O TEMPO TOTAL.

        Uma asserção sobre duração ("levou menos de X ms") mede a máquina — este
        repositório já registra conclusões erradas tiradas de cronometragem em
        laptop. O que é estrutural e vale em qualquer máquina: se as duas correm
        juntas, ambas COMEÇAM antes de qualquer uma terminar.
        """
        entradas: list[float] = []

        async def _cats(*_a, **_k):
            entradas.append(time.monotonic())
            await asyncio.sleep(0.05)
            return []

        async def _streams(*_a, **_k):
            entradas.append(time.monotonic())
            await asyncio.sleep(0.05)
            return []

        monkeypatch.setattr(xtream, "fetch_live_categories", _cats)
        monkeypatch.setattr(xtream, "fetch_live_streams", _streams)
        monkeypatch.setattr(xtream, "build_live_channels", lambda *_a, **_k: [])

        with pytest.raises(ValueError):
            # Sem canais a função levanta — o que importa aqui já aconteceu.
            await refresher.refresh_xtream_live(
                "s1", user_id="u1", creds=object(), country="BR",
                m3u_url="http://x/l.m3u", xmltv_url=None, scrub_secret=None,
            )

        assert len(entradas) == 2, "uma das buscas não rodou"
        assert entradas[1] - entradas[0] < 0.04, (
            f"as buscas entraram com {(entradas[1] - entradas[0]) * 1000:.0f} ms de "
            "diferença — estão em SÉRIE, e cada uma dorme 50 ms; em paralelo a "
            "diferença é ~0"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_um_erro_em_qualquer_uma_continua_propagando(
        self, monkeypatch
    ) -> None:
        """⚠️ `asyncio.gather` propaga a primeira exceção, e os `except` que já
        envolvem esta função dependem disso. Se o paralelismo engolisse o erro,
        um provedor fora do ar viraria um cadastro "bem-sucedido" com zero
        canais — pior que a falha honesta de hoje."""
        async def _explode(*_a, **_k):
            raise RuntimeError("painel fora do ar")

        async def _ok(*_a, **_k):
            return []

        monkeypatch.setattr(xtream, "fetch_live_categories", _ok)
        monkeypatch.setattr(xtream, "fetch_live_streams", _explode)

        with pytest.raises(RuntimeError, match="painel fora do ar"):
            await refresher.refresh_xtream_live(
                "s1", user_id="u1", creds=object(), country="BR",
                m3u_url="http://x/l.m3u", xmltv_url=None, scrub_secret=None,
            )

    @pytest.mark.asyncio
    async def test_as_duas_recebem_o_country(self, monkeypatch) -> None:
        """O `country` escolhe a saída de egress (painéis geo-bloqueiam o IP do
        datacenter). Perdê-lo numa das chamadas seria um bug invisível: a busca
        volta vazia em vez de errar."""
        vistos: list[str | None] = []

        async def _captura(_creds, *, country=None):
            vistos.append(country)
            return []

        monkeypatch.setattr(xtream, "fetch_live_categories", _captura)
        monkeypatch.setattr(xtream, "fetch_live_streams", _captura)
        monkeypatch.setattr(xtream, "build_live_channels", lambda *_a, **_k: [])

        with pytest.raises(ValueError):
            await refresher.refresh_xtream_live(
                "s1", user_id="u1", creds=object(), country="ES",
                m3u_url="http://x/l.m3u", xmltv_url=None, scrub_secret=None,
            )

        assert vistos == ["ES", "ES"], f"o country não chegou às duas buscas: {vistos}"
