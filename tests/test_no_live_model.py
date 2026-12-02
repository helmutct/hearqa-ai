"""The suite must not reach a real AI provider.

WHY THIS FILE EXISTS. Three tests asserted things they did not test, passing
for months because the model was UNREACHABLE rather than because the code was
right — `ai_provider` defaulted to "bedrock", which is denied for this account,
so every call failed open and returned nothing, which is indistinguishable from
a model with no answer.

Giving `.env` the same Groq key production uses turned them red immediately:
"Thunderstruck" resolved to "AC/DC" under a test claiming to measure
abstention, and the station-pool merge tests began failing INTERMITTENTLY,
because a real model does not answer identically twice.

Measured: the guard took the whole suite from 290s to 103s. That gap was live
network calls nobody had noticed.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.discovery.attribute import ModelUnavailable, guess_artist


@pytest.mark.asyncio
async def test_a_live_model_call_is_blocked() -> None:
    # Left unguarded this reaches the network and answers "AC/DC" in ~0.7s.
    # `ModelUnavailable` is the guard firing — the same signal a real outage
    # raises, which callers already know must never be cached as a verdict.
    with pytest.raises(ModelUnavailable):
        await guess_artist("Thunderstruck")


@pytest.mark.asyncio
async def test_a_test_may_still_install_its_own_model() -> None:
    # The guard must not take the seam away from tests whose SUBJECT is model
    # behaviour — patching `judge_titles`/`guess_artist` outright shadowed six
    # of them. Guarding at `_agent` leaves the override working.
    from hearqa_ai.home.discovery import attribute

    class _Fake:
        @staticmethod
        async def run(_prompt):
            return type("R", (), {"output": type("O", (), {"artist": "Rammstein"})()})()

    original = attribute._agent
    attribute._agent = lambda *_a, **_k: _Fake()
    try:
        assert await guess_artist("du hast") == "Rammstein"
    finally:
        attribute._agent = original
