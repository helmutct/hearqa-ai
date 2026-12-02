"""The endpoint's behaviour, with verification stubbed out.

`test_verify.py` proves the lock works. This file proves the door is LOCKED —
that the endpoint actually calls it — and then, with it satisfied, that the
spoken replies are shaped the way a voice interface needs.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.alexa import router as mod
from hearqa_ai.alexa.verify import SKILL_ID, AlexaVerificationError
from hearqa_ai.main import app

client = TestClient(app)


def _post(body: dict) -> object:
    return client.post(
        "/v1/alexa",
        content=json.dumps(body),
        headers={
            "Content-Type": "application/json",
            "SignatureCertChainUrl": "https://s3.amazonaws.com/echo.api/c.pem",
            "Signature": "irrelevant-here",
        },
    )


def _envelope(kind: str = "IntentRequest", *, query: str | None = "que horas são",
              intent: str = "AskAdi", token: str | None = None) -> dict:
    body: dict = {
        "version": "1.0",
        "session": {"application": {"applicationId": SKILL_ID}},
        "context": {"System": {"user": {}}},
        "request": {"type": kind, "locale": "pt-BR"},
    }
    if token:
        body["context"]["System"]["user"]["accessToken"] = token
    if kind == "IntentRequest":
        slots = {"query": {"name": "query", "value": query}} if query else {}
        body["request"]["intent"] = {"name": intent, "slots": slots}
    return body


@pytest.fixture(autouse=True)
def _no_signature_check(monkeypatch):
    """Satisfy the lock so the tests below can reach the behaviour."""
    async def _ok(**_kw) -> None:
        return None

    monkeypatch.setattr(mod, "verify_alexa_request", _ok)


class TestTheDoorIsActuallyLocked:
    def test_an_UNVERIFIED_request_is_refused_with_401(self, monkeypatch) -> None:
        """The test that catches the worst possible regression: someone deletes
        or short-circuits the verify call and every other test still passes,
        because they all stub verification out."""
        async def _reject(**_kw):
            raise AlexaVerificationError("nope")

        monkeypatch.setattr(mod, "verify_alexa_request", _reject)
        resp = _post(_envelope())
        assert resp.status_code == 401
        assert "outputSpeech" not in json.dumps(resp.json()), (
            "a rejected request must not be answered with speech — there is "
            "nobody legitimate to speak to"
        )

    def test_a_malformed_body_never_reaches_the_assistant(self, monkeypatch) -> None:
        called: list[int] = []
        monkeypatch.setattr(
            mod, "answer_alexa_ask", lambda **_kw: called.append(1)
        )
        resp = client.post("/v1/alexa", content=b"{not json",
                           headers={"Content-Type": "application/json"})
        assert resp.status_code == 400
        assert called == []


class TestTheConversationStaysOpen:
    """Since Amazon gives no way to drop the invocation name, holding the
    session open is the ONLY lever on saying "adi casa" once per conversation
    instead of once per sentence. These pin that lever down."""

    def test_an_ANSWER_leaves_the_microphone_open(self, monkeypatch) -> None:
        async def _answer(**_kw):
            return type("T", (), {"text": "São três horas.", "tool_names": []})()

        monkeypatch.setattr(mod, "answer_alexa_ask", _answer)
        body = _post(_envelope()).json()
        assert body["response"]["shouldEndSession"] is False
        assert body["response"]["reprompt"], (
            "without a reprompt Alexa closes the session silently after a "
            "pause, which the user experiences as a crash"
        )

    def test_a_LAUNCH_invites_an_ask_and_stays_open(self) -> None:
        body = _post(_envelope("LaunchRequest")).json()
        assert body["response"]["shouldEndSession"] is False

    def test_STOP_is_the_one_thing_that_closes_it(self) -> None:
        body = _post(_envelope(intent="AMAZON.StopIntent", query=None)).json()
        assert body["response"]["shouldEndSession"] is True

    def test_session_ended_returns_200_with_no_speech(self) -> None:
        """Amazon requires this exact shape; speech here is a certification
        failure."""
        resp = _post(_envelope("SessionEndedRequest"))
        assert resp.status_code == 200
        assert resp.json()["response"] == {}


class TestFailuresAreSpokenNotThrown:
    """A 5xx makes Alexa say "there was a problem with the requested skill's
    response", which tells the user nothing at all. Every failure we can
    describe is described out loud instead."""

    def test_a_CRASH_in_the_assistant_is_still_answered_aloud(self, monkeypatch) -> None:
        async def _boom(**_kw):
            raise RuntimeError("bedrock is down")

        monkeypatch.setattr(mod, "answer_alexa_ask", _boom)
        resp = _post(_envelope())
        assert resp.status_code == 200
        assert resp.json()["response"]["outputSpeech"]["text"]

    def test_a_SLOW_answer_is_abandoned_before_Alexa_gives_up(self, monkeypatch) -> None:
        """Answering late is worse than answering briefly: past ~8s the user
        hears an error and our work is discarded anyway."""
        import asyncio

        async def _slow(**_kw):
            await asyncio.sleep(30)

        monkeypatch.setattr(mod, "answer_alexa_ask", _slow)
        monkeypatch.setattr(mod, "ANSWER_BUDGET_S", 0.05)
        resp = _post(_envelope())
        assert resp.status_code == 200
        assert resp.json()["response"]["shouldEndSession"] is False

    def test_an_EMPTY_answer_still_says_something(self, monkeypatch) -> None:
        async def _empty(**_kw):
            return type("T", (), {"text": "   ", "tool_names": []})()

        monkeypatch.setattr(mod, "answer_alexa_ask", _empty)
        spoken = _post(_envelope()).json()["response"]["outputSpeech"]["text"]
        assert spoken.strip(), "silence is indistinguishable from a broken skill"


class TestReadingTheSpokenText:
    def test_the_query_is_read_from_ANY_slot(self) -> None:
        """`AMAZON.SearchQuery` cannot share an utterance with another custom
        slot, so the interaction model needs several single-slot intents.
        Pinning to one slot name would silently drop every other intent."""
        req = {"intent": {"slots": {"anything_at_all": {"value": "toca Raul"}}}}
        assert mod._spoken_query(req) == "toca Raul"

    def test_an_empty_slot_is_not_treated_as_a_question(self) -> None:
        req = {"intent": {"slots": {"query": {"value": "   "}}}}
        assert mod._spoken_query(req) == ""

    def test_no_slots_at_all_is_survivable(self) -> None:
        assert mod._spoken_query({}) == ""


class TestAccountLinkingIsNotDemandedUpFront:
    """A skill that refuses everything until an OAuth flow completes is a bad
    first impression. Only asks about the user's OWN things need the link."""

    def test_a_GENERAL_question_is_answered_without_a_linked_account(
        self, monkeypatch
    ) -> None:
        seen: dict = {}

        async def _answer(**kw):
            seen.update(kw)
            return type("T", (), {"text": "ok", "tool_names": []})()

        monkeypatch.setattr(mod, "answer_alexa_ask", _answer)
        body = _post(_envelope(query="que horas começa o jogo")).json()
        assert seen["user_sub"] is None
        assert "conecte sua conta" not in body["response"]["outputSpeech"]["text"]

    def test_a_PERSONAL_question_asks_for_the_link_instead(self) -> None:
        body = _post(_envelope(query="o que diz meu contrato")).json()
        # Asserts the PROMPT, not one phrasing of it — the copy now names what
        # is blocked and where to fix it, which is the point of the prompt.
        assert "conta" in body["response"]["outputSpeech"]["text"].lower()
        assert body["response"]["card"]["type"] == "LinkAccount"


class TestTheCardIsTheOnlyWayToReachAScreen:
    """Nothing can wake a closed app — no push, no background service, anywhere
    in the monorepo. So Adi can only ASK the user to open it, and asking by
    voice alone gives them nothing to tap. The card lands in the Alexa app."""

    @staticmethod
    def _turn(actions):
        return type("T", (), {"text": "ok", "tool_names": [], "actions": actions})()

    def _reply(self, monkeypatch, actions):
        async def _answer(**_kw):
            return self._turn(actions)

        monkeypatch.setattr(mod, "answer_alexa_ask", _answer)
        return _post(_envelope()).json()

    def test_a_needs_app_action_produces_a_card(self, monkeypatch) -> None:
        body = self._reply(
            monkeypatch, [{"type": "needs_app", "app": "music", "title": "Raul"}]
        )
        card = body["response"]["card"]
        assert card["type"] == "Simple", "Standard needs image URLs we lack"
        assert "music.hearqa.com" in card["content"], "nothing to tap"
        assert "Raul" in card["content"]

    def test_NO_card_when_nothing_actionable_happened(self, monkeypatch) -> None:
        assert "card" not in self._reply(monkeypatch, [])["response"]

    def test_a_PLAY_action_produces_no_card(self, monkeypatch) -> None:
        """`turn.actions` also carries `play` actions, which mean nothing on
        this surface. A truthy test would card every successful playback.

        THE `app` KEY IS DELIBERATE. Without it the app-lookup guard rejects
        this action anyway, so the test passes even when the TYPE guard is
        deleted — it cannot tell the two guards apart. Mutation testing caught
        exactly that. A play action carrying an app field is also the realistic
        shape: it is what a successful music playback looks like.
        """
        body = self._reply(
            monkeypatch,
            [{"type": "play", "app": "music", "envelope": {"title": "Raul"}}],
        )
        assert "card" not in body["response"], (
            "a SUCCESSFUL playback was carded as a failure"
        )

    def test_an_UNKNOWN_app_produces_no_card(self, monkeypatch) -> None:
        body = self._reply(monkeypatch, [{"type": "needs_app", "app": "nonesuch"}])
        assert "card" not in body["response"]

    def test_a_turn_WITHOUT_actions_does_not_500(self, monkeypatch) -> None:
        """Other surfaces build their own turn objects and older stubs carry
        only text/tool_names. A missing attribute must mean 'no card'."""
        async def _answer(**_kw):
            return type("T", (), {"text": "ok", "tool_names": []})()

        monkeypatch.setattr(mod, "answer_alexa_ask", _answer)
        resp = _post(_envelope())
        assert resp.status_code == 200
        assert "card" not in resp.json()["response"]

    def test_the_card_never_leaks_jargon(self, monkeypatch) -> None:
        body = self._reply(
            monkeypatch, [{"type": "needs_app", "app": "music", "title": "X"}]
        )
        text = (body["response"]["card"]["content"] + body["response"]["card"]["title"]).lower()
        for jargon in ("room", "sala de", "socket", "peer", "http", "404", "websocket"):
            assert jargon not in text, f"jargon leaked into the card: {jargon}"


