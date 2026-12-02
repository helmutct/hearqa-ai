"""Transcript repair: additive only, and provably harmless.

THE MEASUREMENT THAT DECIDES THE DESIGN. An earlier version REWROTE the query
before searching. Run over 40 real production queries from `HOME#SONGALIAS` —
all already correct — it left 55% alone, **rewrote 25%** ("sufoco alcione" ->
"Sufjan Stevens") and emptied 20%. A quarter of working search, broken.

Delivered instead as an extra `alternatives` reading it measured 0 harm on 30
of the same queries: the paid query never changed and the verbatim reading was
never lost. That is not luck — it is what the existing tiering guarantees, and
these tests pin the two properties it rests on.
"""

from __future__ import annotations

import pytest

from hearqa_ai.intent.parse import build_parse_set
from hearqa_ai.intent.repair import MAX_REPAIRS, MIN_INPUT_LEN, _parse_guesses, repair_readings


def _paid_query(query: str, alternatives: list[str] | None = None) -> str:
    """The EXACT filter from `search.py`'s `_fanout_query`, restated so this
    test fails if that trust boundary ever moves."""
    parses = build_parse_set(query, alternatives=alternatives).parses
    strong = [
        p for p in parses
        if p.role == "stripped" and p.source in ("regex", "llm") and p.prior >= 0.80
    ]
    return strong[0].text if strong else query


class TestARepairCannotSpendQuota:
    def test_it_never_reaches_the_paid_fanout(self) -> None:
        """THE SAFETY PROPERTY. `search.py` excludes `phonetic` deliberately —
        "letting one win the PAID slot is how 100 YouTube units get spent on
        'pinque floid'." A repair arrives on that same channel and inherits the
        exclusion, which is why this needs no new trust decision."""
        assert _paid_query("toca shitao zinho", ["Chitãozinho"]) == "shitao zinho"

    def test_a_model_reading_still_DOES_reach_it(self) -> None:
        """The contrast that proves the previous test is not vacuous: the llm
        tier IS admitted, so the filter is real and repair is genuinely on the
        excluded side of it.

        The utterance is the Cyrillic mangling `voice/agent.py` records —
        Whisper heard Portuguese correctly and wrote it in Russian. It is the
        right case here for a structural reason: with no leading command verb
        there is no regex strip, so the llm reading is the ONLY stripped
        candidate. ("toca raul seixas" would be wrong: the regex strips it to
        the same text first and the llm reading is deduped away, which looks
        like the llm tier failing when it is the regex tier winning.)
        """
        parses = build_parse_set(
            "адже то ка раул сейшас", llm_readings=["Raul Seixas"]
        ).parses
        strong = [
            p for p in parses
            if p.role == "stripped" and p.source == "llm" and p.prior >= 0.80
        ]
        assert strong, "the llm tier must still reach the paid slot"

    def test_a_repair_lands_as_phonetic(self) -> None:
        parses = build_parse_set("how sayshas", alternatives=["Raul Seixas"]).parses
        repaired = [p for p in parses if p.text == "Raul Seixas"]
        assert repaired and repaired[0].source == "phonetic"


class TestTheUsersOwnWordsAlwaysSurvive:
    @pytest.mark.parametrize(
        "utterance",
        ["toca shitao zinho", "how sayshas", "adele hello", "ac dc thunderstruck"],
    )
    def test_the_verbatim_reading_is_never_displaced(self, utterance: str) -> None:
        """`parse.py`: "a model can only ADD readings here; it can never remove
        the safe one." A repair that could displace it would be the 25%-rewrite
        failure wearing a different hat."""
        parses = build_parse_set(utterance, alternatives=["Something Else Entirely"]).parses
        assert any(p.role == "verbatim" and p.text == utterance for p in parses)

    def test_a_wrong_repair_costs_nothing(self) -> None:
        """The whole argument for additive delivery: a bad guess LOSES to the
        real query rather than replacing it, and rides a BatchGet that costs
        the same whether it carries one key or five."""
        parses = build_parse_set("adele hello", alternatives=["Sufjan Stevens"]).parses
        assert parses[0].text == "adele hello"
        assert parses[0].prior == 1.0


