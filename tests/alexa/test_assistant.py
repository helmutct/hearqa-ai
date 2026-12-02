"""What Adi is allowed to do when the surface is an Echo.

The registry differs from every other surface for reasons that are easy to
undo by accident, so each rule is pinned to the reason it exists.
"""

from __future__ import annotations

import pytest

from hearqa_ai.alexa import assistant as mod
from hearqa_ai.alexa.assistant import CONTROL_TV_TOOL, _TOOL_SCHEMAS, answer_alexa_ask


def _names(schemas) -> set[str]:
    return {s["name"] for s in schemas}


@pytest.fixture(autouse=True)
def _tv_present_by_default(monkeypatch):
    """Assume a reachable television unless a test says otherwise.

    WITHOUT THIS, `_has_paired_tv` makes a REAL DynamoDB call: every test that
    does not stub it spends ~0.4s reaching AWS and, on a machine with no
    credentials, silently takes the "no TV" branch — so a test about the tool
    registry would pass for a reason it never intended to assert. Tests that
    care about the withdrawal override this explicitly.
    """
    async def _yes(_sub):
        return True

    monkeypatch.setattr(mod, "_has_paired_tv", _yes)


class TestTheRegistryFitsASurfaceWithNoScreen:
    def test_the_VIDEO_tools_the_music_app_withholds_ARE_offered_here(self) -> None:
        """`voice/ask.py` withholds these because they turned the music player
        into a video player. That rule is about WHERE PLAYBACK LANDS — an Echo
        lands nothing, it commands a television — so the reason does not apply.
        """
        assert {"find_vod", "whats_on_now", "watch_game"} <= _names(_TOOL_SCHEMAS)

    def test_LOCAL_transport_is_NOT_offered(self) -> None:
        """`skip_track` / `pause_resume` act on a player in the caller's own
        process. An Echo has none — the audio is on the TV — so they would fail
        silently. `control_tv` reaches the television instead."""
        assert not ({"skip_track", "pause_resume", "enqueue_media"} & _names(_TOOL_SCHEMAS))
        assert "control_tv" in _names(_TOOL_SCHEMAS)


class TestNothingIsOfferedThatCannotBeDone:
    """The model must never be given a tool whose executor is missing: it would
    call it, be told 'unknown tool', and apologise for a failure that is really
    a missing account link — which tells the user nothing useful."""

    @pytest.mark.asyncio
    async def test_every_offered_tool_has_an_executor_when_LINKED(
        self, monkeypatch
    ) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return type("T", (), {"text": "", "tool_names": []})()

        monkeypatch.setattr(mod, "run_tool_turn", _capture)
        await answer_alexa_ask(user_sub="u1", user_email="a@b.com", query="oi")
        offered = _names(seen["tool_schemas"])
        assert offered <= set(seen["executors"]), (
            f"offered with no executor: {offered - set(seen['executors'])}"
        )

    @pytest.mark.asyncio
    async def test_an_UNLINKED_user_is_offered_only_what_needs_no_account(
        self, monkeypatch
    ) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return type("T", (), {"text": "", "tool_names": []})()

        monkeypatch.setattr(mod, "run_tool_turn", _capture)
        await answer_alexa_ask(user_sub=None, query="oi")
        assert _names(seen["tool_schemas"]) <= set(seen["executors"])
        assert "play_media" not in _names(seen["tool_schemas"])

    @pytest.mark.asyncio
    async def test_WITHOUT_AN_EMAIL_the_tv_tool_is_withdrawn(self, monkeypatch) -> None:
        """`tvRoom.ts` keys the room on the address. With no email the command
        could never be routed anywhere, so promising it is worse than silence.
        """
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return type("T", (), {"text": "", "tool_names": []})()

        monkeypatch.setattr(mod, "run_tool_turn", _capture)
        await answer_alexa_ask(user_sub="u1", user_email=None, query="pausa")
        assert "control_tv" not in _names(seen["tool_schemas"])
        assert "control_tv" not in seen["executors"]

    @pytest.mark.asyncio
    async def test_no_request_can_mutate_the_SHARED_schema_list(
        self, monkeypatch
    ) -> None:
        """Withdrawing a tool for ONE caller must not remove it for the next —
        the module-level list outlives every request in a warm Lambda.

        ASSERTS THE OBJECT IS NEVER HANDED OUT, not merely that it still looks
        right afterwards. Today both withdrawal paths rebind (`schemas = [...]`
        and a comprehension), so a leak is impossible and a content check
        passes even with the defensive copy removed — mutation testing showed
        exactly that. The hazard is a FUTURE `schemas.remove(...)`, and the way
        to pin it is to require that what reaches `run_tool_turn` is never the
        shared list itself.
        """
        before = _names(_TOOL_SCHEMAS)
        handed_out: list = []

        async def _capture(**kw):
            handed_out.append(kw["tool_schemas"])
            return type("T", (), {"text": "", "tool_names": []})()

        monkeypatch.setattr(mod, "run_tool_turn", _capture)
        await answer_alexa_ask(user_sub="u1", user_email="a@b.com", query="x")
        await answer_alexa_ask(user_sub="u1", user_email=None, query="x")
        await answer_alexa_ask(user_sub=None, query="x")

        for schemas in handed_out:
            assert schemas is not _TOOL_SCHEMAS, (
                "the shared list itself was passed to the model; an in-place "
                "edit downstream would change every later request"
            )
        assert _names(_TOOL_SCHEMAS) == before