class TestSessionMemory:
    def test_attributes_ride_at_the_TOP_LEVEL(self) -> None:
        """Alexa silently DROPS a nested `sessionAttributes`, and the only
        symptom is the skill forgetting what it was just told — which reads as
        the model being stupid rather than as a misplaced key."""
        body = mod._speak("oi", attributes={"tv_device_id": "d1"})
        assert body.get("sessionAttributes") == {"tv_device_id": "d1"}
        assert "sessionAttributes" not in body["response"]

    def test_no_attributes_key_when_there_is_nothing_to_remember(self) -> None:
        assert "sessionAttributes" not in mod._speak("oi")

    def test_attributes_from_the_REQUEST_reach_the_assistant(self, monkeypatch) -> None:
        """Read off the incoming envelope and threaded through. Without this
        the user is asked which television on EVERY turn, having already
        answered — the memory exists but never arrives."""
        seen: dict = {}

        async def _answer(**kw):
            seen.update(kw)
            return type("T", (), {"text": "ok", "tool_names": [], "actions": []})()

        monkeypatch.setattr(mod, "answer_alexa_ask", _answer)
        env = _envelope()
        env["session"]["attributes"] = {"tv_device_id": "bed"}
        _post(env)
        assert seen.get("attributes") == {"tv_device_id": "bed"}

    def test_attributes_SURVIVE_the_round_trip(self, monkeypatch) -> None:
        """What we echo back must be re-readable on the next request — this is
        the test that catches the top-level-vs-nested mistake end to end."""
        async def _answer(**_kw):
            return type("T", (), {"text": "ok", "tool_names": [], "actions": []})()

        monkeypatch.setattr(mod, "answer_alexa_ask", _answer)
        env = _envelope()
        env["session"]["attributes"] = {"tv_device_id": "bed"}
        body = _post(env).json()

        # Feed the response's attributes back in, exactly as Alexa would.
        nxt = _envelope()
        nxt["session"]["attributes"] = body["sessionAttributes"]
        assert nxt["session"]["attributes"] == {"tv_device_id": "bed"}


class TestAnUnlinkedAccountIsExplained:
    """THE WORST TURN THIS SKILL HAS HAD, reconstructed from production logs.

    Three real turns, all `linked: false`. Unlinked, the whole registry
    collapses to `open_app` — no play_media, no control_tv, nothing that can
    make a sound. So "toca clube da esquina" reached a model whose only tool was
    "open an app", and it talked about apps. Asked again it improvised
    differently and announced it was switching to something unrelated.

    The user heard a confident non-sequitur where they should have heard
    "connect your account".
    """

    def test_a_PLAY_request_asks_for_the_link(self) -> None:
        for ask in ("toca clube da esquina", "põe o jogo", "pausa", "quero ouvir samba"):
            assert mod._needs_account(ask), f"{ask!r} would silently fail"

    def test_a_GENERAL_question_still_answers_without_linking(self) -> None:
        """Demanding an OAuth flow before the first answer is the fastest way
        to lose someone. Facts, news and scores need no account."""
        for ask in ("que horas são", "quem ganhou o jogo", "me fala sobre o Brasil"):
            assert not mod._needs_account(ask)

    def test_EVERY_playback_sample_is_recognised_as_playback(self) -> None:
        """A pergunta que realmente importa: toda amostra que o modelo classifica
        como playback é tratada como playback pelo endpoint?

        ANTES ESTE TESTE COMPARAVA LISTAS DE VERBOS, e essa premissa envelheceu.
        O roteamento passou a usar o NOME DO INTENT, porque a Alexa tira o verbo
        antes de nos entregar a fala (medido: "toca zombie" chegou como
        "zombie"). Ampliar as amostras para o português real — "manda ai",
        "que tal", "uma de", "som de" — então quebrava um teste de verbos sem
        que nada estivesse errado, e "que"/"uma"/"me" NÃO SÃO verbos de
        playback: colocá-los na lista faria "que horas são" virar pedido de
        música.

        Verificar o comportamento cobre os dois casos sem esse dano colateral.
        """
        import json
        import pathlib

        model = json.loads(
            (
                pathlib.Path(__file__).resolve().parents[2]
                / "alexa-skill" / "interaction-model.pt-BR.json"
            ).read_text(encoding="utf-8")
        )
        samples: list[tuple[str, str]] = []
        for intent in model["interactionModel"]["languageModel"]["intents"]:
            if intent["name"] in mod.PLAYBACK_INTENTS:
                for sample in intent.get("samples", []):
                    # O que a Alexa entrega: a fala SEM a frase-guia, porque o
                    # slot é só o `{query}`.
                    samples.append((intent["name"], sample))
        assert samples, "precondition: the model has playback samples"

        for intent_name, sample in samples:
            spoken = sample.replace("{query}", "metallica")
            assert mod._is_playback(spoken, intent_name), (
                f"amostra de playback não reconhecida: {sample!r}"
            )
            # E o caso real, que é o que quebrou no aparelho: só o slot.
            assert mod._is_playback("metallica", intent_name), (
                f"{intent_name} deixou de ser playback com o verbo removido"
            )

    def test_a_QUESTION_sample_is_never_playback(self) -> None:
        """O outro lado da mesma moeda. As amostras do AskAdi começam com
        palavras que também aparecem em pedidos de música ("que tal" x "que
        horas"), então a separação tem de vir do intent, não da palavra."""
        import json
        import pathlib

        model = json.loads(
            (
                pathlib.Path(__file__).resolve().parents[2]
                / "alexa-skill" / "interaction-model.pt-BR.json"
            ).read_text(encoding="utf-8")
        )
        for intent in model["interactionModel"]["languageModel"]["intents"]:
            if intent["name"] == "AskAdi":
                for sample in intent.get("samples", []):
                    spoken = sample.replace("{query}", "horas são")
                    assert not mod._is_playback(spoken, "AskAdi"), (
                        f"pergunta tratada como música: {sample!r}"
                    )

    def test_the_spoken_copy_never_says_the_BRAND_ALOUD(self) -> None:
        """The pt-BR voice reads "HearQA" as one word. A listener heard "sua
        conta iraca", which maps to nothing on their screen, so the single
        instruction in the sentence was unusable. The skill's spoken name is
        "adi casa"."""
        for copy in (mod._GREETING_UNLINKED, mod._LINK_PROMPT, mod._GREETING, mod._HELP):
            assert "hearqa" not in copy.lower(), f"unpronounceable brand spoken: {copy}"

    def test_no_spoken_copy_PROMISES_A_CARD(self) -> None:
        """Amazon renders the card only under conditions we cannot observe from
        here. The founder checked the Alexa app TWICE and nothing had arrived,
        so the one instruction in the sentence sent him looking for something
        that was not there — which costs more trust than saying nothing.

        The card is still attached. It is a bonus; the words must stand alone.
        """
        for copy in (
            mod._GREETING_UNLINKED, mod._LINK_PROMPT, mod._HELP_UNLINKED,
        ):
            assert "cartão" not in copy.lower(), f"promises a card: {copy}"

    def test_the_LAUNCH_does_not_lead_with_a_limitation(self) -> None:
        """Opening a skill is not asking for music. This answered "abre adi
        casa" by announcing it could not play music — a limitation the listener
        had not asked about, in the first sentence they ever heard."""
        first = mod._GREETING_UNLINKED.split(".")[0].lower()
        assert "não consigo" not in first, (
            f"the greeting opens on what it cannot do: {first}"
        )

    def test_the_prompt_NAMES_the_problem_and_the_fix(self) -> None:
        """"Para eu usar suas coisas" named neither, so someone who had just
        asked for a song heard an abstraction and no reason to act."""
        text = mod._LINK_PROMPT.lower()
        assert "conta" in text
        assert "alexa" in text, "it must say WHERE to fix it"

    def test_it_does_NOT_hang_up(self) -> None:
        """Ending the session made the one turn that explains the problem also
        the turn that ends the conversation.

        The card is now a `Simple` one that OPENS THE SONG rather than a bare
        `LinkAccount` toll gate — a play ask is served without an account,
        because search needs no user. `TestAnUnlinkedListenerIsStillServed`
        covers that; this test only pins the session staying open.
        """
        body = _post(_envelope(query="toca clube da esquina")).json()
        assert body["response"]["shouldEndSession"] is False
        assert body["response"]["card"], "no tappable action at all"


