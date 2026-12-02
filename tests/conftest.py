"""Shared pytest fixtures."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Sync FastAPI TestClient. Use for endpoints that don't stream."""
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
async def _close_dynamodb_resource() -> AsyncIterator[None]:
    """Close the cached DynamoDB resource after every async test.

    The resource is deliberately long-lived in production — recreating it
    per call cost ~0.7s in credential and TLS setup. But pytest gives each
    async test its own event loop, so a resource bound to the previous loop
    is abandoned rather than closed, and its finaliser raises "Unclosed
    client session". pytest escalates that into whichever test runs NEXT,
    which is how iptv tests failed for a leak they did not cause.

    Async on purpose, despite that meaning sync TestClient tests skip it.
    I tried a sync version that spun up its own event loop to close the
    resource; it broke 7 other tests, because tearing down a loop out from
    under async tests that share module state is worse than the leak. The
    remaining sync-test leak is one ResourceWarning, not a correctness
    problem — the smaller of the two harms.

    Autouse because the leak is invisible where it happens and only
    surfaces somewhere else — nobody would remember to opt in.
    """
    yield
    from hearqa_ai.iptv.creds_store import close_kms
    from hearqa_ai.shared.dynamodb import close_resource

    await close_resource()
    # O cliente KMS de `creds_store` é compartilhado pelo mesmo motivo e vaza do
    # mesmo jeito: `get_creds` decifra a senha em toda requisição de canais, e
    # abrir uma conexão KMS por chamada custava ~230 ms (medido). Fechar aqui
    # mantém a propriedade que este fixture existe para garantir — nenhum teste
    # herda a sessão pendurada de outro.
    await close_kms()


@pytest.fixture(autouse=True)
def _merged_song_store_is_silent_by_default(monkeypatch) -> None:
    """Keep the merged song store OUT of tests that did not ask for it.

    `find_all` and `search_party` now consult `song_store` before anything
    else and return early on a hit. Every test that drives them and stubs only
    the legacy store therefore reaches **live production DynamoDB** — and did:
    the read flip turned 15 green tests red, each reporting a write-path or
    seed-fallback bug that did not exist, while actually serving real rows.

    That is the same defect that made `test_youtube_quota` fail whenever the
    real daily quota was spent. A test that reaches production state is not
    testing this code, and it fails for reasons no one can reproduce locally.

    So the default is SILENT, and a test that wants the merged path stubs it
    with its own fixture data.

    STUB EVERY DOOR INTO THE STORE, not just the one you remember. Party used
    to have a second reader (`party.router._merged_menu`); deleting it is what
    fixed karaoke menus repeating the same recording. Then the artist page and
    the for-you rail started reading `by_artist` — a DIFFERENT entry point —
    and two tests in `test_degradation.py` immediately went red serving eight
    real Queen tracks from production, because they stubbed the providers and
    this fixture only knew about `_merged_lookup`.

    So the rule is per-ENTRY-POINT, not per-module: anything that can reach
    DynamoDB from a request path is silenced here, and a test that wants store
    data supplies its own.

    `raising=True` on every name, on purpose — if one moves, every test must
    fail loudly rather than quietly reach production DynamoDB, which is the
    exact failure this fixture exists to prevent.

    The store's own behaviour is covered by `tests/home/test_song_store.py`
    and `tests/home/test_song_key.py`, which use fixtures rather than the wire.
    """

    async def _miss(*_args, **_kwargs):
        return None

    async def _no_rows(*_args, **_kwargs):
        return []

    monkeypatch.setattr("hearqa_ai.home.discovery.search._merged_lookup", _miss)
    monkeypatch.setattr("hearqa_ai.home.discovery.song_store.by_artist", _no_rows)