class TestTheWebIsReachable:
    @pytest.mark.asyncio
    async def test_web_search_is_ENABLED(self, monkeypatch) -> None:
        """An Echo has no browser, so the web is the only route to anything
        current — scores, news, what is on at the cinema."""
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return type("T", (), {"text": "", "tool_names": []})()

        monkeypatch.setattr(mod, "run_tool_turn", _capture)
        await answer_alexa_ask(user_sub="u1", query="quem ganhou o jogo")
        assert seen["allow_web_search"] is True


class TestTheSpokenContract:
    def test_the_prompt_forbids_reading_lists_aloud(self) -> None:
        """Past two items a spoken list is impossible to hold in your head."""
        body = mod.SYSTEM_PROMPT.lower()
        assert "never read a list" in body
        assert "markdown" in body


class TestAnUnreachableTelevisionIsReportedHonestly:
    @pytest.mark.asyncio
    async def test_a_DARK_tv_returns_not_ok_rather_than_a_bland_success(
        self, monkeypatch
    ) -> None:
        """Returning success for a TV that is off produces a confident 'pausei'
        while the music keeps playing — the worst outcome available."""
        async def _fail(**_kw):
            return False

        # BOTH legs: `_control_tv` falls through to the TV when music does not
        # answer, and an unstubbed fallback reaches DynamoDB for real.
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _fail)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _fail)
        out = await mod._control_tv("u1", "a@b.com", {"action": "pause"})
        assert out["ok"] is False
        assert out.get("reason")

    @pytest.mark.asyncio
    async def test_the_result_is_an_OBSERVATION_not_an_instruction(
        self, monkeypatch
    ) -> None:
        """A result phrased as 'tell the user X' gets read back verbatim. That
        happened before — in English, inside a Portuguese reply."""
        async def _fail(**_kw):
            return False

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _fail)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _fail)
        out = await mod._control_tv("u1", "a@b.com", {"action": "pause"})
        text = " ".join(str(v) for v in out.values()).lower()
        for imperative in ("tell the user", "say ", "offer to", "inform the"):
            assert imperative not in text, f"result reads as an instruction: {out}"

    @pytest.mark.asyncio
    async def test_the_identity_reaches_the_control_room(self, monkeypatch) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return True

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _capture)
        out = await mod._control_tv("u1", "a@b.com", {"action": "seek", "position_ms": 5000})
        assert out["ok"] is True
        assert seen["sub"] == "u1" and seen["email"] == "a@b.com"
        assert seen["position_ms"] == 5000