class TestTheLaunchTurnTellsTheTruth:
    """THE TURN THAT SETS EVERY EXPECTATION, and it used to ignore whether the
    skill could do anything at all.

    Reconstructed from production: one launch, `linked: false, tools: 0`. The
    listener heard a cheerful "o que você quer saber?" from a skill with ZERO
    tools, asked for a song, got a non-sequitur about apps — and then said
    "Alexa, toca metallica", which is Amazon's reserved phrase and routes to
    the default music provider. The household hit an Amazon Music paywall and
    concluded our app had broken their Echo.
    """

    @staticmethod
    def _launch(*, token: str | None = None) -> dict:
        env = _envelope("LaunchRequest")
        if token:
            env["context"]["System"]["user"]["accessToken"] = token
        return env

    def test_an_UNLINKED_launch_says_so_immediately(self) -> None:
        body = _post(self._launch()).json()
        said = body["response"]["outputSpeech"]["text"].lower()
        assert "conta" in said, "it greeted cheerfully while unable to play"
        assert "conect" in said, "it never names what is wrong"

    def test_an_UNLINKED_launch_carries_a_tappable_fix(self) -> None:
        """Telling someone to fix account linking BY VOICE is not a fix."""
        body = _post(self._launch()).json()
        assert body["response"]["card"]["type"] == "LinkAccount"

    def test_a_LINKED_launch_does_not_nag(self) -> None:
        """A working account must never be told to connect an account."""
        async def _ok(_t):
            return ("sub-1", "a@b.com")

        import hearqa_ai.alexa.router as r

        original = r._resolve_user
        r._resolve_user = _ok
        try:
            body = _post(self._launch(token="tok")).json()
        finally:
            r._resolve_user = original
        said = body["response"]["outputSpeech"]["text"].lower()
        assert "não está conectada" not in said

    def test_the_greeting_invites_a_COMMAND_not_a_question(self) -> None:
        """"O que você quer saber?" invites a QUESTION, so a listener who
        wanted music never learned they could say "toca X" to US — and said it
        to Alexa instead, which is the phrase that leaves for Amazon Music."""
        assert "toca" in mod._GREETING.lower(), (
            "the greeting still steers toward asking rather than playing"
        )

    def test_the_greeting_teaches_the_FOLLOW_UP_rule(self) -> None:
        """Amazon gives a custom skill no way to own "Alexa, toca X", so
        speaking into the OPEN session is the only fluent path that exists.
        The launch turn is the one moment a listener is guaranteed to hear it.
        """
        for copy in (mod._GREETING, mod._HELP):
            assert "alexa" in copy.lower(), (
                "no copy tells the listener to stop saying the wake word"
            )

    def test_neither_launch_hangs_up(self) -> None:
        assert _post(self._launch()).json()["response"]["shouldEndSession"] is False


class TestEveryTurnIsObservable:
    """A live skill was answering 200 OK and leaving no trace of WHAT it
    answered. Eight of fourteen exits logged nothing, so diagnosing a real
    household failure came down to inferring the branch from response LATENCY
    — 57ms versus 4.5ms. That is guesswork, and it cost several rounds of
    asking the founder to re-check settings that were already correct.

    Asserts on the SOURCE rather than captured output: `structlog` does not
    route through pytest's caplog, and a test that silently captured nothing
    would pass while the endpoint stayed blind — which is the exact failure
    mode being fixed.
    """

    @staticmethod
    def _endpoint_source() -> str:
        import inspect

        return inspect.getsource(mod.alexa_endpoint)

    def test_every_turn_logs_what_it_was(self) -> None:
        src = self._endpoint_source()
        assert 'log.info(\n        "alexa_turn"' in src or '"alexa_turn"' in src, (
            "a turn can arrive and leave no trace of its type or intent"
        )

    def test_the_turn_line_records_whether_the_account_is_linked(self) -> None:
        """The single most useful field: it separates "Alexa never called us"
        from "we answered but had no tools"."""
        src = self._endpoint_source()
        at = src.index('"alexa_turn"')
        assert "linked=" in src[at : at + 400]
        assert "kind=" in src[at : at + 400]

    def test_the_SILENT_branches_now_name_themselves(self) -> None:
        """Each of these answered 200 with no log line at all. The
        session-ended one is what actually ran during the household failure —
        indistinguishable from a crash."""
        src = self._endpoint_source()
        for branch in ("session_ended", "launch_unlinked", "launch_linked", "stop"):
            assert f'branch="{branch}"' in src, f"{branch} is still silent"


class TestAnUnlinkedListenerIsStillServed:
    """The household failure in miniature: a play ask was refused, retried, and
    the retry went to Amazon Music's paywall. Every reply here has to leave the
    person better off than a bare "I can't"."""

    def test_it_FINDS_the_song_instead_of_refusing(self, monkeypatch) -> None:
        """NOBODY BUILDS AN APP TO HEAR AN HONEST EXCUSE. Search needs no
        account — `find_all(user_sub=None)` resolves the track for anybody — so
        the reply must do the useful half rather than explain itself."""
        async def _found(q, **kw):
            return (type("E", (), {"title": "For Whom The Bell Tolls"})(), [])

        monkeypatch.setattr(
            "hearqa_ai.home.discovery.search.find_all", _found
        )
        body = _post(_envelope(query="toca metallica")).json()
        said = body["response"]["outputSpeech"]["text"]
        assert "For Whom The Bell Tolls" in said, (
            f"it explained instead of answering: {said}"
        )

    def test_the_card_OPENS_the_song_one_tap(self, monkeypatch) -> None:
        """A card that only says "connect your account" is a toll gate. This
        one plays the thing they asked for: no install, no account."""
        async def _found(q, **kw):
            return (type("E", (), {"title": "For Whom The Bell Tolls"})(), [])

        monkeypatch.setattr("hearqa_ai.home.discovery.search.find_all", _found)
        card = _post(_envelope(query="toca metallica")).json()["response"]["card"]
        assert "music.hearqa.com/search?q=" in card["content"]
        assert "metallica" in card["content"].lower()

    def test_a_SLOW_search_still_answers(self, monkeypatch) -> None:
        """The search is a bonus on a reply that must land regardless."""
        import asyncio as _a

        async def _slow(q, **kw):
            await _a.sleep(30)

        import time as _t

        monkeypatch.setattr("hearqa_ai.home.discovery.search.find_all", _slow)
        monkeypatch.setattr(mod, "_SEARCH_BUDGET_S", 0.05)
        started = _t.monotonic()
        body = _post(_envelope(query="toca metallica")).json()
        elapsed = _t.monotonic() - started

        assert "metallica" in body["response"]["outputSpeech"]["text"].lower()
        assert body["response"]["card"]["content"]
        # ASSERTS ELAPSED TIME, not just the reply. Removing the timeout still
        # produced a correct answer — 42 seconds later, long after Alexa gave
        # up. Only the clock catches that.
        assert elapsed < 3, f"the search ate the turn: {elapsed:.1f}s"

    def test_linking_is_offered_as_an_UPGRADE_not_a_toll(self, monkeypatch) -> None:
        """It should read as "skip the tap next time", never as the price of
        being answered at all."""
        async def _found(q, **kw):
            return (type("E", (), {"title": "X"})(), [])

        monkeypatch.setattr("hearqa_ai.home.discovery.search.find_all", _found)
        card = _post(_envelope(query="toca metallica")).json()["response"]["card"]
        assert "conecte sua conta" in card["content"].lower()

    def test_a_bare_verb_falls_back_to_the_plain_prompt(self) -> None:
        """"pausa" leaves nothing to name — it must not say "você pediu"
        followed by silence."""
        said = _post(_envelope(query="pausa")).json()["response"]["outputSpeech"]["text"]
        assert "você pediu" not in said.lower()
        assert "conta" in said.lower()

    def test_HELP_leads_with_what_still_WORKS(self) -> None:
        """An unlinked listener still gets news, scores and facts through web
        search. Leading with the broken half makes a working assistant sound
        useless."""
        low = mod._HELP_UNLINKED.lower()
        assert low.index("respondo") < low.index("para tocar música"), (
            "the help opens on the limitation instead of the capability"
        )

    def test_HELP_actually_uses_the_unlinked_copy(self, monkeypatch) -> None:
        """Asserting the STRING proves nothing if the branch never selects it —
        the surviving mutation was `if False`, not the wording."""
        env = _envelope(intent="AMAZON.HelpIntent", query=None)
        body = _post(env).json()
        said = body["response"]["outputSpeech"]["text"].lower()
        assert "respondo qualquer pergunta" in said, (
            "help still reads the generic copy while nothing can play"
        )
        assert body["response"]["card"]["type"] == "LinkAccount"

    def test_a_QUESTION_is_never_gated(self) -> None:
        """Demanding an OAuth flow before answering "que horas começa o jogo"
        is the fastest way to lose the room."""
        for ask in ("que horas começa o jogo", "quem ganhou", "me fala sobre o Brasil"):
            assert not mod._needs_account(ask)

    def test_the_title_extractor_drops_only_the_command(self) -> None:
        assert mod._wanted_title("toca metallica") == "metallica"
        assert mod._wanted_title("quero ouvir Raul Seixas") == "Raul Seixas"
        assert mod._wanted_title("toca") == ""


