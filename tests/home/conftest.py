"""Shared fixtures for the music/home routes.
import pytest

WHY THIS EXISTS
===============
Music used to be reachable anonymously, so tests could hit `/v1/home/*` with
no auth at all and get a 200. That is no longer true: every anonymous caller
could spend YouTube search quota — a hard, unpurchasable 100 calls/day —
against a budget SHARED with paying users, with no account to bill or ban, and
the module's claim that a per-IP cap bounded it was false (no rate limiter is
imported anywhere in `home/router.py`).

The routes now require `get_user_sub`. Tests that exercise DISCOVERY,
PERMISSION or DEGRADATION behaviour should not be re-testing authentication on
every assertion, so this fixture supplies a signed-in caller once.

Autouse on purpose: a music test that forgets to authenticate would otherwise
fail with a confusing 401 far from its real subject.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

TEST_USER_SUB = "test-user-sub"
TEST_USER_EMAIL = "tester@hearqa.com"


@pytest.fixture(autouse=True)
def signed_in_user() -> Iterator[None]:
    """Every home test runs as a signed-in account unless it says otherwise.

    Overrides the dependency rather than minting a JWT: the routes' auth is
    covered by its own tests, and a real token here would make these tests
    depend on Cognito key material to assert something unrelated.
    """
    from hearqa_ai.chats.router import get_user_email_optional, get_user_sub
    from hearqa_ai.main import app

    app.dependency_overrides[get_user_sub] = lambda: TEST_USER_SUB
    app.dependency_overrides[get_user_email_optional] = lambda: TEST_USER_EMAIL
    try:
        yield
    finally:
        # Pop rather than clear(): another module's overrides must survive.
        app.dependency_overrides.pop(get_user_sub, None)
        app.dependency_overrides.pop(get_user_email_optional, None)


@pytest.fixture(autouse=True)
def _listeners_offline(monkeypatch) -> None:
    """Todo teste de home responde "esta faixa TEM público", a menos que diga
    o contrário.

    `_drop_unheard` corta do lote as faixas com ZERO ouvintes no Last.fm — é o
    que tira "Come On Summer (It's Party Time)" de uma estação do Queen. Mas os
    testes deste diretório montam faixas fictícias ("Song 1", "Banda 2 - t3"),
    e o Last.fm honestamente não conhece nenhuma delas: sem esta fixture o
    filtro esvazia lotes cujo assunto é rotação por artista, cache ou latência,
    e o teste passa a medir a REDE em vez do seu próprio assunto.

    Pelo mesmo motivo do `signed_in_user` acima: um teste de rotação que
    falhasse por causa de um sinal externo falharia longe do que ele afirma.

    Um teste cujo assunto SEJA o filtro sobrepõe isto com o seu próprio duplo —
    o `monkeypatch` do corpo do teste vence este.
    """
    async def _tem_publico(_artist, _title):
        return 500_000

    monkeypatch.setattr(
        "hearqa_ai.home.radio.track_listeners", _tem_publico, raising=False
    )


@pytest.fixture(autouse=True)
def _tag_judge_offline(monkeypatch):
    """O juiz de `tag_fits` fala com o modelo, e um teste unitário não pode.

    MEDIDO: sem isto, `test_radio_variety` chamava o Groq de verdade, que
    respondia corretamente que a tag literal `"sometag"` não é um gênero
    nomeado — e o teste caía na expansão por variações. Um teste que muda de
    resultado conforme a rede não testa o que diz testar.

    O padrão é aceitar, que é o comportamento de falha-aberta do módulo; quem
    quiser exercitar a rejeição sobrescreve.
    """
    async def _aceita(request):
        return True

    from hearqa_ai.home import tag_canonical, tag_fits

    async def _sem_traducao(request):
        return ""

    monkeypatch.setattr(tag_fits, "tag_answers", _aceita)
    monkeypatch.setattr(tag_canonical, "canonical_tag", _sem_traducao)


@pytest.fixture(autouse=True)
def _provedores_sem_credencial(monkeypatch) -> None:
    """⚠️ TER A CHAVE NO `.env` É O QUE FAZIA O TESTE MENTIR.

    `hearqa-ai/.env` é gitignored, então existe na máquina de quem desenvolve e
    NÃO existe num clone. Seis testes de colheita passavam aqui e falhavam num
    `git clone` limpo porque `harvest_and_bank` começa com
    `if youtube_unavailable(): return 0`, e `youtube_unavailable()` é verdadeiro
    quando `YOUTUBE_API_KEY` está vazia. Sem chave nada era escrito e o portão
    nunca era perguntado — as asserções viravam falsas em bloco.

    Nenhum teste deste diretório deve depender da PRESENÇA de uma credencial: a
    rede está fechada por `conftest.py` da raiz, então uma chave aqui não compra
    nada além de mudar um ramo de código. Zerando as chaves para todos, um teste
    que dependa disso falha na máquina de quem escreveu, não só no clone — que
    é onde o defeito fica visível a tempo.

    Quem precisar do ramo "o YouTube está disponível" declara isso, como faz
    `tests/home/test_a_chave.py` com
    `patch.object(harvest, "youtube_unavailable", return_value=False)` — em
    `harvest`, não em `youtube`: o `from ... import is_unavailable as
    youtube_unavailable` liga o nome no módulo que importa.
    """
    # `monkeypatch.delenv` NÃO basta: `Settings.model_config` aponta para
    # `hearqa-ai/.env` (um ARQUIVO), então a chave volta a ser lida mesmo com o
    # ambiente limpo. Medido: zerar só o env deixava `youtube_api_key` cheia.
    # Por isso se escreve no objeto de settings já resolvido.
    from hearqa_ai.config import get_settings

    settings = get_settings()
    for campo in (
        "youtube_api_key",
        "youtube_api_key_prod",
        "lastfm_api_key",
        "groq_api_key",
    ):
        if hasattr(settings, campo):
            monkeypatch.setattr(settings, campo, "", raising=False)