class TestPhoneticRepairReachesTheSearch:
    """A skill never receives audio — Amazon hands us text — so a name heard in
    the wrong language cannot be recovered by re-listening. `repair.py` was
    written for this surface and had no caller until now.

    THE LINK THAT WAS BROKEN: `execute_play_media` did not forward
    `alternatives` to `find_all`, so a repair was computed and silently
    discarded. These tests follow it all the way to the search call.
    """

    @pytest.mark.asyncio
    async def test_a_repair_is_OFFERED_alongside_the_users_own_words(
        self, monkeypatch
    ) -> None:
        seen: dict = {}

        async def _repair(text, *, locale=""):
            return ["Chitãozinho"]

        async def _play(sub, ri, **_kw):
            seen.update(ri)
            return {}

        monkeypatch.setattr("hearqa_ai.intent.repair.repair_readings", _repair)
        monkeypatch.setattr(mod, "execute_play_media", _play)
        await mod._resolve_track("u1", {"query": "toca shitao zinho"}, "pt-BR")

        assert seen["query"] == "toca shitao zinho", "the user's words must survive"
        assert "Chitãozinho" in seen["alternatives"]

    @pytest.mark.asyncio
    async def test_the_repair_actually_REACHES_find_all(self, monkeypatch) -> None:
        """The regression this file exists for. Everything upstream can be
        correct while `execute_play_media` drops `alternatives` on the floor —
        which is exactly what it did."""
        from hearqa_ai.home import chat_tools

        seen: dict = {}

        async def _find_all(query, **kw):
            seen["query"] = query
            seen["alternatives"] = kw.get("alternatives")
            return (None, [])

        async def _no_vod(*_a, **_k):
            return None

        monkeypatch.setattr(chat_tools, "find_all", _find_all)
        monkeypatch.setattr(chat_tools, "_best_vod_movie", _no_vod)
        await chat_tools.execute_play_media(
            "u1", {"query": "shitao zinho", "alternatives": ["Chitãozinho"]}
        )
        assert seen["alternatives"] == ["Chitãozinho"], (
            "the repair was computed and then discarded before the search"
        )
        assert seen["query"] == "shitao zinho", "the PAID query stays the user's words"

    @pytest.mark.asyncio
    async def test_junk_alternatives_are_dropped_not_forwarded(
        self, monkeypatch
    ) -> None:
        from hearqa_ai.home import chat_tools

        seen: dict = {}

        async def _find_all(query, **kw):
            seen["alternatives"] = kw.get("alternatives")
            return (None, [])

        async def _no_vod(*_a, **_k):
            return None

        monkeypatch.setattr(chat_tools, "find_all", _find_all)
        monkeypatch.setattr(chat_tools, "_best_vod_movie", _no_vod)
        await chat_tools.execute_play_media(
            "u1", {"query": "x", "alternatives": ["  ", "", 42, None, " ok "]}
        )
        assert seen["alternatives"] == ["ok"]

    @pytest.mark.asyncio
    async def test_a_FAILING_repair_never_breaks_the_search(self, monkeypatch) -> None:
        """A repair is an optional extra reading; failing to produce one must
        cost the caller nothing."""
        called: list = []

        async def _boom(text, *, locale=""):
            raise RuntimeError("vertex is down")

        async def _play(sub, ri, **_kw):
            called.append(ri)
            return {}

        monkeypatch.setattr("hearqa_ai.intent.repair.repair_readings", _boom)
        monkeypatch.setattr(mod, "execute_play_media", _play)
        await mod._resolve_track("u1", {"query": "toca algo"}, "pt-BR")
        assert called and called[0]["query"] == "toca algo"

    @pytest.mark.asyncio
    async def test_a_CALLER_SUPPLIED_alternative_is_not_crowded_out(
        self, monkeypatch
    ) -> None:
        """A recogniser's own hypothesis is better evidence than a model's
        guess, so repairs are merged rather than overwriting."""
        seen: dict = {}

        async def _repair(text, *, locale=""):
            return ["guess"]

        async def _play(sub, ri, **_kw):
            seen.update(ri)
            return {}

        monkeypatch.setattr("hearqa_ai.intent.repair.repair_readings", _repair)
        monkeypatch.setattr(mod, "execute_play_media", _play)
        await mod._resolve_track(
            "u1", {"query": "q", "alternatives": ["from_recogniser"]}, "pt-BR"
        )
        assert seen["alternatives"] == ["from_recogniser", "guess"]