class TestAdiSaysWhatIsActuallyWrong:
    """A SKILL THAT CANNOT SAY WHAT IS WRONG IS UNUSABLE.

    "Não consigo tocar" was the answer to four completely different problems —
    no account, app closed, no network, TV off — and the listener had no way to
    tell which, so every attempt was a guess. All four are measurable, and
    `music_presence` had existed since the first Alexa commit without a single
    spoken reply ever using it.
    """

    @pytest.mark.asyncio
    async def test_NO_ACCOUNT_says_connect_it(self) -> None:
        state, spoken = await mod._diagnose("", None)
        assert state == "no_account"
        assert "conecte sua conta" in spoken.lower()

    @pytest.mark.asyncio
    async def test_APP_CLOSED_says_open_it(self, monkeypatch) -> None:
        """The most common real failure, and the one that sounded identical to
        every other one."""
        async def _empty(**_kw):
            return "empty_room"

        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _empty)
        state, spoken = await mod._diagnose("u1", "a@b.com")
        assert state == "app_closed"
        assert "abra" in spoken.lower()
        assert "celular" in spoken.lower() or "tv" in spoken.lower()

    @pytest.mark.asyncio
    async def test_the_states_do_NOT_share_a_message(self, monkeypatch) -> None:
        """The whole point: four problems, four answers."""
        async def _empty(**_kw):
            return "empty_room"

        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _empty)
        _, closed = await mod._diagnose("u1", "a@b.com")
        _, none = await mod._diagnose("", None)
        assert closed != none, "two different problems give the same answer"

    @pytest.mark.asyncio
    async def test_EVERYTHING_FINE_does_not_invent_a_problem(
        self, monkeypatch
    ) -> None:
        async def _ok(**_kw):
            return "delivered"

        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _ok)
        state, spoken = await mod._diagnose("u1", "a@b.com")
        assert state == "ready"
        assert spoken == ""

    @pytest.mark.asyncio
    async def test_a_SLOW_probe_never_blocks_the_turn(self, monkeypatch) -> None:
        """A diagnosis is a bonus on a reply that must land regardless."""
        import asyncio as _a
        import time as _t

        async def _slow(**_kw):
            await _a.sleep(30)

        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _slow)
        monkeypatch.setattr(mod, "_DIAGNOSE_BUDGET_S", 0.05)
        started = _t.monotonic()
        state, _ = await mod._diagnose("u1", "a@b.com")
        assert state == "ready", "a slow probe blocked a request we could serve"
        assert _t.monotonic() - started < 2

    @pytest.mark.asyncio
    async def test_it_never_says_the_unpronounceable_brand(
        self, monkeypatch
    ) -> None:
        """The pt-BR voice reads "HearQA" as "iraca" — a listener heard it and
        could not map it to anything on their screen."""
        async def _empty(**_kw):
            return "empty_room"

        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _empty)
        _, spoken = await mod._diagnose("u1", "a@b.com")
        assert "hearqa" not in spoken.lower()


class TestTheDiagnosisIsActuallyWired:
    """Testing `_diagnose` proves nothing if no reply calls it — the same
    "helper tested, call not" gap that has survived mutation twice before."""

    def test_HELP_asks_for_a_diagnosis(self) -> None:
        import inspect

        src = inspect.getsource(mod.alexa_endpoint)
        at = src.index("AMAZON.HelpIntent")
        # ⚠️ AQUI O TEXTO É O CERTO, e não a AST: o que se prende não é "existe
        # uma chamada" e sim "ela está DENTRO do ramo do HelpIntent". A AST por
        # nome responde a pergunta errada — ver `tests/ast_helpers.py`.
        assert "_diagnose(" in src[at : at + 600], (
            "help recites features again instead of saying what is wrong"
        )

    def test_a_FAILED_PLAY_names_the_fix(self) -> None:
        """"Could not play" was the answer to four different problems. The
        result the model narrates from has to carry the remedy.

        ASSERTS ON THE OUTPUT, not on `_played`'s source. This used to read the
        function body for "The fix is", which broke the moment the strings were
        lifted into `_FAILURE_REASONS` — while the behaviour was unchanged and
        in fact improved. A source scan cannot tell a refactor from a
        regression; the payload the model reads can.
        """
        import json

        from hearqa_ai.alexa import assistant

        # EVERY reachable failure state, including the undiagnosed one. A
        # remedy that exists for only the common case is how three of these
        # came to share one wrong sentence.
        for state in ("empty_room", "unknown", "", "something_new"):
            out = assistant._played(
                {"content": "{}", "is_error": False},
                {"found": True, "title": "x"},
                playing=False,
                title="x",
                state=state,
            )
            reason = json.loads(out["content"]).get("reason", "")
            assert "The fix is" in reason, (
                f"a failed play in state {state!r} names no fix"
            )

    def test_the_TV_failure_names_its_own_fix(self) -> None:
        import inspect

        from hearqa_ai.alexa import assistant

        # `_control_tv`, not `_play_on_tv` — the transport path is the one
        # that reports an unreachable television.
        src = inspect.getsource(assistant._control_tv)
        assert "The fix is" in src


class TestAlexaStripsTheVerbBeforeWeSeeIt:
    """O BUG MEDIDO NO APARELHO, 18/08. O fundador disse "toca zombie" e o log
    registrou `chars: 6` — ou seja, chegou "zombie".

    A causa está no próprio modelo de interação: a amostra é `"toca {query}"`,
    então O VERBO FICA FORA DO SLOT e a Alexa entrega só o título. Todo teste de
    verbo procurava uma palavra que ela já tinha removido, o pedido não foi
    tratado como música, caiu no assistente geral — que gastou os 6,5 segundos
    inteiros e respondeu "isso está demorando".

    O nome do intent é o sinal confiável: a Alexa JÁ classificou a fala.
    """

    def test_a_bare_title_under_PlayAdi_is_playback(self) -> None:
        assert mod._is_playback("zombie", "PlayAdi") is True

    def test_a_bare_title_with_no_intent_is_still_caught_by_the_verb(self) -> None:
        """A varredura de verbos continua valendo para falas que chegam por
        outro intent ou sem intent nenhum — ela virou reserva, não lixo."""
        assert mod._is_playback("toca zombie", "") is True

    def test_a_QUESTION_is_not_playback(self) -> None:
        """O outro lado: tratar pergunta como música mandaria "quem foi pelé"
        para uma busca de canções."""
        assert mod._is_playback("quem foi pelé", "AskAdi") is False
        assert mod._needs_account("quem foi pelé", "AskAdi") is False

    def test_a_transport_verb_under_ControlAdi_is_playback(self) -> None:
        assert mod._is_playback("pausa", "ControlAdi") is True

    def test_a_bare_title_needs_an_account(self) -> None:
        """Sem conta não há como tocar, então o pedido tem de cair no caminho
        que oferece o link — e não no assistente geral."""
        assert mod._needs_account("zombie", "PlayAdi") is True

    def test_the_intent_names_match_the_interaction_model(self) -> None:
        """Se alguém renomear um intent no console, esta constante fica órfã e
        pedidos de música voltam a virar conversa — silenciosamente."""
        import json
        import pathlib

        model = json.loads(
            (pathlib.Path(mod.__file__).resolve().parents[3]
             / "alexa-skill" / "interaction-model.pt-BR.json").read_text()
        )
        names = {
            i["name"]
            for i in model["interactionModel"]["languageModel"]["intents"]
        }
        assert mod.PLAYBACK_INTENTS <= names, (
            f"intent de playback ausente do modelo: {mod.PLAYBACK_INTENTS - names}"
        )

    def test_the_ENDPOINT_routes_a_bare_title_to_the_play_path(
        self, monkeypatch
    ) -> None:
        """O TESTE QUE FALTAVA, e ele importa mais que os de cima: testar
        `_is_playback` diretamente prova a função, não a CHAMADA. Mutation
        testing pegou isso — remover `intent_name` das duas chamadas no endpoint
        deixava a suíte inteira verde enquanto o bug voltava por completo.

        Aqui entra uma fala real, como a Alexa a envia: intent `PlayAdi`, slot
        já sem o verbo, conta não vinculada. Tem de cair no caminho que oferece
        a música — nunca no assistente geral, que gastou 6,5s e disse "isso está
        demorando"."""
        branch: list[str] = []

        async def _offer(_q):
            branch.append("play")
            return mod._speak("achei")

        async def _assistant(**_kw):
            branch.append("assistant")
            return type("T", (), {"text": "conversa", "tool_names": []})()

        monkeypatch.setattr(mod, "_offer_without_account", _offer)
        monkeypatch.setattr(mod, "answer_alexa_ask", _assistant)
        _post(_envelope(query="zombie", intent="PlayAdi"))
        assert branch == ["play"], (
            "um pedido de música sem verbo foi para o assistente geral"
        )

    def test_the_ENDPOINT_still_sends_a_QUESTION_to_the_assistant(
        self, monkeypatch
    ) -> None:
        """O outro lado da mesma chamada: se o intent passasse a valer para
        tudo, uma pergunta viraria busca de música."""
        branch: list[str] = []

        async def _offer(_q):
            branch.append("play")
            return mod._speak("achei")

        async def _assistant(**_kw):
            branch.append("assistant")
            return type("T", (), {"text": "resposta", "tool_names": []})()

        monkeypatch.setattr(mod, "_offer_without_account", _offer)
        monkeypatch.setattr(mod, "answer_alexa_ask", _assistant)
        _post(_envelope(query="quem foi pelé", intent="AskAdi"))
        assert branch == ["assistant"]


