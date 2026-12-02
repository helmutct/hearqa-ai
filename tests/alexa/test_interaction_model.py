"""The interaction model and the endpoint must agree.

THE DRIFT THIS PREVENTS is the same one `hearqa-tv/src/lib/
tvControlContract.test.ts` was written for: a second copy of a contract, with
no consumer, going quietly stale. The model actually lives in the Amazon
console — this repo holds a copy — so nothing would otherwise notice if someone
renamed an intent there and the router stopped recognising it.

A failure here means the console and `router.py` have diverged. Fix whichever
is wrong; do not "fix" the test.
"""

from __future__ import annotations

import json
import pathlib

import pytest

MODEL = json.loads(
    (
        pathlib.Path(__file__).resolve().parents[2]
        / "alexa-skill"
        / "interaction-model.pt-BR.json"
    ).read_text(encoding="utf-8")
)
LANG = MODEL["interactionModel"]["languageModel"]
INTENTS = {i["name"]: i for i in LANG["intents"]}
ROUTER = (
    pathlib.Path(__file__).resolve().parents[2]
    / "src" / "hearqa_ai" / "alexa" / "router.py"
).read_text(encoding="utf-8")


class TestTheModelIsWellFormed:
    def test_the_invocation_name_is_the_one_that_was_registered(self) -> None:
        """Amazon rejects single-word names, launch phrases and bare proper
        nouns. `adi casa` survived those rules and was verified spoken aloud —
        changing it here without re-testing recognition is how a skill becomes
        unreachable."""
        assert LANG["invocationName"] == "adi casa"

    def test_it_is_not_empty(self) -> None:
        """Guards every assertion below from passing vacuously."""
        assert len(INTENTS) >= 5


class TestEveryIntentTheRouterHandlesExists:
    @pytest.mark.parametrize(
        "intent", ["AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.HelpIntent"]
    )
    def test_the_builtins_amazon_requires_are_declared(self, intent) -> None:
        """Certification fails without these, and the router already answers
        them — an undeclared one simply never arrives."""
        assert intent in INTENTS
        assert intent in ROUTER, f"{intent} is declared but the router ignores it"

    def test_a_FALLBACK_intent_is_declared(self) -> None:
        """Without it an unmatched utterance is routed to the closest intent
        anyway, so 'que horas são' could arrive as a play request."""
        assert "AMAZON.FallbackIntent" in INTENTS


class TestTheFreeFormSlotsReachTheRouter:
    def test_every_custom_intent_carries_a_SearchQuery_slot(self) -> None:
        """`AMAZON.SearchQuery` is the only slot type that accepts arbitrary
        text. A custom intent without one cannot carry a question."""
        custom = [n for n in INTENTS if not n.startswith("AMAZON.")]
        assert custom, "precondition: there are custom intents"
        for name in custom:
            types = {s["type"] for s in INTENTS[name].get("slots", [])}
            assert "AMAZON.SearchQuery" in types, f"{name} cannot carry free text"

    def test_no_custom_intent_mixes_SearchQuery_with_another_slot(self) -> None:
        """Amazon forbids it: `AMAZON.SearchQuery` cannot share an utterance
        with another slot. The console rejects the build, which is a confusing
        place to discover it."""
        for name, intent in INTENTS.items():
            slots = intent.get("slots", [])
            if any(s["type"] == "AMAZON.SearchQuery" for s in slots):
                assert len(slots) == 1, f"{name} mixes SearchQuery with another slot"

    def test_no_sample_is_ONLY_a_slot(self) -> None:
        """Amazon rejects the model outright:

            Sample utterance "{query}" in intent "AskAdi" must include a
            carrier phrase. Sample intent utterances with phrase types cannot
            consist of only slots.

        A bare `{query}` reads like a useful catch-all — it was in this model,
        and it took a failed console build to find. There is no local way to
        run Amazon's validator, so the rule is pinned here instead.
        """
        import re

        for name, intent in INTENTS.items():
            for sample in intent.get("samples", []):
                assert not re.fullmatch(r"\s*\{[a-zA-Z_]+\}\s*", sample), (
                    f"{name}: {sample!r} is only a slot; Amazon needs a carrier phrase"
                )

    def test_every_sample_actually_uses_its_slot(self) -> None:
        """A sample without `{query}` matches a bare phrase and arrives with an
        EMPTY slot, which the router answers with 'não entendi' — it looks like
        the skill mishearing rather than like a model error."""
        for name, intent in INTENTS.items():
            if not intent.get("slots"):
                continue
            for sample in intent.get("samples", []):
                assert "{query}" in sample, f"{name}: {sample!r} carries no slot"

    def test_the_router_reads_ANY_slot_name(self) -> None:
        """The model uses one slot name today, but several single-slot intents
        are needed as phrasings grow. The router must not pin to a name, or a
        new intent silently returns nothing."""
        assert "for slot in slots.values()" in ROUTER


class TestTheRouterAnswersFallback:
    def test_the_router_handles_the_declared_fallback(self) -> None:
        """Declared in the model but unhandled in the router means an unmatched
        utterance takes the empty-slot path — the same words for a different
        reason, indistinguishable in the logs."""
        assert "AMAZON.FallbackIntent" in ROUTER


class TestAmazonsRequiredIntents:
    def test_NavigateHomeIntent_is_declared(self) -> None:
        """Amazon requires it in every custom interaction model — the Hello
        World template ships it for that reason, and a model without it fails
        validation."""
        assert "AMAZON.NavigateHomeIntent" in INTENTS

    def test_the_router_answers_it(self) -> None:
        """Declared-but-unhandled means it falls through to the empty-slot path
        and says 'não entendi' to a request that was understood perfectly."""
        assert "AMAZON.NavigateHomeIntent" in ROUTER

    def test_no_TEMPLATE_SCAFFOLDING_survived(self) -> None:
        """`HelloWorldIntent` comes from Amazon's starter template. Left in, it
        competes with our real intents for the same utterances — 'oi' would
        route to a stub instead of to Adi."""
        assert "HelloWorldIntent" not in INTENTS