class TestNoTelevisionMeansNoVideoTools:
    """THE GAP THIS CLOSES. find_vod / whats_on_now / watch_game were offered on
    a surface that could not play their results: they land in `hearqa-tv`, which
    uses a different room and a different vocabulary. The model would announce a
    film confidently while nothing appeared on any screen."""

    @staticmethod
    def _capture(seen):
        async def _run(**kw):
            seen.update(kw)
            return type("T", (), {"text": "", "tool_names": []})()

        return _run

    @pytest.mark.asyncio
    async def test_WITHOUT_a_paired_tv_the_video_tools_are_withdrawn(
        self, monkeypatch
    ) -> None:
        seen: dict = {}
        monkeypatch.setattr(mod, "run_tool_turn", self._capture(seen))

        async def _none(_sub):
            return False

        monkeypatch.setattr(mod, "_has_paired_tv", _none)
        await answer_alexa_ask(user_sub="u1", user_email="a@b.com", query="põe um filme")

        offered = _names(seen["tool_schemas"])
        assert not (offered & {"find_vod", "whats_on_now", "watch_game", "play_on_tv"})
        assert offered <= set(seen["executors"]), "no tool without an executor"
        # THE EXECUTORS MUST GO TOO. `run_tool_turn` dispatches on the executor
        # map, so one left behind is still callable if the model names it from
        # conversation history — reaching a television that is not there. The
        # subset check above cannot see this, because a leftover executor makes
        # the map LARGER, not smaller.
        assert not (set(seen["executors"]) & mod._NEEDS_A_TELEVISION), (
            "a withdrawn tool is still executable"
        )
        # open_app survives, so "put on the news" still gets a useful answer.
        assert "open_app" in offered

    @pytest.mark.asyncio
    async def test_WITH_a_paired_tv_they_are_offered_again(self, monkeypatch) -> None:
        seen: dict = {}
        monkeypatch.setattr(mod, "run_tool_turn", self._capture(seen))

        async def _yes(_sub):
            return True

        monkeypatch.setattr(mod, "_has_paired_tv", _yes)
        await answer_alexa_ask(user_sub="u1", user_email="a@b.com", query="põe um filme")

        offered = _names(seen["tool_schemas"])
        assert {"find_vod", "whats_on_now", "watch_game", "play_on_tv"} <= offered
        assert offered <= set(seen["executors"])

    @pytest.mark.asyncio
    async def test_MUSIC_still_works_with_no_television(self, monkeypatch) -> None:
        """Withdrawing video must not cost the surface its music, which reaches
        a different app in a different room and needs no paired TV."""
        seen: dict = {}
        monkeypatch.setattr(mod, "run_tool_turn", self._capture(seen))

        async def _none(_sub):
            return False

        monkeypatch.setattr(mod, "_has_paired_tv", _none)
        await answer_alexa_ask(user_sub="u1", user_email="a@b.com", query="toca Raul")
        assert {"play_media", "play_genre_station", "control_tv"} <= _names(
            seen["tool_schemas"]
        )


class TestPuttingSomethingOnTheTelevision:
    @pytest.mark.asyncio
    async def test_a_live_channel_uses_play_channel(self, monkeypatch) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return True

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _capture)
        out = await mod._play_on_tv("u1", "a@b.com", {"channel_id": "globo-hd"})
        assert out["ok"] is True
        assert seen["action"] == "play_channel" and seen["channelId"] == "globo-hd"

    @pytest.mark.asyncio
    async def test_a_film_uses_play_envelope(self, monkeypatch) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return True

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _capture)
        await mod._play_on_tv(
            "u1", "a@b.com", {"stream_url": "https://x/f.m3u8", "title": "Tropa"}
        )
        assert seen["action"] == "play_envelope" and seen["src"] == "https://x/f.m3u8"

    @pytest.mark.asyncio
    async def test_calling_it_with_NOTHING_FOUND_is_reported_not_sent(
        self, monkeypatch
    ) -> None:
        """The model must find something before it can play it. Sending an
        empty envelope would black the screen."""
        sent: list = []

        async def _capture(**kw):
            sent.append(kw)
            return True

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _capture)
        out = await mod._play_on_tv("u1", "a@b.com", {})
        assert out["ok"] is False and sent == []

    @pytest.mark.asyncio
    async def test_a_DARK_tv_is_reported_honestly(self, monkeypatch) -> None:
        async def _fail(**_kw):
            return False

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _fail)
        out = await mod._play_on_tv("u1", "a@b.com", {"channel_id": "c1"})
        assert out["ok"] is False and out.get("reason")


class TestPauseReachesWhicheverIsPlaying:
    """'Pausa' does not say which screen, and the user does not think in apps —
    they think 'stop the thing making noise'."""

    @pytest.mark.asyncio
    async def test_it_falls_through_to_the_TV_when_music_does_not_answer(
        self, monkeypatch
    ) -> None:
        tried: list = []

        async def _music(**kw):
            tried.append("music")
            return False

        async def _tv(**kw):
            tried.append("tv")
            return True

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _music)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _tv)
        out = await mod._control_tv("u1", "a@b.com", {"action": "pause"})
        assert out["ok"] is True
        assert tried == ["music", "tv"]

    @pytest.mark.asyncio
    async def test_it_does_NOT_disturb_the_TV_when_music_answered(
        self, monkeypatch
    ) -> None:
        tried: list = []

        async def _music(**kw):
            tried.append("music")
            return True

        async def _tv(**kw):
            tried.append("tv")
            return True

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _music)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _tv)
        await mod._control_tv("u1", "a@b.com", {"action": "pause"})
        assert tried == ["music"], "a second send would pause a film nobody asked about"

    @pytest.mark.asyncio
    async def test_NEITHER_answering_is_reported_honestly(self, monkeypatch) -> None:
        async def _no(**_kw):
            return False

        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _no)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _no)
        out = await mod._control_tv("u1", "a@b.com", {"action": "pause"})
        assert out["ok"] is False and out.get("reason")