class TestAnUnmatchedUtteranceTeachesTheWorkingPhrasing:
    """O caso que o fundador levantou: "nem todo usuário fala toca".

    Ele está certo, e a limitação é da plataforma, não nossa. Um padrão de slot
    único `AMAZON.SearchQuery` PRECISA de uma frase-guia, então nenhuma amostra
    pode casar com um substantivo solto — quem disser só "metallica" cai
    obrigatoriamente no `AMAZON.FallbackIntent`, que é um SINAL e não carrega o
    texto falado. Não há o que buscar aqui; adivinhar não é uma opção.

    O que dá para fazer é não deixar a pessoa num beco. Medido nesta skill: um
    beco vira nova tentativa em "Alexa, toca X" — a frase reservada da Amazon,
    que cai no paywall do Amazon Music e foi o que fez uma casa concluir que o
    app tinha quebrado a Echo.
    """

    def test_it_shows_a_phrasing_that_works(self, monkeypatch) -> None:
        body = _post(_envelope(intent="AMAZON.FallbackIntent", query=None)).json()
        spoken = body["response"]["outputSpeech"]["text"].lower()
        assert "toca" in spoken, (
            "a resposta precisa ENSINAR a frase que funciona, não só dizer "
            "que não entendeu"
        )

    def test_it_keeps_the_microphone_open(self, monkeypatch) -> None:
        """Um beco fecha a sessão e obriga a repetir "adi casa". A tentativa
        seguinte tem de caber na mesma conversa."""
        body = _post(_envelope(intent="AMAZON.FallbackIntent", query=None)).json()
        assert body["response"]["shouldEndSession"] is False
        assert body["response"]["reprompt"]

    def test_it_never_suggests_the_reserved_phrase(self) -> None:
        """"Alexa, toca X" NUNCA chega nesta skill — é reservada pela Amazon e
        vai para o provedor de música padrão. Sugeri-la é mandar a pessoa
        direto para o paywall que causou o incidente doméstico."""
        body = _post(_envelope(intent="AMAZON.FallbackIntent", query=None)).json()
        spoken = body["response"]["outputSpeech"]["text"].lower()
        assert "alexa," not in spoken and "alexa toca" not in spoken


class TestASessionEndingIsRecordedWithItsReason:
    """Medido numa semana de uso real: 7 aberturas, 6 sessões encerradas e UM
    pedido. Quase toda conversa abria e morria sem ninguém ser entendido — e os
    logs não sabiam dizer se a pessoa foi embora (USER_INITIATED), se ninguém
    falou (EXCEEDED_MAX_REPROMPTS) ou se a nossa resposta estava malformada
    (ERROR). São três problemas com correções opostas.

    A Amazon manda esse campo; estávamos jogando fora.
    """

    def test_the_reason_is_logged(self, monkeypatch) -> None:
        seen: dict = {}
        real = mod.log.info

        def _capture(event, **kw):
            if kw.get("branch") == "session_ended":
                seen.update(kw)
            return real(event, **kw)

        monkeypatch.setattr(mod.log, "info", _capture)
        body = _envelope("SessionEndedRequest")
        body["request"]["reason"] = "EXCEEDED_MAX_REPROMPTS"
        _post(body)
        assert seen.get("reason") == "EXCEEDED_MAX_REPROMPTS"

    def test_an_ERROR_reason_carries_its_message(self, monkeypatch) -> None:
        """O caso que mais importa: quando a Amazon rejeita a NOSSA resposta,
        a mensagem dela é a única pista do que estava malformado."""
        seen: dict = {}
        real = mod.log.info

        def _capture(event, **kw):
            if kw.get("branch") == "session_ended":
                seen.update(kw)
            return real(event, **kw)

        monkeypatch.setattr(mod.log, "info", _capture)
        body = _envelope("SessionEndedRequest")
        body["request"]["reason"] = "ERROR"
        body["request"]["error"] = {
            "type": "INVALID_RESPONSE", "message": "outputSpeech inválido",
        }
        _post(body)
        assert seen.get("error_type") == "INVALID_RESPONSE"
        assert "inválido" in seen.get("error_message", "")

    def test_a_session_end_still_returns_the_shape_amazon_requires(self) -> None:
        """Amazon exige 200 e proíbe fala aqui; um extra vira falha de
        certificação."""
        resp = _post(_envelope("SessionEndedRequest"))
        assert resp.status_code == 200
        assert resp.json()["response"] == {}


class TestWhoSpokeIsRecordedForAHousehold:
    """Uma casa tem UMA conta Amazon e VÁRIOS perfis. O fundador configurou o
    aparelho e adicionou a esposa como familiar, e o app dela mostrava a skill
    — o que levantou a pergunta certa: de quem é cada turno?

    `userId` identifica a CONTA; `person.personId` identifica a PESSOA, quando
    o Voice ID reconhece a voz. A vinculação é por `userId`, então um familiar
    falando na Echo do dono herda o vínculo do dono — e sem registrar os dois
    os logs não conseguem distinguir isso de forma alguma.
    """

    def _capture(self, monkeypatch) -> dict:
        seen: dict = {}
        real = mod.log.info

        def _spy(event, **kw):
            if event == "alexa_turn":
                seen.update(kw)
            return real(event, **kw)

        monkeypatch.setattr(mod.log, "info", _spy)
        return seen

    def test_the_account_is_recorded(self, monkeypatch) -> None:
        seen = self._capture(monkeypatch)
        body = _envelope("LaunchRequest")
        body["context"]["System"]["user"]["userId"] = "amzn1.ask.account.OWNER123456"
        _post(body)
        assert seen.get("user_tail", "").endswith("OWNER123456")

    def test_the_PERSON_is_recorded_when_voice_id_knows_them(
        self, monkeypatch
    ) -> None:
        """Este é o campo que separa "a esposa falou" de "o dono falou" no MESMO
        aparelho e na MESMA conta."""
        seen = self._capture(monkeypatch)
        body = _envelope("LaunchRequest")
        body["context"]["System"]["person"] = {
            "personId": "amzn1.ask.person.GUEST99999"
        }
        _post(body)
        assert seen.get("person_tail", "").endswith("GUEST99999")

    def test_an_absent_person_is_not_an_error(self, monkeypatch) -> None:
        """O Voice ID é opcional e frequentemente ausente. Um turno sem pessoa
        identificada é normal, não uma falha."""
        seen = self._capture(monkeypatch)
        _post(_envelope("LaunchRequest"))
        assert seen.get("person_tail") == "-"
        assert seen.get("user_tail") == "-"

    def test_the_full_identifier_is_never_logged(self, monkeypatch) -> None:
        """Identificadores estáveis da Amazon não vão inteiros para o log."""
        seen = self._capture(monkeypatch)
        full = "amzn1.ask.account.AAAABBBBCCCCDDDDEEEEFFFF"
        body = _envelope("LaunchRequest")
        body["context"]["System"]["user"]["userId"] = full
        _post(body)
        assert seen["user_tail"] != full
        assert len(seen["user_tail"]) <= 12


class TestAnAlexaTokenIsAcceptedAndYieldsAnEmail:
    """MEDIDO AO VIVO, 18/08. O fundador concluiu a vinculação, o turno chegou
    com `linked: true`, e a skill respondeu como se ninguém estivesse logado —
    mandando abrir o site pela segunda vez seguida.

    Duas coisas tornam o token da Alexa diferente do token do portal, e AS DUAS
    o rejeitavam:

    1. Vem de OUTRO app client. A Amazon troca o código nos servidores dela, o
       que exige um client com SECRET — separado do client do portal, que é
       deliberadamente sem secret. `validate_jwt` é travado na audiência do
       portal, então o token da Alexa falhava no teste de `client_id` e ficava
       indistinguível de "nenhum token".
    2. É um ACCESS token, então NÃO carrega `email`. E o email é o que define a
       sala de música — um `sub` sem email identifica a pessoa e não alcança
       aparelho nenhum.
    """

    def test_the_alexa_client_is_offered_as_an_extra_audience(
        self, monkeypatch
    ) -> None:
        seen: dict = {}

        def _validate(header, **kw):
            seen.update(kw)
            return type("C", (), {"sub": "u1", "email": "a@b.com"})()

        monkeypatch.setattr("hearqa_ai.shared.auth.validate_jwt", _validate)
        monkeypatch.setattr(
            mod.get_settings(), "cognito_alexa_client_id", "alexa-client", raising=False
        )
        import asyncio
        asyncio.get_event_loop().run_until_complete(mod._resolve_user("tok"))
        assert "alexa-client" in (seen.get("extra_audiences") or ()), (
            "sem isto o validador rejeita um vínculo perfeitamente válido"
        )

    @pytest.mark.asyncio
    async def test_a_token_without_email_asks_cognito_for_it(
        self, monkeypatch
    ) -> None:
        """O `sub` sozinho identifica a pessoa e não alcança aparelho nenhum:
        `music_room_id` é derivado do EMAIL."""
        def _validate(header, **kw):
            return type("C", (), {"sub": "u1", "email": None})()

        async def _userinfo(_token):
            return "achado@exemplo.com"

        monkeypatch.setattr("hearqa_ai.shared.auth.validate_jwt", _validate)
        monkeypatch.setattr(mod, "_email_from_userinfo", _userinfo)
        sub, email = await mod._resolve_user("tok")
        assert (sub, email) == ("u1", "achado@exemplo.com")

    @pytest.mark.asyncio
    async def test_the_email_reaches_the_validator_BEFORE_the_gate(
        self, monkeypatch
    ) -> None:
        """A ORDEM É O BUG, e é sutil. `validate_jwt` aplica a allowlist de
        pré-lançamento com o email DO TOKEN, e recusa um email ausente na hora.
        Um access token não tem email — então buscar depois, como esta função
        fazia antes, chega tarde por construção.

        Medido ao vivo: a conta do fundador está liberada
        (`AccessAllowed: true`), o turno chegou vinculado, e o portão recusou
        assim mesmo, com `user_email: <no-email>`."""
        seen: dict = {}

        def _validate(header, **kw):
            seen.update(kw)
            return type("C", (), {"sub": "u1", "email": None})()

        async def _userinfo(_token):
            return "liberado@exemplo.com"

        monkeypatch.setattr("hearqa_ai.shared.auth.validate_jwt", _validate)
        monkeypatch.setattr(mod, "_email_from_userinfo", _userinfo)
        await mod._resolve_user("tok")
        assert seen.get("known_email") == "liberado@exemplo.com", (
            "o validador precisa receber o email ANTES de aplicar a allowlist"
        )

    @pytest.mark.asyncio
    async def test_an_email_in_the_token_is_never_overridden(
        self, monkeypatch
    ) -> None:
        """`known_email` PREENCHE uma lacuna, nunca substitui. Se pudesse
        sobrescrever, um chamador passaria a escolher a identidade avaliada
        pela allowlist — que é exatamente o que ela existe para decidir."""
        def _validate(header, **kw):
            return type("C", (), {"sub": "u1", "email": "do@token.com"})()

        async def _userinfo(_token):
            return "outro@exemplo.com"

        monkeypatch.setattr("hearqa_ai.shared.auth.validate_jwt", _validate)
        monkeypatch.setattr(mod, "_email_from_userinfo", _userinfo)
        sub, email = await mod._resolve_user("tok")
        assert email == "do@token.com"

    @pytest.mark.asyncio
    async def test_a_failed_userinfo_still_identifies_the_user(
        self, monkeypatch
    ) -> None:
        """Perder o email custa a SALA, não o turno: uma pergunta geral continua
        sendo respondida normalmente."""
        def _validate(header, **kw):
            return type("C", (), {"sub": "u1", "email": None})()

        async def _userinfo(_token):
            return None

        monkeypatch.setattr("hearqa_ai.shared.auth.validate_jwt", _validate)
        monkeypatch.setattr(mod, "_email_from_userinfo", _userinfo)
        sub, email = await mod._resolve_user("tok")
        assert sub == "u1" and email is None

    @pytest.mark.asyncio
    async def test_a_rejected_token_records_WHY(self, monkeypatch) -> None:
        """Isto engolia a exceção inteira, então um token válido-mas-rejeitado
        era indistinguível de um expirado — e a causa real (um `client_id` que o
        validador nunca tinha ouvido falar) só aparecia lendo o fonte dele."""
        seen: dict = {}
        real = mod.log.info

        def _spy(event, **kw):
            if event == "alexa_token_unusable":
                seen.update(kw)
            return real(event, **kw)

        def _boom(header, **kw):
            raise RuntimeError("JWT client_id mismatch: expected portal, got alexa")

        monkeypatch.setattr("hearqa_ai.shared.auth.validate_jwt", _boom)
        monkeypatch.setattr(mod.log, "info", _spy)
        sub, email = await mod._resolve_user("tok")
        assert (sub, email) == (None, None)
        assert "client_id mismatch" in seen.get("error", "")