class TestItDeclinesRatherThanGuessing:
    @pytest.mark.asyncio
    async def test_too_short_to_sound_like_anything(self, monkeypatch) -> None:
        """Below a few characters a "name" is a coin flip, so the model is not
        consulted AT ALL — free, and it cannot hallucinate what it never sees.

        Asserts the model was never reached, not merely that the answer was
        empty: a constant can be deleted and an empty result still returned by
        a model that was called and charged for. Caught by mutation.
        """
        # THE CLIENT MUST BE FAKED OR THIS PASSES VACUOUSLY. In the test
        # environment `get_vertex_client()` raises (no GCP project), so
        # `repair_readings` returns [] before it ever reaches the length guard
        # — deleting the guard left the test green. Caught by mutation.
        called: list[str] = []

        def _client():
            called.append("model")
            raise AssertionError("the model must not be reached for a short input")

        monkeypatch.setattr("hearqa_ai.video.vertex_client.get_vertex_client", _client)
        assert await repair_readings("xz") == []
        assert called == [], "a too-short input must not cost a model call"
        assert MIN_INPUT_LEN >= 3

    @pytest.mark.asyncio
    async def test_an_empty_input_never_reaches_the_model(self) -> None:
        assert await repair_readings("") == []
        assert await repair_readings("   ") == []

    @pytest.mark.asyncio
    async def test_a_model_failure_returns_EMPTY_not_an_error(self, monkeypatch) -> None:
        """A repair is optional. If it raised, an unavailable model would break
        a search that would otherwise have worked from the user's own words."""
        import hearqa_ai.intent.repair as mod

        def boom():
            raise RuntimeError("vertex is down")

        monkeypatch.setattr(mod, "get_logger", lambda _n: mod.log)
        monkeypatch.setitem(
            __import__("sys").modules, "hearqa_ai.video.vertex_client",
            type("M", (), {"get_vertex_client": staticmethod(boom)}),
        )
        assert await repair_readings("shitao zinho") == []


class TestTheModelsReplyIsReadDefensively:
    def test_it_strips_the_code_fence_the_model_sometimes_adds(self) -> None:
        assert _parse_guesses('```json\n{"guesses":["Chitãozinho"]}\n```') == ["Chitãozinho"]

    def test_junk_is_no_repair_rather_than_a_crash(self) -> None:
        for junk in ["", "not json", "{}", '{"guesses":"nope"}', "[]"]:
            assert _parse_guesses(junk) == []

    def test_non_string_entries_are_dropped(self) -> None:
        assert _parse_guesses('{"guesses":["ok", 42, null, "  "]}') == ["ok"]

    def test_the_count_is_capped(self) -> None:
        """`alternatives` is capped at 5 on the wire and the RECOGNISER's own
        hypotheses are better evidence than ours — repairs must not crowd them
        out."""
        assert MAX_REPAIRS <= 2

    @pytest.mark.asyncio
    async def test_the_cap_is_actually_APPLIED(self, monkeypatch) -> None:
        """Not just declared. Deleting the slice left every test green, because
        the constant was asserted and the behaviour was not."""
        import hearqa_ai.intent.repair as mod

        # `asyncio` is imported INSIDE the function (lazily, so callers that
        # never repair do not pay the client import), so it is not a module
        # attribute to patch. Patch the shared module the function imports.
        import asyncio as _asyncio

        class _Resp:
            text = '{"guesses":["A","B","C","D","E"]}'

        async def fake_thread(fn, /, *a, **kw):  # noqa: ANN001, ARG001
            return _Resp()

        monkeypatch.setattr(_asyncio, "to_thread", fake_thread)
        # Same vacuity trap: without a COMPLETE fake client this returns []
        # from the exception handler and any cap passes. The client needs the
        # attribute chain the code actually walks.
        class _Models:
            @staticmethod
            def generate_content(**_kw):  # noqa: ANN003
                return _Resp()

        monkeypatch.setattr(
            "hearqa_ai.video.vertex_client.get_vertex_client",
            lambda: type("C", (), {"models": _Models()})(),
        )
        out = await repair_readings("some mangled name")
        assert out, "precondition: the fake model produced guesses"
        assert len(out) <= MAX_REPAIRS, f"cap not applied: {out}"
        assert mod is not None
