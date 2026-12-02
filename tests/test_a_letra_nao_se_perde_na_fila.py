"""Uma fila inteira não pode perder letra por ter muitas faixas.

O DEFEITO, medido numa fila real de 20 faixas ("MPB anos 70"): as 11 primeiras
respondiam e **da 12ª em diante TODAS falhavam**. Não era cobertura do LRCLIB —
"Avôhai" tem 51 linhas sincronizadas e "Revelação" tem 22, e as duas voltaram
marcadas como indisponíveis. Medido direto no lrclib.net, o corte cai na ~29ª
chamada e vem com `Retry-After: 1`.

A ESCADA MULTIPLICA. Uma faixa não custa uma chamada: um título com cara de
YouTube erra o degrau 1 e desce a escada, então 20 faixas custam 40-80
requisições. Por isso a fila estoura um limite que uma faixa sozinha nunca
encosta — e por isso o conserto do cliente (reenviar a chamada do navegador)
recuperou ZERO quando medido: o corte acontece abaixo, entre o servidor e o
lrclib.net.

Sem rede: o que se prende aqui é a DECISÃO (esperar o que o servidor pediu;
não gastar uma chamada que não pode acertar), não o provedor.
"""

import httpx
import pytest

from hearqa_ai.home.providers import lrclib


class _Respostas(httpx.AsyncBaseTransport):
    """Devolve as respostas da lista, em ordem, contando as chamadas."""

    def __init__(self, respostas: list[httpx.Response]) -> None:
        self.respostas = respostas
        self.pedidos: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.pedidos.append(request)
        resp = self.respostas[min(len(self.pedidos) - 1, len(self.respostas) - 1)]
        resp.request = request
        return resp


class _TransporteDeTeste(lrclib._TransporteQueEspera):
    """O transporte real, com a camada de rede trocada por respostas fixas."""

    def __init__(self, respostas: list[httpx.Response]) -> None:
        super().__init__()
        self.base = _Respostas(respostas)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # Reaproveita o laço de espera de `_TransporteQueEspera`, mas sem socket.
        original = httpx.AsyncHTTPTransport.handle_async_request
        httpx.AsyncHTTPTransport.handle_async_request = (  # type: ignore[method-assign]
            lambda _self, req: self.base.handle_async_request(req)
        )
        try:
            return await super().handle_async_request(request)
        finally:
            httpx.AsyncHTTPTransport.handle_async_request = original  # type: ignore[method-assign]


@pytest.mark.asyncio
async def test_um_429_e_reenviado_e_a_letra_chega(monkeypatch):
    """O estado que o fundador vê: a faixa tem letra, então ela aparece."""
    esperas: list[float] = []

    async def sem_dormir(s):
        esperas.append(s)

    monkeypatch.setattr(lrclib.asyncio, "sleep", sem_dormir)

    t = _TransporteDeTeste([
        httpx.Response(429, headers={"retry-after": "1"}),
        httpx.Response(200, json=[]),
    ])
    async with httpx.AsyncClient(transport=t) as c:
        resp = await c.get("https://lrclib.net/api/search", params={"q": "x"})

    assert resp.status_code == 200, (
        "um 429 continua chegando ao chamador, que o transforma em "
        "`LyricsUnavailable` — a faixa fica sem letra TENDO letra"
    )
    assert esperas == [1.0], (
        "a espera tem de ser a que o SERVIDOR pediu no `Retry-After`; "
        f"esperou {esperas}"
    )


@pytest.mark.asyncio
async def test_a_espera_vem_do_servidor_nao_de_um_numero_nosso(monkeypatch):
    """⚠️ A GUARDA CONTRA RÉGUA. Se alguém trocar o cabeçalho por uma
    constante, a espera para de acompanhar o que o lrclib.net pede."""
    esperas: list[float] = []
    monkeypatch.setattr(lrclib.asyncio, "sleep", lambda s: esperas.append(s) or _nada())

    async def _nada():
        return None

    t = _TransporteDeTeste([
        httpx.Response(429, headers={"retry-after": "2"}),
        httpx.Response(200, json=[]),
    ])
    async with httpx.AsyncClient(transport=t) as c:
        await c.get("https://lrclib.net/api/search", params={"q": "x"})

    assert esperas == [2.0], (
        "o servidor pediu 2s e esperamos outra coisa — a espera deixou de "
        f"vir do cabeçalho; esperou {esperas}"
    )


@pytest.mark.asyncio
async def test_um_429_que_insiste_nao_vira_musica_sem_letra(monkeypatch):
    """"Não deu para perguntar" nunca pode valer como "não tem letra" — é a
    confusão que `LyricsUnavailable` existe para impedir, e um reenvio que
    desiste em silêncio a traria de volta."""
    monkeypatch.setattr(lrclib.asyncio, "sleep", _dorme_nada)

    t = _TransporteDeTeste([httpx.Response(429, headers={"retry-after": "1"})])
    async with httpx.AsyncClient(transport=t) as c:
        resp = await c.get("https://lrclib.net/api/search", params={"q": "x"})

    assert resp.status_code == 429, (
        "um 429 que sobrevive ao reenvio tem de SUBIR, para o chamador "
        "levantar `LyricsUnavailable` em vez de gravar um 'sem letra' por 30 dias"
    )
    assert len(t.base.pedidos) > 1, "não houve reenvio nenhum"


async def _dorme_nada(_s):
    return None


# ── A chamada que não pode acertar não é feita ────────────────────────────────
#
# `/api/get` casa artista E título EXATOS. Medido numa fila real de 36 faixas,
# 30 trazem o artista no TÍTULO com um canal pessoal no `channelTitle`
# ("ZecaZines", "BailedosPirilampos") — e `_looks_like_uploader` não pega
# NENHUM deles, porque o nome não tem palavra de proveniência. Cada uma dessas
# é uma requisição condenada, e eram elas que empurravam a fila até o 429.


def test_o_titulo_que_credita_outro_e_lido_dos_dois_lados():
    """O conserto: "O Milionário - Os Incríveis" põe a MÚSICA na frente.

    Lendo só o lado esquerdo, o canal "Alexandre Souza - Vet" passava por
    performer, não casava com "Os Incríveis", e as 7 candidatas certas do
    LRCLIB eram todas recusadas.
    """
    f = lrclib._title_credits_someone_else
    assert f("Alexandre Souza - Vet", "O Milionário - Os Incríveis")
    assert f("ZecaZines", "Ednardo - Pavão Mysteriozo")
    assert f("Sing King", "Adele - Hello (Karaoke)")


def test_a_guarda_do_wrong_song_continua_de_pe():
    """⚠️ O QUE ESTE CONSERTO NÃO PODE AFROUXAR.

    Ler os dois lados do hífen aproxima perigosamente o caso que a guarda
    existe para pegar. Estes quatro ficam RETIDOS, e é isso que separa o
    conserto de uma regressão: um título pelado não chega a ser lido, e um
    canal que aparece em qualquer lado do hífen é uma atribuição real.
    """
    f = lrclib._title_credits_someone_else
    assert not f("Adele", "Thunderstruck"), "título pelado: o canal é a única atribuição"
    assert not f("2CELLOS", "2CELLOS - Thunderstruck"), "o canal concorda (frente)"
    assert not f("2CELLOS", "Thunderstruck - 2CELLOS"), "o canal concorda (trás)"
    assert not f("Alceu Valença", "Alceu Valença - Anunciação"), "o canal concorda"
