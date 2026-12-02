"""As duas rotas: responde sem conta, e a letra tem três estados."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from hearqa_ai.home.providers.lrclib import LyricsResult, LyricsUnavailable
from hearqa_ai.music import router as rotas


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(rotas.router)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


class TestAFila:
    @pytest.mark.asyncio
    async def test_responde_sem_token(self, cliente, monkeypatch) -> None:
        _finge_fila(monkeypatch, [{"videoId": "v1", "title": "t",
                                   "channelTitle": "c", "durationSeconds": 212}])
        async with cliente as c:
            r = await c.get("/v1/music/queue", params={"q": "forró"})
        assert r.status_code == 200, r.text
        assert [f["videoId"] for f in r.json()["fila"]] == ["v1"]

    @pytest.mark.asyncio
    async def test_a_cota_esgotada_e_um_fato_separado_da_fila_vazia(
        self, cliente, monkeypatch,
    ) -> None:
        """⚠️ Sem este campo o ouvinte recebe "não existe" quando a resposta é
        "volte amanhã"."""
        _finge_fila(monkeypatch, [], orcamento=0)
        async with cliente as c:
            r = await c.get("/v1/music/queue", params={"q": "forró"})
        assert r.json() == {"fila": [], "temOrcamento": False}

    @pytest.mark.asyncio
    async def test_saldo_no_balde_com_a_api_fora_nao_e_orcamento(
        self, cliente, monkeypatch,
    ) -> None:
        """⚠️ O ESTADO QUE MENTIA, MEDIDO: o contador marcava 3 buscas
        restantes enquanto TODA busca voltava vazia, porque o disjuntor estava
        aberto depois de um 429 do YouTube. A rota dizia `temOrcamento: True` e
        o cliente concluía "esta cena não existe" — de uma cena que existe.

        Para quem pediu música, balde com saldo e API fora são o mesmo vazio.
        """
        _finge_fila(monkeypatch, [], orcamento=3, indisponivel=True)
        async with cliente as c:
            r = await c.get("/v1/music/queue", params={"q": "enka"})
        assert r.json() == {"fila": [], "temOrcamento": False}, (
            "sobrou número no balde e a rota chamou isso de orçamento — o "
            "ouvinte vai ler 'não existe' para uma cena que existe"
        )

    @pytest.mark.asyncio
    async def test_a_api_de_pe_com_saldo_continua_sendo_orcamento(
        self, cliente, monkeypatch,
    ) -> None:
        """A direção oposta: uma guarda que recusa o caso legítimo seria
        desligada pelo próximo que a encontrasse."""
        _finge_fila(monkeypatch, [], orcamento=3, indisponivel=False)
        async with cliente as c:
            r = await c.get("/v1/music/queue", params={"q": "enka"})
        assert r.json()["temOrcamento"] is True, (
            "a API responde e sobram 3 buscas — dizer 'volte amanhã' aqui "
            "manda a pessoa embora com orçamento na mão"
        )

    @pytest.mark.asyncio
    async def test_com_orcamento_o_campo_e_verdadeiro(
        self, cliente, monkeypatch,
    ) -> None:
        """A outra metade: o campo não pode ser `False` sempre."""
        _finge_fila(monkeypatch, [], orcamento=57)
        async with cliente as c:
            r = await c.get("/v1/music/queue", params={"q": "xrtyqwz"})
        assert r.json()["temOrcamento"] is True


class TestALetraTemTresEstados:
    @pytest.mark.asyncio
    async def test_tem_letra_e_o_tempo_de_cada_linha(
        self, cliente, monkeypatch,
    ) -> None:
        _finge_letra(monkeypatch, LyricsResult(
            synced=[{"time": 1.5, "text": "a"}, {"time": 3.0, "text": "b"}],
            plain="a\nb",
        ))
        async with cliente as c:
            r = await c.get("/v1/music/lyrics", params={"title": "x"})
        corpo = r.json()
        assert corpo["found"] is True
        assert [linha["time"] for linha in corpo["synced"]] == [1.5, 3.0]

    @pytest.mark.asyncio
    async def test_o_lrclib_respondeu_que_nao_ha_letra(
        self, cliente, monkeypatch,
    ) -> None:
        _finge_letra(monkeypatch, None)
        async with cliente as c:
            r = await c.get("/v1/music/lyrics", params={"title": "x"})
        assert r.json()["found"] is False
        assert r.json()["disponivel"] is True

    @pytest.mark.asyncio
    async def test_nao_deu_para_perguntar_NAO_e_sem_letra(
        self, cliente, monkeypatch,
    ) -> None:
        """⚠️ A asserção que importa: colapsar isto faz o cliente guardar "sem
        letra" em cima de um rate-limit — medido, apagou o palco por 90 dias."""
        _finge_letra(monkeypatch, LyricsUnavailable("rate limit"))
        async with cliente as c:
            r = await c.get("/v1/music/lyrics", params={"title": "x"})
        assert r.json()["disponivel"] is False

    @pytest.mark.asyncio
    async def test_a_duracao_chega_ao_lrclib(self, cliente, monkeypatch) -> None:
        """Sem ela a letra sai dessincronizada e nada fica vermelho."""
        vistos: list[float] = []

        async def _fetch(artist: str, title: str, duration: float = 0.0):
            vistos.append(duration)
            return None

        monkeypatch.setattr(
            "hearqa_ai.home.providers.lrclib.fetch_lyrics", _fetch,
        )
        async with cliente as c:
            await c.get("/v1/music/lyrics",
                        params={"title": "x", "duration": 357.0})
        assert vistos == [357.0]


def _finge_fila(
    monkeypatch, fila: list[dict], *, orcamento: int = 90, indisponivel: bool = False,
) -> None:
    """`indisponivel`: o disjuntor do YouTube está aberto (429 recente) ou a
    chave sumiu — a API não responde, por mais saldo que o balde tenha."""

    async def _fila(pedido: str, *, interactive: bool = True) -> list[dict]:
        return list(fila)

    async def _restante() -> int:
        return orcamento

    monkeypatch.setattr("hearqa_ai.home.playlist.fila_do_pedido", _fila)
    monkeypatch.setattr(
        "hearqa_ai.home.providers.youtube_budget.remaining_today", _restante,
    )
    # Fixado SEMPRE, senão o estado real do módulo (um 429 de outro teste, ou
    # a ausência de chave na máquina) decidiria o resultado destes testes.
    monkeypatch.setattr(
        "hearqa_ai.home.providers.youtube.is_unavailable", lambda: indisponivel,
    )


def _finge_letra(monkeypatch, resposta) -> None:
    """`resposta`: um `LyricsResult`, `None`, ou uma exceção a levantar."""

    async def _fetch(artist: str, title: str, duration: float = 0.0):
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    monkeypatch.setattr("hearqa_ai.home.providers.lrclib.fetch_lyrics", _fetch)