class TestPlayActuallyPlays:
    """THE BUG: on this surface `play_media` resolved a track and stopped.
    `execute_play_media` returns a real playable envelope in `action`, and the
    router discards `turn.actions` because an Echo has no client to run them.
    So Adi said "Tocando Raul Seixas" and nothing played, anywhere."""

    @staticmethod
    def _found(title="Raul Seixas"):
        import json
        return {
            "content": json.dumps({"found": True, "title": title, "kind": "music"}),
            "is_error": False,
            "action": {"type": "play", "envelope": {"title": title, "src": "abc"}},
        }

    @pytest.mark.asyncio
    async def test_a_resolved_track_is_SENT_to_the_music_room(
        self, monkeypatch
    ) -> None:
        seen: dict = {}

        async def _resolve(*_a, **_k):
            return self._found()

        async def _send(**kw):
            seen.update(kw)
            return True

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        await mod._play_on_music_app("u1", "a@b.com", {"query": "toca raul"}, "pt-BR")

        assert seen["action"] == "play_media", "the track was never sent anywhere"
        assert seen["email"] == "a@b.com"

    @pytest.mark.asyncio
    async def test_it_sends_the_RESOLVED_TITLE_not_the_spoken_words(
        self, monkeypatch
    ) -> None:
        """The receiver re-searches client-side. Passing the raw utterance
        re-runs phonetic ambiguity on the device and can land on a different
        song than the one Alexa just announced."""
        seen: dict = {}

        async def _resolve(*_a, **_k):
            return self._found("Raul Seixas")

        async def _send(**kw):
            seen.update(kw)
            return True

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        await mod._play_on_music_app("u1", "a@b.com", {"query": "toca hau seixa"}, "pt")
        assert seen["query"] == "Raul Seixas"

    @pytest.mark.asyncio
    async def test_a_FAILED_delivery_is_stated_in_the_content(
        self, monkeypatch
    ) -> None:
        """The model narrates from `content`. If delivery failed but content
        still said found:true, it would keep announcing an inaudible song."""
        import json

        async def _resolve(*_a, **_k):
            return self._found()

        async def _send(**_kw):
            return False

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        out = await mod._play_on_music_app("u1", "a@b.com", {"query": "x"}, "pt")

        payload = json.loads(out["content"])
        assert payload["playing"] is False
        assert payload.get("reason")
        assert out["action"]["type"] == "needs_app", "no card would be offered"

    @pytest.mark.asyncio
    async def test_a_SUCCESSFUL_delivery_says_playing(self, monkeypatch) -> None:
        import json

        async def _resolve(*_a, **_k):
            return self._found()

        async def _send(**_kw):
            return True

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        out = await mod._play_on_music_app("u1", "a@b.com", {"query": "x"}, "pt")
        assert json.loads(out["content"])["playing"] is True
        assert out["action"]["type"] == "play", "a working play must not card"

    @pytest.mark.asyncio
    async def test_NOTHING_FOUND_opens_no_socket(self, monkeypatch) -> None:
        import json
        opened: list = []

        async def _resolve(*_a, **_k):
            return {"content": json.dumps({"found": False}), "is_error": False,
                    "action": None}

        async def _send(**kw):
            opened.append(kw)
            return True

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        await mod._play_on_music_app("u1", "a@b.com", {"query": "zzz"}, "pt")
        assert opened == [], "a miss must not dial the relay"

    @pytest.mark.asyncio
    async def test_NO_EMAIL_still_answers_honestly(self, monkeypatch) -> None:
        """No email means no room. "Found it, but nothing is open" is still a
        useful answer — better than withdrawing the tool entirely."""
        import json

        async def _resolve(*_a, **_k):
            return self._found()

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        out = await mod._play_on_music_app("u1", None, {"query": "x"}, "pt")
        assert json.loads(out["content"])["playing"] is False

    @pytest.mark.asyncio
    async def test_the_failure_reason_is_an_OBSERVATION_not_an_instruction(
        self, monkeypatch
    ) -> None:
        """An instruction-shaped result gets spoken verbatim — that happened
        before, in English, inside a Portuguese reply."""
        import json

        async def _resolve(*_a, **_k):
            return self._found()

        async def _send(**_kw):
            return False

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        out = await mod._play_on_music_app("u1", "a@b.com", {"query": "x"}, "pt")
        reason = json.loads(out["content"])["reason"].lower()
        for imperative in ("tell the user", "say ", "ask them", "inform the"):
            assert imperative not in reason, f"reads as an instruction: {reason}"


