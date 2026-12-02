"""A fila sai de uma playlist humana.

Cada teste aqui pegou um defeito de verdade, verificado vermelho ao remover a
linha que ele guarda. Não há catraca de régua nem guarda por AST: a fonte tem
UM caminho e nenhum lugar onde uma régua se esconda — não há score, não há
piso, não há veredito.
"""

from __future__ import annotations

import httpx
import pytest

from hearqa_ai.home import playlist
from hearqa_ai.home.discovery import e_musica


class TestOQueNaoEFaixaCai:
    @pytest.mark.asyncio
    async def test_a_compilacao_cai_pela_duracao(self, monkeypatch) -> None:
        """Medido em `enka`: 100 itens, 93 compilações. Nenhuma palavra do
        título participa — a duração decide."""
        fila = await _fila(monkeypatch, {
            "v1": _faixa(212),
            "v2": _faixa(e_musica.LONG_MIN_SECONDS + 60),
        })
        assert fila == ["v1"]

    @pytest.mark.asyncio
    async def test_a_gravacao_longa_LEGITIMA_fica(self, monkeypatch) -> None:
        """⚠️ O outro lado, e é o que impede o corte de virar régua: abaixar o
        limite mata 12 de 26 gravações de qawwali."""
        fila = await _fila(monkeypatch, {
            "v1": _faixa(e_musica.LONG_MIN_SECONDS - 60),
        })
        assert fila == ["v1"]

    @pytest.mark.asyncio
    async def test_o_short_cai(self, monkeypatch) -> None:
        fila = await _fila(monkeypatch, {"v1": _faixa(212), "v2": _faixa(20)})
        assert fila == ["v1"]

    @pytest.mark.asyncio
    async def test_o_video_apagado_cai(self, monkeypatch) -> None:
        """`playlistItems` devolve `Deleted video` como item normal;
        `videos.list` simplesmente não o retorna."""
        fila = await _fila(
            monkeypatch, {"v1": _faixa(212)}, ids=["v1", "v_apagado"],
        )
        assert fila == ["v1"]

    @pytest.mark.asyncio
    async def test_o_mix_RD_nao_entra(self, monkeypatch) -> None:
        """Medido: 1 de 14 pedidos devolveu um mix gerado junto com uma lista
        humana, e a fila não pode sair vazia por causa dele."""
        _finge_busca(monkeypatch, ["RDCLAK5uy_nTnqah", "PLvf4Q3HtbtzBK"])
        assert await playlist.busca_playlists("x") == ["PLvf4Q3HtbtzBK"]


class TestUmaListaQueCaiNaoLevaAOutra:
    """⚠️ ACHADO À MÃO, conferindo um mutante que `mutar.py` disse ter
    sobrevivido. O `continue` é a única razão de o `gather` levar
    `return_exceptions=True`: sem ele, um erro de rede numa playlist descarta a
    outra, que respondeu."""

    @pytest.mark.asyncio
    async def test_a_lista_que_respondeu_ainda_serve(self, monkeypatch) -> None:
        async def _itens(pid: str) -> list[str]:
            if pid == "PL_ruim":
                raise httpx.ConnectError("caiu")
            return ["v1"]

        _finge_busca(monkeypatch, ["PL_ruim", "PL_boa"])
        monkeypatch.setattr(playlist, "itens_da_playlist", _itens)
        _finge_fatos(monkeypatch, {"v1": _faixa(212)})
        fila = await playlist.fila_do_pedido("x")
        assert [e["videoId"] for e in fila] == ["v1"]

    @pytest.mark.asyncio
    async def test_as_duas_caindo_dao_fila_vazia(self, monkeypatch) -> None:
        async def _itens(_pid: str) -> list[str]:
            raise httpx.ConnectError("caiu")

        _finge_busca(monkeypatch, ["PL_a", "PL_b"])
        monkeypatch.setattr(playlist, "itens_da_playlist", _itens)
        assert await playlist.fila_do_pedido("x") == []