class TestKnownEmailCannotBeUsedToBypassTheGate:
    """`known_email` deixa o chamador informar um endereço, e a allowlist decide
    o acesso a partir dele — então precisa ser impossível usá-lo para escolher
    QUEM está sendo avaliado quando o token já diz."""

    def test_the_token_claim_always_wins(self, monkeypatch) -> None:
        """ASSERTA O COMPORTAMENTO, não a docstring. A primeira versão deste
        teste lia o texto do docstring — e passou verde com a precedência
        invertida, que é exatamente o furo que ele existe para impedir.
        Mutation testing pegou.

        Com a ordem trocada, um chamador escolheria QUAL endereço a allowlist
        julga, mesmo quando o token diz outro."""
        from hearqa_ai.shared import auth

        captured: dict = {}

        def _fake_gate(email):
            captured["judged"] = email
            return True

        monkeypatch.setattr(auth, "_maintenance_allowed", _fake_gate)
        monkeypatch.setattr(auth, "_jwks_cache", type("K", (), {"get_key": staticmethod(lambda _k: "key")})())
        monkeypatch.setattr(auth.jwt, "get_unverified_claims", lambda _t: {})
        monkeypatch.setattr(auth.jwt, "get_unverified_header", lambda _t: {"kid": "k"})
        monkeypatch.setattr(
            auth.jwt, "decode",
            lambda *a, **k: {
                "sub": "u1", "email": "do@token.com", "token_use": "id",
                "aud": auth.get_settings().cognito_portal_client_id or "portal",
            },
        )
        monkeypatch.setattr(
            auth, "_canonical_sub_for_email", lambda *_a, **_k: None, raising=False
        )
        claims = auth.validate_jwt(
            "Bearer t", known_email="intruso@exemplo.com",
        )
        assert claims.email == "do@token.com"
        assert captured["judged"] == "do@token.com", (
            "a allowlist julgou um endereço escolhido pelo chamador"
        )

    def test_only_the_alexa_endpoint_passes_it(self) -> None:
        """Se outro caminho começar a passar `known_email`, a allowlist passa a
        confiar num endereço que aquele caminho não provou."""
        import pathlib

        root = pathlib.Path(mod.__file__).resolve().parents[1]
        callers = [
            f for f in root.rglob("*.py")
            if "known_email=" in f.read_text(encoding="utf-8")
            and f.name != "auth.py"
        ]
        assert [f.name for f in callers] == ["router.py"], (
            f"known_email passou a ser usado fora do endpoint da Alexa: {callers}"
        )