@pytest.fixture(autouse=True)
def _no_production_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test must never WRITE to the real DynamoDB table.

    THE BUG THIS EXISTS FOR
    =======================
    `test_catalogue_first_radio.py` stubbed `station_pool.load` and `find_all`
    but not `save`, so the fan-out's real write landed in the PRODUCTION
    `s1|jazz||` station pool. `yt-99 / Real Artist - Real Song` sat as the
    SECOND track every real listener got when they asked for jazz — an
    unplayable id, in the one store with NO TTL, re-poisoned on every suite run.

    It hid because the assertion only checked that the fan-out FIRED. The stray
    write changed nothing about whether the test passed, so nothing went red.
    Found only by diffing the live table before and after a suite run.

    WHY IT PATCHES `_table` AND NOT THE WRITE FUNCTIONS
    ==================================================
    The obvious guard — patching `dynamodb.update_item`/`put_item`/... — does
    not work here: 33 modules do `from hearqa_ai.shared.dynamodb import
    put_items`, which binds the function into their OWN namespace at import
    time, so patching the source module changes nothing they call.

    Patching every one of those 33 is the same enumeration the fixture above
    already had to grow once ("the rule is per-ENTRY-POINT"). `_table()` is the
    single object every read AND write must go through, it is looked up at call
    time, and it cannot be bypassed by an import style.

    HOW THIS WAS VERIFIED (the guard does NOT turn the test red)
    ===========================================================
    `station_pool.save` swallows its own storage errors on purpose — a failed
    pool write must never break a station — so blocking the write does not make
    the offending test fail. Asserting "revert the fix, watch it go red" is
    therefore the WRONG check here, and believing it cost a detour.

    What was actually measured, against the live table: with the fix reverted
    and this fixture REMOVED, `s1|jazz||` gained `yt-99` (refreshedAt moved).
    With the fix reverted and this fixture PRESENT, refreshedAt did not move.
    That is the guarantee — corruption stopped, not a red test.

    READS ARE LEFT WORKING, deliberately. They cannot corrupt anything, and one
    test depends on a live `HOME#LASTFM` cache read — failing reads would turn a
    real coverage question into noise. Writes are the destructive half.
    """
    import hearqa_ai.shared.dynamodb as _ddb

    # ⚠️ O BANCO LOCAL NÃO É A TABELA REAL, e esta guarda existe para proteger
    # a tabela REAL. Com `HEARQA_LOCAL_STORE` apontando para um arquivo SQLite,
    # a escrita não alcança nuvem nenhuma — e bloqueá-la aqui impediria testar
    # justamente o backend local.
    #
    # ⚠️ E A CHECAGEM É POR VARIÁVEL DE AMBIENTE, NUNCA POR TIPO DO OBJETO.
    # Um `isinstance(tabela, LocalTable)` exigiria construir a tabela para
    # decidir — e construí-la já resolve credenciais na AWS. A variável é a
    # mesma coisa que o código de produção consulta, então as duas decisões
    # não podem divergir.
    # ⚠️ A DECISÃO É NA HORA DA CHAMADA, NÃO AQUI. Esta fixture é `autouse`, e
    # roda ANTES da fixture do teste que aponta `HEARQA_LOCAL_STORE` para um
    # arquivo temporário. Decidir agora leria a variável cedo demais: o teste
    # do banco local receberia a tabela embrulhada e as 23 escritas falhariam
    # como se fossem para a nuvem. Medido — foi exatamente o que aconteceu.
    from hearqa_ai.shared.local_store import usando_banco_local

    class _ReadOnlyTable:
        """Delegates reads; refuses the four mutating operations."""

        def __init__(self, real: Any) -> None:
            self._real = real

        def __getattr__(self, name: str) -> Any:
            if name in ("put_item", "update_item", "delete_item", "batch_writer"):
                def _boom(*_a: Any, **kw: Any):
                    key = kw.get("Key") or kw.get("Item") or {}
                    raise AssertionError(
                        f"test tried to {name}() the REAL DynamoDB table "
                        f"({str(key)[:120]}).\n"
                        "Stub the store function your code path calls. A stray "
                        "write here lands in PRODUCTION data — this guard "
                        "exists because a fake track was served in the live "
                        "jazz station to real users."
                    )
                return _boom
            return getattr(self._real, name)

    _real_table = _ddb._table

    async def _guarded():
        # O banco local é um arquivo SQLite — não é a tabela real, e é a tabela
        # real que esta guarda protege. Embrulhá-lo tornaria o backend local
        # intestável sem proteger nada.
        if usando_banco_local():
            return await _real_table()
        return _ReadOnlyTable(await _real_table())

    monkeypatch.setattr(_ddb, "_table", _guarded, raising=True)


@pytest.fixture(autouse=True)
def _no_live_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test must never reach a real AI provider.

    THE BUG THIS EXISTS FOR
    =======================
    Three tests asserted things they did not test, and passed for months
    because the model was UNREACHABLE rather than because the code was right:

      * `test_a_missing_response_means_no_answer` asserted "Last.fm cannot
        answer -> None", but `canonical_artist` falls through to a model. With
        credentials it returned "AC/DC" for "Thunderstruck" — a correct answer,
        failing a test that claimed to measure abstention.
      * `test_below_the_listener_floor_it_abstains` — same shape.
      * `test_a_single_artist_capture_cannot_evict_a_varied_pool` and two
        `test_station_pool` merge tests asserted pool ARITHMETIC while leaving
        the recording judge live, so a real model rejecting synthetic
        "song v1" rows made the counts come up short — INTERMITTENTLY, because
        a model does not answer identically twice.

    None of that was visible until `.env` was given the same Groq key
    production uses. Before that, `ai_provider` defaulted to "bedrock", which
    is denied for this account, so every call failed open and returned nothing
    — indistinguishable from a model with no answer.

    WHAT THIS DOES
    ==============
    Raises from `_agent.run`. Every model call site in this codebase already
    fails open, so a raise here lands as the same empty answer these tests were
    silently getting from a denied account — except it is now deliberate,
    offline, fast (the whole suite went 290s -> 103s; that gap was real network
    calls) and identical on every machine.

    A test that genuinely wants to exercise judging or attribution overrides
    these itself — a `monkeypatch.setattr` inside the test body wins over an
    autouse fixture.
    """

    # PATCHED AT `_agent`, NOT AT `judge_titles`/`guess_artist`.
    #
    # Those are the layer tests ABOUT model behaviour patch themselves —
    # `test_singalong` installs a broken `_agent` to prove a failed call is not
    # a verdict, `test_model_attribution` installs one returning a known string
    # to prove the echo guard is structural. Stubbing the public function shadows
    # all of that: six such tests went red, because the thing they exist to
    # exercise had been replaced with a constant.
    #
    # `_agent` is the single object every model call must go through, looked up
    # at call time, so guarding there blocks the network without taking the
    # seam those tests need. A `monkeypatch.setattr` in the test body still wins.
    class _SilentAgent:
        @staticmethod
        async def run(_prompt):
            raise RuntimeError(
                "a test reached a live model — patch `_agent` in the test if "
                "this call is the thing under test"
            )

    # ⚠️ TODOS OS `_agent`, e a lista curta era um buraco medido.
    #
    # Ela tinha DOIS módulos e o repositório tem treze que chamam modelo. Uma
    # sonda instalada em `judge_agent` contou, numa rodada de `tests/home`:
    #
    #     261 chamadas ao modelo durante a suíte
    #     257 delas de `shared/artist_of_upload.py`
    #
    # É exatamente o que o docstring acima diz que este fixture existe para
    # impedir — rede real dentro do teste, com o custo em segundos e a
    # fragilidade de um terceiro decidindo se o build fica verde.
    #
    # A lista é explícita, e não uma varredura por `rglob`: uma varredura
    # cresceria sozinha e silenciaria um módulo NOVO sem que ninguém decidisse
    # isso. Um módulo novo com modelo tem de aparecer aqui — e o teste
    # `test_todo_modelo_esta_guardado` faz essa cobrança ficar vermelha.
    for target in (
        "hearqa_ai.chats.titler._agent",
        "hearqa_ai.enrichment.cinematic_profile._agent",
        "hearqa_ai.enrichment.library_categories._agent",
        "hearqa_ai.home.discovery.attribute._agent",
        "hearqa_ai.home.discovery.cena_vizinha._agent",
        "hearqa_ai.home.discovery.classify._agent",
        "hearqa_ai.home.discovery.musicas_do_modelo._agent",
        "hearqa_ai.home.discovery.musicas_do_pedido._agent",
        "hearqa_ai.home.discovery.verify._agent",
        "hearqa_ai.home.conjunto._agent",
        "hearqa_ai.home.station_plan._agent",
        "hearqa_ai.intent.llm_extractor._agent",
        "hearqa_ai.iptv.chan_desc._agent",
        "hearqa_ai.iptv.epg_llm_match._agent",
        "hearqa_ai.iptv.genre._agent",
        "hearqa_ai.iptv.recommend._agent",
        "hearqa_ai.party.for_you._agent",
        "hearqa_ai.shared.artist_of_upload._agent",
        "hearqa_ai.shared.cena_do_artista._agente",
        "hearqa_ai.shared.dono_da_gravacao._agente",
        "hearqa_ai.shared.mesma_musica._agente",
        "hearqa_ai.shared.nome_real._agent",
        "hearqa_ai.shared.reconhecimento._agent",
        "hearqa_ai.shared.recording_judge._agent",
    ):
        monkeypatch.setattr(target, lambda *_a, **_k: _SilentAgent(), raising=False)