class TestAskingWhichTelevision:
    @staticmethod
    def _two_live():
        now = 2_000_000_000
        return [
            {"device_id": "living", "label": "Sala",
             "online_until": now + 60, "last_seen_at": now},
            {"device_id": "bed", "label": "Quarto",
             "online_until": now + 60, "last_seen_at": now - 5},
        ]

    @pytest.mark.asyncio
    async def test_two_live_TVs_ASK_instead_of_guessing(self, monkeypatch) -> None:
        sent: list = []

        async def _list(_sub):
            return self._two_live()

        async def _send(**kw):
            sent.append(kw)
            return True

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _list)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _send)
        out = await mod._play_on_tv("u1", "a@b.com", {"channel_id": "c1"})

        assert out.get("needs_choice") is True
        assert sent == [], "it guessed instead of asking"
        assert "Sala" in out["devices"] and "Quarto" in out["devices"]

    @pytest.mark.asyncio
    async def test_a_REMEMBERED_TV_skips_the_question(self, monkeypatch) -> None:
        sent: list = []

        async def _list(_sub):
            return self._two_live()

        async def _send(**kw):
            sent.append(kw)
            return True

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _list)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _send)
        out = await mod._play_on_tv("u1", "a@b.com", {"channel_id": "c1"}, "bed")

        assert out.get("ok") is True, "asked again despite being told already"
        assert sent and sent[0]["preferred_device_id"] == "bed"

    @pytest.mark.asyncio
    async def test_ONE_television_is_never_questioned(self, monkeypatch) -> None:
        async def _list(_sub):
            return self._two_live()[:1]

        async def _send(**_kw):
            return True

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _list)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_paired_tv", _send)
        out = await mod._play_on_tv("u1", "a@b.com", {"channel_id": "c1"})
        assert out.get("ok") is True

    @pytest.mark.asyncio
    async def test_the_session_preference_reaches_the_executor(
        self, monkeypatch
    ) -> None:
        """`attributes` come off the Alexa envelope; if they are not threaded,
        the user is asked the same question every single turn."""
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return type("T", (), {"text": "", "tool_names": [], "actions": []})()

        monkeypatch.setattr(mod, "run_tool_turn", _capture)
        await answer_alexa_ask(
            user_sub="u1", user_email="a@b.com", query="põe o jogo",
            attributes={"tv_device_id": "bed"},
        )
        assert "play_on_tv" in seen["executors"]


class TestAFailureSaysWHICHFailure:
    """"Se a Alexa não souber o que está acontecendo pra ajudar o usuário, vai
    ser impossível usar essa skill" — the founder, after two days in which
    "não consegui tocar" was the answer to four different problems.

    `_played` used to hardcode "the app is not open" for EVERY failed
    delivery, directly under a comment warning against exactly that. A phone
    with no network and a phone with the app closed both come back `False`,
    and they need opposite advice: one says "open the app", the other says
    "the app may already be open, check the connection".
    """

    @staticmethod
    def _found(title="Raul Seixas", adapter="youtube"):
        import json
        return {
            "content": json.dumps({"found": True, "title": title, "kind": "music"}),
            "is_error": False,
            "action": {
                "type": "play",
                "envelope": {"title": title, "src": "abc", "adapter": adapter},
            },
        }

    async def _run(self, monkeypatch, *, delivered, presence):
        import json

        async def _resolve(*_a, **_k):
            return self._found()

        async def _send(**_kw):
            return delivered

        async def _presence(**_kw):
            if isinstance(presence, Exception):
                raise presence
            return presence

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _presence)
        out = await mod._play_on_music_app("u1", "a@b.com", {"query": "x"}, "pt")
        return json.loads(out["content"])

    @pytest.mark.asyncio
    async def test_an_empty_room_is_told_to_open_the_app(self, monkeypatch):
        payload = await self._run(monkeypatch, delivered=False, presence="empty_room")
        assert "open it" in payload["reason"]

    @pytest.mark.asyncio
    async def test_an_unreachable_relay_is_NOT_told_to_open_the_app(self, monkeypatch):
        """The measured distinction. `unknown` means the relay never answered,
        so the app may well be open already — telling this listener to open it
        sends them to fix something that is not broken."""
        payload = await self._run(monkeypatch, delivered=False, presence="unknown")
        reason = payload["reason"]
        assert "connection" in reason
        assert "not a closed app" in reason

    @pytest.mark.asyncio
    async def test_the_two_failures_do_not_share_one_answer(self, monkeypatch):
        """The whole point. If these ever collapse back to one string, the
        skill is back to explaining four problems with one wrong sentence."""
        closed = await self._run(monkeypatch, delivered=False, presence="empty_room")
        offline = await self._run(monkeypatch, delivered=False, presence="unknown")
        assert closed["reason"] != offline["reason"]

    @pytest.mark.asyncio
    async def test_a_diagnosis_that_crashes_never_breaks_the_turn(self, monkeypatch):
        """A failed diagnosis must degrade to an honest "could not determine",
        never to a confident wrong cause and never to an exception."""
        payload = await self._run(
            monkeypatch, delivered=False, presence=RuntimeError("relay down")
        )
        assert payload["playing"] is False
        assert "could not be determined" in payload["reason"]

    @pytest.mark.asyncio
    async def test_a_SUCCESSFUL_play_never_pays_for_a_diagnosis(self, monkeypatch):
        """The extra round trip belongs on the failure path only. Charging it
        to every successful play would slow the common case to explain a
        problem that did not happen."""
        called = []

        async def _resolve(*_a, **_k):
            return self._found()

        async def _send(**_kw):
            return True

        async def _presence(**_kw):
            called.append(1)
            return "delivered"

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _presence)
        await mod._play_on_music_app("u1", "a@b.com", {"query": "x"}, "pt")
        assert called == [], "diagnosticou sem necessidade num play bem-sucedido"