class TestAPlayRequestNeverPassesThroughAModel:
    """A FALHA QUE ISTO ELIMINA, medida duas vezes no aparelho real.

    Primeiro o modelo respondeu a um pedido de música CONVERSANDO sobre o
    artista — `tools: 0`, nada tocou. Foi adicionada uma regra no prompt
    mandando chamar a ferramenta. No turno seguinte ele anunciou "Tocando Pink
    Floyd" e MESMO ASSIM não chamou ferramenta nenhuma — `tools: 0` de novo,
    silêncio no celular.

    Uma mentira confiante é pior que o silêncio original: o ouvinte acredita
    que funcionou e culpa a caixa de som. A Alexa JÁ classificou a fala como
    PlayAdi; pôr um segundo classificador mais fraco por cima de uma decisão já
    tomada é o erro estrutural.
    """

    def _post_play(self, monkeypatch, *, payload, sub="u1"):
        import json as _json

        async def _resolve(_tok):
            return sub, "a@b.com"

        async def _play(_sub, _email, _ri, _locale):
            return {"content": _json.dumps(payload), "is_error": False}

        async def _assistant(**_kw):
            raise AssertionError("um pedido de música chegou ao modelo")

        monkeypatch.setattr(mod, "_resolve_user", _resolve)
        monkeypatch.setattr(
            "hearqa_ai.alexa.assistant._play_on_music_app", _play
        )
        monkeypatch.setattr(mod, "answer_alexa_ask", _assistant)
        body = _envelope(query="pink floyd", intent="PlayAdi", token="t")
        return _post(body).json()["response"]["outputSpeech"]["text"]

    def test_a_DELIVERED_track_is_announced(self, monkeypatch) -> None:
        spoken = self._post_play(
            monkeypatch,
            payload={"found": True, "playing": True, "title": "Wish You Were Here"},
        )
        assert "Tocando" in spoken and "Wish You Were Here" in spoken

    def test_an_UNDELIVERED_track_is_NEVER_announced_as_playing(
        self, monkeypatch
    ) -> None:
        """O teste central deste arquivo. Se "tocando" puder ser dito sem
        entrega, todo o resto é irrelevante."""
        spoken = self._post_play(
            monkeypatch,
            payload={"found": True, "playing": False, "title": "Wish You Were Here"},
        )
        assert "tocando" not in spoken.lower(), (
            f"anunciou reprodução que não aconteceu: {spoken!r}"
        )
        assert "aberto" in spoken.lower(), "não disse o que fazer"

    def test_a_MISS_says_it_did_not_find(self, monkeypatch) -> None:
        """UM PAYLOAD SEM `playing` TAMBÉM NÃO PODE VIRAR "tocando".

        A primeira versão passava `{"found": False}` apenas, e a mutação que
        removia esse guard sobrevivia: sem `found` o código caía no ramo de
        sucesso, não achava título e dizia "Tocando." — sem nome, mas ainda
        afirmando reprodução que não houve. O teste precisa cobrir a busca
        vazia E o campo `playing` ausente."""
        for payload in ({"found": False}, {"found": False, "playing": False}):
            spoken = self._post_play(monkeypatch, payload=payload)
            assert "tocando" not in spoken.lower(), (
                f"afirmou reprodução com payload {payload}: {spoken!r}"
            )
            # DIZ O QUE NÃO ACHOU, e não culpa o aplicativo. Sem este guard a
            # resposta ainda é segura (o guard de `playing` pega), mas passa a
            # dizer "o app não está aberto" para uma busca que não achou nada —
            # um diagnóstico errado. Mutation testing mostrou que a suíte
            # aceitava essa troca em silêncio.
            assert "não achei" in spoken.lower(), (
                f"a resposta de busca vazia culpou outra coisa: {spoken!r}"
            )

    def test_the_foreground_warning_rides_along_when_playing(
        self, monkeypatch
    ) -> None:
        """O teto do YouTube, dito enquanto a música ainda está tocando — não
        depois que ela parou, quando já não adianta."""
        spoken = self._post_play(
            monkeypatch,
            payload={
                "found": True, "playing": True, "title": "X",
                "note": "this track plays only while the app is on screen",
            },
        )
        assert "aberto" in spoken.lower()

    def test_a_CRASH_in_delivery_never_becomes_a_500(self, monkeypatch) -> None:
        """Um 5xx faz a Alexa ler um erro genérico, que não diz nada ao
        ouvinte."""
        async def _resolve(_tok):
            return "u1", "a@b.com"

        async def _boom(*_a, **_k):
            raise RuntimeError("relay down")

        monkeypatch.setattr(mod, "_resolve_user", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.assistant._play_on_music_app", _boom)
        resp = _post(_envelope(query="pink floyd", intent="PlayAdi", token="t"))
        assert resp.status_code == 200
        assert resp.json()["response"]["outputSpeech"]["text"]

    def test_a_QUESTION_still_reaches_the_model(self, monkeypatch) -> None:
        """O caminho direto vale para playback E SÓ. Uma pergunta continua
        precisando do modelo — senão a skill perde tudo que não é música."""
        seen: list[str] = []

        async def _resolve(_tok):
            return "u1", "a@b.com"

        async def _assistant(**_kw):
            seen.append("model")
            return type("T", (), {"text": "resposta", "tool_names": []})()

        monkeypatch.setattr(mod, "_resolve_user", _resolve)
        monkeypatch.setattr(mod, "answer_alexa_ask", _assistant)
        _post(_envelope(query="quem foi pelé", intent="AskAdi", token="t"))
        assert seen == ["model"]


class TestTransportControlsPlaybackInsteadOfSearching:
    """O BUG QUE ISTO CONSERTA, rastreado ao vivo: dizer "pausa" respondia
    "Não achei pausa."

    `ControlAdi` estava no conjunto que o despachante lê, então um comando de
    transporte ia para `_play_directly` e virava BUSCA — a palavra "pausa"
    procurada como se fosse título de música. Um conjunto respondendo a duas
    perguntas diferentes ("isto faz som?" e "isto INICIA som?") só podia errar
    uma delas.
    """

    def _post_control(self, monkeypatch, *, intent, query=None, ok=True):
        seen: dict = {}

        async def _resolve(_tok):
            return "u1", "a@b.com"

        async def _control(_sub, _email, ri):
            seen.update(ri)
            return {"ok": ok, "action": ri.get("action")}

        async def _play(*_a, **_k):
            raise AssertionError("um comando de transporte foi para a busca")

        async def _assistant(**_kw):
            raise AssertionError("um comando de transporte chegou ao modelo")

        monkeypatch.setattr(mod, "_resolve_user", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.assistant._control_tv", _control)
        monkeypatch.setattr("hearqa_ai.alexa.assistant._play_on_music_app", _play)
        monkeypatch.setattr(mod, "answer_alexa_ask", _assistant)
        body = _envelope(query=query, intent=intent, token="t")
        spoken = _post(body).json()["response"]["outputSpeech"]["text"]
        return seen, spoken

    def test_PAUSA_pauses_and_does_not_search(self, monkeypatch) -> None:
        seen, spoken = self._post_control(monkeypatch, intent="ControlAdi", query="pausa")
        assert seen.get("action") == "pause"
        assert "achei" not in spoken.lower(), (
            f"ainda está buscando em vez de pausar: {spoken!r}"
        )

    def test_a_VERBLESS_ControlAdi_defaults_to_pause(self, monkeypatch) -> None:
        """As amostras põem o verbo FORA do slot, então "pausa" chega com o
        slot vazio. Pausa é o único verbo não-destrutivo e desfeito por uma
        palavra; adivinhar "next" pularia uma faixa que a pessoa escolheu."""
        seen, _ = self._post_control(monkeypatch, intent="ControlAdi", query=None)
        assert seen.get("action") == "pause"

    def test_the_NATIVE_intents_carry_the_verb(self, monkeypatch) -> None:
        """O motivo de eles serem o caminho primário: o verbo vem no NOME, onde
        não se perde. Hoje "Alexa, pausa" cai no fallback e ouve "Não peguei"."""
        for intent, expected in (
            ("AMAZON.PauseIntent", "pause"),
            ("AMAZON.ResumeIntent", "resume"),
            ("AMAZON.NextIntent", "next"),
            ("AMAZON.PreviousIntent", "previous"),
        ):
            seen, _ = self._post_control(monkeypatch, intent=intent)
            assert seen.get("action") == expected, f"{intent} virou {seen.get('action')}"

    def test_success_is_ONE_WORD(self, monkeypatch) -> None:
        """O ouvinte escuta o resultado no próprio alto-falante — a música
        parando É a confirmação. "Pausei a música" é uma frase dita por cima de
        um silêncio que já disse isso."""
        _, spoken = self._post_control(monkeypatch, intent="AMAZON.PauseIntent")
        assert len(spoken.split()) <= 2, f"verboso demais no sucesso: {spoken!r}"

    def test_a_FAILURE_says_what_to_do(self, monkeypatch) -> None:
        _, spoken = self._post_control(
            monkeypatch, intent="AMAZON.PauseIntent", ok=False
        )
        assert "aberto" in spoken.lower()

    def test_every_declared_transport_intent_is_handled(self) -> None:
        """Um intent declarado no modelo e não tratado no endpoint cai no
        fallback — "não entendi" para um pedido perfeitamente compreendido."""
        import json
        import pathlib

        model = json.loads(
            (
                pathlib.Path(__file__).resolve().parents[2]
                / "alexa-skill" / "interaction-model.pt-BR.json"
            ).read_text(encoding="utf-8")
        )
        declared = {
            i["name"] for i in model["interactionModel"]["languageModel"]["intents"]
            if i["name"].startswith("AMAZON.")
            and i["name"].split(".")[-1].replace("Intent", "").lower()
            in {"pause", "resume", "next", "previous"}
        }
        assert declared <= mod.TRANSPORT_INTENTS, (
            f"declarado no modelo mas não tratado: {declared - mod.TRANSPORT_INTENTS}"
        )

    def test_START_and_TRANSPORT_do_not_overlap(self) -> None:
        """Se um intent estivesse nos dois, a ordem do despachante decidiria em
        silêncio qual comportamento vale — que é a forma do bug original."""
        assert not (mod.START_INTENTS & mod.TRANSPORT_INTENTS)


class TestTheGreetingStopsTeachingSomebodyWhoAlreadyKnows:
    """MEDIDO: 19 palavras / 7,6s em TODA abertura, e 12 aberturas em 14 dias de
    uma conta só — 91 segundos de aula para quem aprendeu na segunda vez, numa
    sessão que vive ~40s (medido: 42s, 37s, 37s, 49s, todas expiradas por
    silêncio).

    "Be Brief" e "Be Contextual" são dois dos cinco princípios de design da
    própria Amazon, e este era o caso exato dos dois.
    """

    def _launch(self, monkeypatch, *, launches, token=None):
        counted: list[str] = []

        async def _launches_for(_uid):
            return launches

        monkeypatch.setattr(
            "hearqa_ai.alexa.memory.launches_for", _launches_for
        )
        monkeypatch.setattr(
            "hearqa_ai.alexa.memory.remember_launch", counted.append
        )
        body = _envelope("LaunchRequest", token=token)
        body["context"]["System"]["user"]["userId"] = "amzn1.ask.account.X"
        spoken = _post(body).json()["response"]["outputSpeech"]["text"]
        return spoken, counted

    def test_the_FIRST_launch_teaches(self, monkeypatch) -> None:
        spoken, _ = self._launch(monkeypatch, launches=0, token="t")
        assert "toca" in spoken.lower(), "a primeira vez precisa dar o exemplo"

    def test_a_FAMILIAR_listener_gets_one_word(self, monkeypatch) -> None:
        """O maior ganho medido do plano: 7,2 segundos devolvidos por sessão."""
        spoken, _ = self._launch(monkeypatch, launches=10, token="t")
        assert len(spoken.split()) <= 2, f"ainda verboso: {spoken!r}"

    def test_the_reprompt_survives_even_at_one_word(self, monkeypatch) -> None:
        """É o reprompt que torna "Oi!" seguro: quem congela ainda é instruído,
        e ele não custa nada a quem fala."""
        async def _launches_for(_uid):
            return 10

        monkeypatch.setattr("hearqa_ai.alexa.memory.launches_for", _launches_for)
        monkeypatch.setattr("hearqa_ai.alexa.memory.remember_launch", lambda _u: None)
        body = _envelope("LaunchRequest", token="t")
        resp = _post(body).json()["response"]
        assert resp["reprompt"]["outputSpeech"]["text"]

    def test_the_launch_is_counted(self, monkeypatch) -> None:
        _, counted = self._launch(monkeypatch, launches=0, token="t")
        assert counted == ["amzn1.ask.account.X"]

    def test_an_UNLINKED_listener_stops_being_nagged(self, monkeypatch) -> None:
        """Quem abriu seis vezes sem conectar já decidiu. O card continua
        levando o link — só a insistência falada some."""
        spoken, _ = self._launch(monkeypatch, launches=99, token=None)
        assert "conecte" not in spoken.lower()

    def test_an_unlinked_FIRST_timer_is_still_told_how(self, monkeypatch) -> None:
        spoken, _ = self._launch(monkeypatch, launches=0, token=None)
        assert "conecte" in spoken.lower()

    def test_the_card_still_offers_linking_after_the_nagging_stops(
        self, monkeypatch
    ) -> None:
        async def _launches_for(_uid):
            return 99

        monkeypatch.setattr("hearqa_ai.alexa.memory.launches_for", _launches_for)
        monkeypatch.setattr("hearqa_ai.alexa.memory.remember_launch", lambda _u: None)
        body = _envelope("LaunchRequest")
        card = _post(body).json()["response"].get("card")
        assert card and card.get("type") == "LinkAccount"

    def test_a_STORAGE_failure_does_not_re_teach_a_regular(self) -> None:
        """Falhar para o lado terso: quem já sabe e recebe a saudação curta não
        perde nada; quem é novo e a recebe ainda pode dizer "ajuda". O contrário
        devolveria os 7,6s a toda abertura durante qualquer soluço de storage."""
        import asyncio

        from hearqa_ai.alexa import memory

        async def _boom(*_a, **_k):
            raise RuntimeError("ddb down")

        real = memory.get_item
        memory.get_item = _boom
        try:
            got = asyncio.get_event_loop().run_until_complete(
                memory.launches_for("u")
            )
        finally:
            memory.get_item = real
        assert got > memory.FAMILIAR_AFTER


class TestTheOneShotPhraseIsTaughtWhereItIsFree:
    """`"Alexa, pergunta pra adi casa toca X"` JÁ FUNCIONA — as 38 amostras do
    PlayAdi cobrem — e pula a abertura inteira: os 7,6s de saudação mais uma
    ida e volta. Ninguém nunca foi avisado.

    NÃO na saudação: quem ouve a saudação já pagou o custo que a frase evita,
    então ensinar ali é verbosidade pura — a reclamação exata do fundador. O
    card custa ZERO segundos falados e até agora só era usado para falhas.
    """

    def _play(self, monkeypatch, *, playing=True, title="Wish You Were Here"):
        import json as _json

        async def _resolve(_tok):
            return "u1", "a@b.com"

        async def _play_fn(_sub, _email, _ri, _loc):
            return {
                "content": _json.dumps(
                    {"found": True, "playing": playing, "title": title}
                ),
                "is_error": False,
            }

        monkeypatch.setattr(mod, "_resolve_user", _resolve)
        monkeypatch.setattr(
            "hearqa_ai.alexa.assistant._play_on_music_app", _play_fn
        )
        body = _envelope(query="pink floyd", intent="PlayAdi", token="t")
        return _post(body).json()["response"]

    def test_a_successful_play_carries_the_tip(self, monkeypatch) -> None:
        card = self._play(monkeypatch).get("card")
        assert card, "o sucesso não leva card — o canal grátis está ocioso"
        assert "pergunta pra adi casa" in card["content"].lower()

    def test_the_tip_costs_no_spoken_seconds(self, monkeypatch) -> None:
        """O ponto todo: o card não é falado. Se a dica vazasse para a fala,
        cada play bem-sucedido ficaria ~5s mais longo."""
        resp = self._play(monkeypatch)
        spoken = resp["outputSpeech"]["text"].lower()
        assert "pergunta pra adi casa" not in spoken, (
            f"a dica vazou para a fala: {spoken!r}"
        )

    def test_the_card_names_what_is_playing(self, monkeypatch) -> None:
        card = self._play(monkeypatch, title="Comfortably Numb")["card"]
        assert "Comfortably Numb" in card["content"]

    def test_a_FAILED_play_does_not_teach(self, monkeypatch) -> None:
        """Quem acabou de falhar precisa saber como consertar ESTA tentativa,
        não uma dica para a próxima. Empilhar as duas é a definição de passo
        desnecessário no fluxo."""
        card = self._play(monkeypatch, playing=False).get("card")
        assert card
        assert "pergunta pra adi casa" not in card["content"].lower()


class TestSayingWhereToPlayDoesNotCorruptTheSearch:
    """MEDIDO EM PRODUÇÃO. `AMAZON.SearchQuery` é guloso, então "toca metallica
    na tv" chega como `query = "metallica na tv"` e a frase inteira vai para a
    busca:

        "metallica"        -> For Whom The Bell Tolls (Remastered)
        "metallica na tv"  -> METALLICA - TV APPEARANCES '96-97 (BOX SET DVD)

    E a segunda GASTOU UMA BUSCA DO YOUTUBE — uma de 100 por dia para o produto
    inteiro — para trazer um DVD que ninguém pediu.

    ISTO NÃO É UM RECURSO. Nada que Adi fala sugere dizer "na TV"; o fundador
    rejeitou isso como verbosidade que ninguém lembraria. Mas as pessoas às
    vezes dizem, e quando dizem não pode estragar a busca.
    """

    def test_the_device_suffix_is_stripped(self) -> None:
        for spoken in (
            "toca metallica na tv",
            "toca metallica no celular",
            "toca metallica na televisão",
            "toca metallica só na tv",
        ):
            assert mod._wanted_title(spoken) == "metallica", (
                f"sufixo sobreviveu em {spoken!r}: {mod._wanted_title(spoken)!r}"
            )

    def test_a_title_containing_tv_is_untouched(self) -> None:
        """SÓ NO FIM, e o caso do MEIO é o que importa aqui.

        A primeira versão deste teste usava só "tv on the radio", onde o "tv"
        está no INÍCIO — e a mutação que remove o sufixo em qualquer posição
        passava verde. Um título com o sufixo no meio é o que realmente prova
        a âncora.
        """
        assert mod._wanted_title("toca tv on the radio") == "tv on the radio"
        # No MEIO: só o fim pode ser removido.
        assert mod._wanted_title("toca uma noite na tv com você") == (
            "uma noite na tv com você"
        )

    def test_accents_do_not_decide_whether_the_search_is_corrupted(self) -> None:
        """A transcrição da Alexa não é estável em acentos, e um acento perdido
        não pode ser a diferença entre buscar a música e buscar um DVD."""
        assert mod._wanted_title("toca metallica na televisao") == "metallica"
        assert mod._wanted_title("toca metallica na televisão") == "metallica"

    def test_the_measured_false_positive_is_documented(self) -> None:
        """Rita Lee tem "Uma Noite na TV", e este strip a reduz a "uma noite".

        O caso é REAL e foi medido, não argumentado: contei no índice ao vivo
        quantos títulos terminam num desses sufixos — ZERO de 5.263 — contra
        uma corrupção que é certa toda vez que alguém diz onde quer ouvir, e
        que queima quota. Este teste existe para que quem mudar isso saiba que
        a troca foi medida, e para falhar se alguém "consertar" o strip sem
        rever a medição.
        """
        assert mod._wanted_title("toca uma noite na tv") == "uma noite"

    def test_nothing_spoken_ever_TEACHES_the_suffix(self) -> None:
        """A limpeza fica; a SUGESTÃO não.

        O primeiro rascunho deste teste procurava as palavras "na tv" em
        qualquer fala e falhava em duas frases legítimas — `_HELP` diz "pedir
        para ver algo na TV" (a TV como assunto) e `_PLAY_NOT_OPEN` diz "abre o
        adi casa no celular" (onde abrir o app). Nenhuma das duas ensina a
        dizer o sufixo.

        O que não pode aparecer é o PADRÃO de ensino: um exemplo de comando
        terminando no sufixo, que é o que faria alguém adotá-lo.
        """
        import re

        falas = [
            v for n, v in vars(mod).items()
            if n.startswith("_") and isinstance(v, str) and len(v) > 15
        ]
        # "toca <algo> na tv" — um comando de exemplo, não a TV como assunto.
        ensina = re.compile(r"\b(toca|põe|coloca)\b[^.]*\b(na tv|no celular)\b", re.I)
        for fala in falas:
            assert not ensina.search(fala), (
                f"uma fala passou a ENSINAR o sufixo: {fala!r}"
            )


class TestTwoDevicesIsStatedOnceNeverAsked:
    """O fundador perguntou se o certo é perguntar quando há dois aparelhos.
    Investigando, a resposta é NÃO — e não por gosto:

    **A skill não consegue honrar a resposta.** `send_to_tv` não aceita
    destinatário e `MusicControlMsg` não tem campo de destino. Se ela perguntar
    "TV ou celular?" e o usuário responder, ela manda para os dois de novo.
    Perguntar sem poder agir gasta um turno e não resolve nada — e o próprio
    código já escreveu a regra para televisões: *"uma pergunta desnecessária é
    pior que um bom palpite"*.

    Então isto é DITO, uma vez por ouvinte, porque é propriedade do arranjo da
    casa e não deste pedido.
    """

    def _play(self, monkeypatch, *, devices=None, taught=False):
        import json as _json

        marked: list[tuple] = []

        async def _resolve(_tok):
            return "u1", "a@b.com"

        async def _play_fn(_sub, _email, _ri, _loc):
            payload = {"found": True, "playing": True, "title": "X"}
            if devices:
                payload["devices"] = devices
            return {"content": _json.dumps(payload), "is_error": False}

        async def _taught(_uid, _lesson="oneShot"):
            return taught

        monkeypatch.setattr(mod, "_resolve_user", _resolve)
        monkeypatch.setattr(
            "hearqa_ai.alexa.assistant._play_on_music_app", _play_fn
        )
        monkeypatch.setattr("hearqa_ai.alexa.memory.has_been_taught", _taught)
        monkeypatch.setattr(
            "hearqa_ai.alexa.memory.mark_taught",
            lambda uid, lesson="oneShot": marked.append((uid, lesson)),
        )
        body = _envelope(query="pink floyd", intent="PlayAdi", token="t")
        body["context"]["System"]["user"]["userId"] = "amzn1.ask.account.X"
        spoken = _post(body).json()["response"]["outputSpeech"]["text"]
        return spoken, marked

    def test_ONE_device_says_nothing_extra(self, monkeypatch) -> None:
        """O caso comum, e o que o fundador testou. Uma palavra a mais aqui
        seria a verbosidade que este trabalho existe para remover."""
        spoken, _ = self._play(monkeypatch, devices=None)
        assert "aparelho" not in spoken.lower()

    def test_TWO_devices_is_mentioned_once(self, monkeypatch) -> None:
        spoken, marked = self._play(monkeypatch, devices="multiple")
        assert "dois aparelhos" in spoken.lower()
        assert marked == [("amzn1.ask.account.X", "twoDevices")]

    def test_it_is_NEVER_repeated(self, monkeypatch) -> None:
        """Propriedade do arranjo, não do pedido. Repetir a cada música é
        exatamente a reclamação original."""
        spoken, marked = self._play(monkeypatch, devices="multiple", taught=True)
        assert "aparelho" not in spoken.lower()
        assert marked == []

    def test_it_never_ASKS(self, monkeypatch) -> None:
        """Nada de "TV ou celular?" — a skill não conseguiria honrar a
        resposta, então a pergunta custaria um turno e faria broadcast igual."""
        spoken, _ = self._play(monkeypatch, devices="multiple")
        assert "?" not in spoken, f"virou pergunta: {spoken!r}"
        assert "qual" not in spoken.lower()