@pytest.fixture(autouse=True)
def _no_live_http(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Um teste nunca sai para a INTERNET.

    O BUG QUE ISTO EXISTE PARA IMPEDIR
    ==================================
    As outras duas guardas deste arquivo cobrem escrita no DynamoDB e modelo
    vivo, e as duas funcionaram — mas nada cobria HTTP. MEDIDO em 2026-09-14:
    um stub estreito de `_from_fanout` levantou `TypeError`, a exceção escapou,
    e `build_radio_batch` seguiu por caminhos que o stub existia para cortar. A
    suíte então chamou o Last.fm DE VERDADE, duas vezes:

        GET ws.audioscrobbler.com/2.0/?method=artist.getTopTracks&...&api_key=...

    Com a chave da API na URL, num log que vai para o terminal de quem rodar a
    suíte. E `search.list` do YouTube sai pelo mesmo caminho: são 100 CHAMADAS
    por dia para o produto inteiro, então uma suíte descuidada pode esgotar a
    cota de PRODUÇÃO e parar a música para todos os usuários até a meia-noite
    do Pacífico. Já aconteceu uma vez, numa varredura local.

    O EGRESSO, E NÃO A CONSTRUÇÃO — e a diferença foi MEDIDA
    ========================================================
    A primeira versão desta guarda levantava no `__init__` do cliente quando
    nenhum `transport=` era passado. Parecia certo e estava errado: **9 testes
    ficaram vermelhos e NENHUM deles tocava a rede**.

        tests/shared/test_agents.py          6   `tier1_agent()` monta um agente,
                                                 e `pydantic_ai` cria um cliente
                                                 na construção; o teste só afirma
                                                 `type(agent.model).__name__`
        tests/auth_bff/test_router.py        2   já fazia
                                                 `monkeypatch.setattr(httpx.AsyncClient,
                                                 "post", fake_post)` — a requisição
                                                 estava stubada, faltava só o cliente
        tests/iptv/test_tune.py              1   stuba `_probe_alive`; a sonda nem roda

    Construir um cliente NÃO abre soquete. O pecado é ENVIAR, e é por isso que a
    costura é o transporte — `AsyncHTTPTransport.handle_async_request` e
    `HTTPTransport.handle_request` são, literalmente, onde o soquete abre.

    ⚠️ E ISSO DISPENSA ISENÇÃO POR TESTE. `MockTransport` herda de
    `AsyncBaseTransport`/`BaseTransport`, e o `_TestClientTransport` do
    `fastapi.testclient` herda de `BaseTransport` — nenhum dos dois passa pelos
    transportes concretos que esta guarda patcha. Os 24 arquivos que usam
    `TestClient` e qualquer teste que injete um transporte continuam intactos
    POR CONSTRUÇÃO, sem marcador e sem lista de exceções.

    ⚠️ MESMA DISCIPLINA DAS OUTRAS DUAS: um ponto de estrangulamento único,
    resolvido em tempo de chamada — `_no_production_writes` patcha `_table`
    porque 33 módulos ligam as funções no import, `_no_live_model` patcha
    `_agent` e não as funções públicas.

    COMO UM TESTE SE ISENTA
    =======================
    `@pytest.mark.live` — é o marcador que este repositório já usa para "bate em
    terceiros", e `addopts` já o exclui por padrão. Os cinco testes marcados
    (LRCLIB, classify, singalong) existem para exercitar o fio e continuam
    funcionando com `-m live`.

    Fora isso, injete um transporte: `httpx.MockTransport(...)` responde sem
    rede e passa por esta guarda por construção. E, como nas outras duas, um
    `monkeypatch.setattr` no corpo do teste vence este fixture.

    PROVADO NOS DOIS SENTIDOS, com sonda descartável:

        GET real (async)       -> AssertionError   ✅ bloqueia
        GET real (sync, JWKS)  -> AssertionError   ✅ bloqueia
        MockTransport injetado -> 200              ✅ passa
        construir e fechar     -> sem erro         ✅ passa
    """
    if request.node.get_closest_marker("live"):
        return

    import httpx

    def _recusa(request_: "httpx.Request"):
        raise AssertionError(
            f"um teste tentou abrir HTTP para a internet ({request_.method} "
            f"{request_.url.host}{request_.url.path}).\n"
            "Stub o provedor que seu caminho chama, ou injete "
            "`transport=httpx.MockTransport(...)`. Um teste na rede gasta cota "
            "de PRODUÇÃO (search.list são 100 chamadas/dia para TODOS os "
            "usuários), vaza a chave da API no log e deixa o resultado nas mãos "
            "de um terceiro.\n"
            "Se ele DEVE bater em terceiros, marque `@pytest.mark.live`."
        )

    async def _bloqueia_async(self, request_, **_kw):
        _recusa(request_)

    def _bloqueia_sync(self, request_, **_kw):
        _recusa(request_)

    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", _bloqueia_async
    )
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _bloqueia_sync)