class TestTheForegroundRuleIsSaidBeforeTheMusicIsLost:
    """Measured on the real phone: a YouTube-backed track goes silent 5 seconds
    after pressing home. That is YouTube's ToS, not a bug we can fix.

    So the listener has to hear the rule WHILE the music is still playing. One
    who is warned puts the phone down screen-up; one who is not thinks the app
    broke — and the founder measured what they do next: retry into "Alexa,
    toca X", which lands on Amazon Music's paywall.
    """

    # Reuse via the underlying function, NOT `= TheOtherClass._found`: that
    # rebinds `self` as the first positional arg, so `adapter` lands in
    # `title` and the envelope silently gets a test class as its title.
    _found = staticmethod(TestAFailureSaysWHICHFailure._found)

    async def _run(self, monkeypatch, *, adapter, delivered=True):
        import json

        async def _resolve(*_a, **_k):
            return self._found(adapter=adapter)

        async def _send(**_kw):
            return delivered

        async def _presence(**_kw):
            return "empty_room"

        monkeypatch.setattr(mod, "_resolve_track", _resolve)
        monkeypatch.setattr("hearqa_ai.alexa.tv.send_to_tv", _send)
        monkeypatch.setattr("hearqa_ai.alexa.tv.music_presence", _presence)
        out = await mod._play_on_music_app("u1", "a@b.com", {"query": "x"}, "pt")
        return json.loads(out["content"])

    @pytest.mark.asyncio
    async def test_a_youtube_track_warns_that_it_needs_the_screen(self, monkeypatch):
        payload = await self._run(monkeypatch, adapter="youtube")
        assert "only while the app is on screen" in payload.get("note", "")

    @pytest.mark.asyncio
    async def test_a_streamed_track_does_NOT_warn(self, monkeypatch):
        """The app's background playback infrastructure exists and works. The
        ceiling is the YouTube adapter specifically, so warning about a
        `stream` source would be telling the user a limit they do not have."""
        payload = await self._run(monkeypatch, adapter="stream")
        assert "note" not in payload

    @pytest.mark.asyncio
    async def test_nothing_is_said_about_the_screen_when_it_did_not_play(
        self, monkeypatch
    ):
        """Advice about keeping the app open is useless to someone whose song
        never started — they have a different problem, and stacking both
        makes the reply longer and less actionable."""
        payload = await self._run(monkeypatch, adapter="youtube", delivered=False)
        assert "note" not in payload
        assert payload["playing"] is False


