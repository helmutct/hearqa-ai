"""Live-AI test fixtures.

PR 10 — the Tier 1 gate (live_ai/pre_filter.py) sits in front of every
Tier 2 Claude call. Pre-PR-10 tests were written assuming every
request reaches stream_claude_response, so they'd suddenly fail when
Tier 1 picked `skip_unclear` on the synthetic short transcripts they
use ("hi", "no docs here", etc.). The autouse fixture below patches
`gate_decide` to always return ANSWER so the existing suite keeps
exercising the Tier 2 / RAG / topic-mode paths it was written for.

Tests that specifically exercise the gate (`tests/live_ai/test_pre_filter.py`)
do NOT need this bypass — they should not import or rely on it; they
should mock at a different layer (PydanticAI agent.run or directly).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from hearqa_ai.live_ai import router as router_module
from hearqa_ai.live_ai.schemas import GateAction, GateDecision


@pytest.fixture(autouse=True)
def _bypass_tier1_gate(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make `gate_decide` deterministically return ANSWER so legacy
    tests reach the Tier 2 path they were written to exercise.

    Override per-test by re-patching `router_module.gate_decide` with
    a real / custom stub — pytest's monkeypatch stacking ensures the
    inner patch wins for that test.
    """

    async def _always_answer(**_kwargs: object) -> tuple[GateDecision, int]:
        return (
            GateDecision(
                action=GateAction.ANSWER,
                reason="test bypass — gate fixture allowed answer",
                question_kind=None,
                speaker_hint=None,
            ),
            0,
        )

    monkeypatch.setattr(router_module, "gate_decide", _always_answer)
    yield


class FakeClaims:
    """A signed-in user with the ADVANCED entitlement.

    `email` is not decorative: the permission gate reads it
    (`shared/auth.has_permission`), so claims without one make every
    authenticated route fail inside the fixture rather than in the code
    under test — an AttributeError that reads like a product bug.
    """

    sub = "test-user-1"
    email = "test@hearqa.com"


@pytest.fixture(autouse=True)
def _authenticated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Treat every live-AI request as an authenticated ADVANCED user.

    `/v1/live-ai/stream` requires a JWT and the ADVANCED permission. That
    guard was added deliberately (commit fb2e2076) — the endpoint invokes
    Bedrock, so an anonymous caller could burn spend — but these tests
    predate it and were never updated, so all 26 have been failing on 401
    or 403 ever since. They were written to exercise streaming, tool-use,
    telemetry and variant routing; authentication is a precondition of
    reaching any of that, not the thing they test.

    Autouse so a NEW test in this package is authenticated by default.
    Anything that wants to assert the auth behaviour itself should patch
    `router_module.validate_jwt` to raise — monkeypatch stacking means the
    inner patch wins.
    """
    monkeypatch.setattr(router_module, "validate_jwt", lambda _auth: FakeClaims())
    monkeypatch.setattr(router_module, "has_permission", lambda *_a, **_k: True)
    yield