class TestAFilaECurtaEHonesta:
    @pytest.mark.asyncio
    async def test_nao_e_completada_com_o_que_foi_recusado(
        self, monkeypatch,
    ) -> None:
        """Tocar um mix de 40 minutos como se fosse faixa é pior que uma fila
        de 1."""
        fila = await _fila(monkeypatch, {
            "v1": _faixa(212),
            **{f"c{i}": _faixa(3000) for i in range(9)},
        })
        assert fila == ["v1"]

    @pytest.mark.asyncio
    async def test_o_upload_repetido_entre_listas_entra_uma_vez(
        self, monkeypatch,
    ) -> None:
        _finge_busca(monkeypatch, ["PL_a", "PL_b"])
        monkeypatch.setattr(
            playlist, "itens_da_playlist",
            _por_lista({"PL_a": ["v1", "v2"], "PL_b": ["v2", "v3"]}),
        )
        _finge_fatos(monkeypatch, {v: _faixa(212) for v in ("v1", "v2", "v3")})
        fila = await playlist.fila_do_pedido("x")
        assert [e["videoId"] for e in fila] == ["v1", "v2", "v3"]

    @pytest.mark.asyncio
    async def test_sem_playlist_a_fila_e_vazia(self, monkeypatch) -> None:
        _finge_busca(monkeypatch, [])
        assert await playlist.fila_do_pedido("xrtyqwz") == []


class TestUmaFilaGastaUmaBusca:
    """A economia que motivou a fonte: 1 busca por estação, não 4."""

    @pytest.mark.asyncio
    async def test_uma_busca(self, monkeypatch) -> None:
        gastos: list[int] = []

        async def _spend(*_a, **_k) -> bool:
            gastos.append(1)
            return True

        monkeypatch.setattr(
            "hearqa_ai.home.providers.youtube_budget.try_spend", _spend,
        )
        monkeypatch.setattr(playlist.youtube, "_api_key", lambda: "k")
        monkeypatch.setattr(playlist.youtube, "is_quota_tripped", lambda: False)
        _finge_http(monkeypatch, {"items": [
            {"id": {"playlistId": "PL_a"}}, {"id": {"playlistId": "PL_b"}},
        ]})
        monkeypatch.setattr(
            playlist, "itens_da_playlist",
            _por_lista({"PL_a": ["v1"], "PL_b": ["v2"]}),
        )
        _finge_fatos(monkeypatch, {v: _faixa(212) for v in ("v1", "v2")})

        await playlist.fila_do_pedido("x")
        assert len(gastos) == 1, f"gastou {len(gastos)} buscas em vez de 1"


# ── os fios falsos ───────────────────────────────────────────────────────────


def _faixa(segundos: int) -> dict:
    return {"durationSeconds": segundos, "title": "t", "channelTitle": "c"}


def _finge_http(monkeypatch, corpo: dict) -> None:
    class _R:
        def raise_for_status(self) -> None: ...
        def json(self) -> dict: return corpo

    class _C:
        async def __aenter__(self): return self
        async def __aexit__(self, *_a): return False
        async def get(self, *_a, **_k): return _R()

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_k: _C())


def _finge_busca(monkeypatch, ids: list[str]) -> None:
    """A busca devolve `ids`, passando pelo filtro de mix de verdade."""
    monkeypatch.setattr(playlist.youtube, "_api_key", lambda: "k")
    monkeypatch.setattr(playlist.youtube, "is_quota_tripped", lambda: False)

    async def _spend(*_a, **_k) -> bool:
        return True

    monkeypatch.setattr(
        "hearqa_ai.home.providers.youtube_budget.try_spend", _spend,
    )
    _finge_http(monkeypatch, {"items": [{"id": {"playlistId": i}} for i in ids]})


def _por_lista(mapa: dict[str, list[str]]):
    async def _itens(pid: str) -> list[str]:
        return list(mapa.get(pid, []))

    return _itens


def _finge_fatos(monkeypatch, fatos: dict[str, dict]) -> None:
    async def _enrich(ids: list[str]) -> dict[str, dict]:
        return {i: fatos[i] for i in ids if i in fatos}

    monkeypatch.setattr(playlist.youtube, "enrich_videos", _enrich)


async def _fila(
    monkeypatch, fatos: dict[str, dict], *, ids: list[str] | None = None,
) -> list[str]:
    """Os `videoId` da fila para uma playlist com `fatos`."""
    _finge_busca(monkeypatch, ["PL_a"])
    monkeypatch.setattr(
        playlist, "itens_da_playlist",
        _por_lista({"PL_a": list(ids if ids is not None else fatos)}),
    )
    _finge_fatos(monkeypatch, fatos)
    return [e["videoId"] for e in await playlist.fila_do_pedido("x")]