class TestThePlayPathAsksForMUSIC:
    """A skill entrega no QUARTO DA MÚSICA — o app do celular que toca canções.
    Sem dizer que a busca é de música, `find_all` não é categorizado e "toca X"
    pode voltar um filme, um documentário ou uma trilha que só contém a palavra.

    MEDIDO NO CAMINHO REAL DA SKILL, 18/08: pedir um título de uma palavra
    devolveu a trilha de um filme da Disney com o mesmo nome, enquanto a
    gravação certa estava no índice. A regra já estava escrita no docstring do
    `execute_play_media` — "NEVER let a VOD MOVIE that merely contains the word
    hijack a request to hear the band" — e o caminho da Alexa simplesmente
    nunca passava a flag que a liga.
    """

    async def _seen(self, monkeypatch, *, repairs):
        seen: dict = {}

        async def _play(sub, ri, **kw):
            seen.update(kw)
            return {"content": "{}", "is_error": False}

        async def _repairs(*_a, **_k):
            return repairs

        monkeypatch.setattr(mod, "execute_play_media", _play)
        monkeypatch.setattr("hearqa_ai.intent.repair.repair_readings", _repairs)
        await mod._resolve_track("u1", {"query": "x"}, "pt-BR")
        return seen

    @pytest.mark.asyncio
    async def test_the_plain_path_asks_for_music(self, monkeypatch):
        assert (await self._seen(monkeypatch, repairs=[])).get("music_surface") is True

    @pytest.mark.asyncio
    async def test_the_REPAIRED_path_asks_for_music_too(self, monkeypatch):
        """Um segundo caminho que esquece a flag é o bug de volta, e só aparece
        quando a fala precisa de reparo fonético — ou seja, exatamente nas
        consultas mais difíceis."""
        seen = await self._seen(monkeypatch, repairs=["metalica"])
        assert seen.get("music_surface") is True

    @pytest.mark.asyncio
    async def test_the_EMPTY_query_path_asks_for_music_too(self, monkeypatch):
        seen: dict = {}

        async def _play(sub, ri, **kw):
            seen.update(kw)
            return {"content": "{}", "is_error": False}

        monkeypatch.setattr(mod, "execute_play_media", _play)
        await mod._resolve_track("u1", {"query": "  "}, "pt-BR")
        assert seen.get("music_surface") is True


class TestAPlayRequestMustReachThePlayTool:
    """MEDIDO NO APARELHO. O fundador pediu música, `play_media` ESTAVA
    disponível (7 ferramentas oferecidas — verificado), e o modelo respondeu
    conversando: `tools: 0` no log, nada tocou, e a skill pareceu quebrada.

    O prompt dizia COMO falar e nunca QUANDO agir. Estes testes prendem a regra
    onde ela pode ser removida por engano.
    """

    def test_the_prompt_orders_the_tool_to_be_called(self) -> None:
        assert "play_media" in mod.SYSTEM_PROMPT, (
            "sem nomear a ferramenta, o modelo não sabe que pedido de música "
            "é instrução e não assunto"
        )

    def test_the_prompt_forbids_answering_by_talking(self) -> None:
        """A falha específica: descrever o artista em vez de tocar."""
        lowered = mod.SYSTEM_PROMPT.lower()
        assert "never describe the artist" in lowered

    def test_the_prompt_names_no_artist_and_no_title(self) -> None:
        """UM EXEMPLO COM NOME REAL SERIA OVERFIT E ENVELHECERIA.

        Qual faixa uma busca resolve é decidido pelo ÍNDICE em tempo de
        leitura, não por este arquivo — um par "peça X -> toque Y" escrito aqui
        vira mentira em silêncio quando o índice muda, e ainda ensina o modelo
        a esperar aquele par. A regra vale para qualquer catálogo, em qualquer
        idioma, sem citar ninguém.
        """
        import json
        import pathlib

        model = json.loads(
            (
                pathlib.Path(mod.__file__).resolve().parents[3]
                / "alexa-skill" / "interaction-model.pt-BR.json"
            ).read_text(encoding="utf-8")
        )
        # A invocação é a única string do produto que pode aparecer.
        invocation = model["interactionModel"]["languageModel"]["invocationName"]
        prompt = mod.SYSTEM_PROMPT.replace(invocation, "")

        # DETECTOR PARCIAL, E ISSO ESTÁ MEDIDO. Procura duas ou mais palavras
        # Capitalizadas seguidas, que é a forma que um exemplo tomaria
        # ("Tocando Raul Seixas"). Foi assim que ele achou um exemplo real que
        # já estava neste prompt antes deste teste existir.
        #
        # O que ele NÃO pega, verificado: siglas ("BTS"), nomes com pontuação
        # ("AC/DC") e nomes de uma palavra só ("Beyoncé"). Não é um portão
        # completo e não deve ser lido como tal — é uma rede para a forma mais
        # provável, e barata o suficiente para rodar em toda suíte.
        #
        # NÃO É TRABALHO PARA UM MODELO. Isto pergunta "esta string contém um
        # nome próprio", que é uma questão de IDENTIDADE, não de significado —
        # e a regra deste projeto é justamente essa divisão. Além disso a suíte
        # PROÍBE chamada de modelo (`tests/test_no_live_model.py`), então um
        # juiz de LLM aqui seria não-determinístico, pago, e impossível de
        # rodar offline.
        import re
        suspects = re.findall(r"\b(?:[A-Z][a-zà-ú]+ ){1,}[A-Z][a-zà-ú]+\b", prompt)
        assert not suspects, f"nome próprio no prompt (vira exemplo obsoleto): {suspects}"
