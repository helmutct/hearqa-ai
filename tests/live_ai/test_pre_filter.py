"""PR 10 — Tier 1 gate behavioral tests.

These tests exercise the pre_filter agent directly without going
through the FastAPI router; the live_ai/conftest.py autouse fixture
that bypasses the gate for legacy tests doesn't apply because we're
not invoking the router. We mock at the PydanticAI agent layer via
`agent.override()` so the tests don't hit Bedrock.

Coverage focus:
  - The Pydantic schema validates GateDecision shapes correctly
  - The router-side router contract: each GateAction value maps to
    the right SSE envelope (gate_skip vs gate_wait) on the wire
  - The PR 8 absorption: the prompt MUST include the duplicate-
    detection cases (echo of prior answer / VAD-split duplicate)
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from hearqa_ai.live_ai import pre_filter
from hearqa_ai.live_ai.pre_filter import (
    _TIER1_PROMPT,
    fail_open_decision,
)
from hearqa_ai.live_ai.schemas import (
    GateAction,
    GateDecision,
    QuestionKind,
    SseGateSkip,
    SseGateWait,
)

# ---- Schema -----------------------------------------------------------------


def test_gate_decision_minimal_fields_validate() -> None:
    """The minimal valid GateDecision: action + reason. Other fields
    are optional."""
    d = GateDecision(action=GateAction.ANSWER, reason="clear question")
    assert d.action == GateAction.ANSWER
    assert d.reason == "clear question"
    assert d.question_kind is None
    assert d.speaker_hint is None


def test_gate_decision_with_optional_fields() -> None:
    d = GateDecision(
        action=GateAction.ANSWER,
        reason="walks through quicksort",
        question_kind=QuestionKind.WALKTHROUGH,
        speaker_hint="candidate",
    )
    assert d.question_kind == QuestionKind.WALKTHROUGH
    assert d.speaker_hint == "candidate"


def test_gate_decision_rejects_empty_reason() -> None:
    """Reason has min_length=1 so empty / whitespace-only fails."""
    with pytest.raises(ValidationError):
        GateDecision(action=GateAction.ANSWER, reason="")


def test_gate_decision_rejects_overlong_reason() -> None:
    """Bound the reason so Nova Micro's response budget stays tight."""
    with pytest.raises(ValidationError):
        GateDecision(action=GateAction.ANSWER, reason="x" * 201)


def test_gate_decision_rejects_unknown_action() -> None:
    """The StrEnum constraint rejects values outside the documented
    action set — no silent acceptance of free-form labels."""
    with pytest.raises(ValidationError):
        GateDecision.model_validate({"action": "ignore_it", "reason": "x"})


def test_gate_decision_rejects_invalid_speaker_hint() -> None:
    """speaker_hint is a Literal — only the documented values pass."""
    with pytest.raises(ValidationError):
        GateDecision(
            action=GateAction.ANSWER,
            reason="x",
            speaker_hint="random",  # type: ignore[arg-type]
        )


# ---- SSE envelopes ----------------------------------------------------------


def test_sse_gate_skip_serializes_with_kind() -> None:
    msg = SseGateSkip(action=GateAction.SKIP_BACKCHANNEL, reason="uh-huh")
    payload = msg.model_dump()
    assert payload == {
        "kind": "gate_skip",
        "action": "skip_backchannel",
        "reason": "uh-huh",
    }


def test_sse_gate_wait_carries_merge_hint() -> None:
    """The wire format separates wait (no merge) from merge-and-wait."""
    plain = SseGateWait(
        action=GateAction.WAIT_MORE_SPEECH,
        reason="mid-clause",
    )
    merge = SseGateWait(
        action=GateAction.MERGE_WITH_PREVIOUS,
        reason="continuation of prior",
        merge_hint=True,
    )
    assert plain.model_dump()["merge_hint"] is False
    assert merge.model_dump()["merge_hint"] is True


# ---- Fail-open contract -----------------------------------------------------


def test_fail_open_returns_answer_with_reason() -> None:
    """When Tier 1 is unavailable the router calls fail_open_decision
    so Tier 2 still fires — better to spend a Tier 2 call on an
    unfiltered transcript than to leave the user hanging."""
    d = fail_open_decision("tier1 timeout after 5s")
    assert d.action == GateAction.ANSWER
    assert "tier1" in d.reason


def test_fail_open_truncates_long_reason() -> None:
    """The schema bounds reason at 200 chars; fail_open trims first
    so it can't raise mid-construction."""
    d = fail_open_decision("x" * 500)
    assert len(d.reason) <= 200


# ---- Prompt content invariants ----------------------------------------------


def test_tier1_prompt_lists_every_documented_action() -> None:
    """Each GateAction value must appear in the system prompt so the
    LLM knows when to pick it. Catches the "add an action to the
    enum but forget the prompt" regression."""
    for action in GateAction:
        assert action.value in _TIER1_PROMPT, (
            f"GateAction {action.value!r} not mentioned in _TIER1_PROMPT — "
            "the LLM will never produce it"
        )


def test_tier1_prompt_absorbs_pr8_duplicate_detection_cases() -> None:
    """PR 8 (cross-correlation echo detection) was superseded by the
    Tier 1 gate. The prompt MUST explicitly enumerate the duplicate-
    detection cases that PR 8 would have caught:

      - Echo of the assistant's most recent answer (screen-reader
        playback, tab-audio bleed)
      - VAD-split duplicate (one utterance split into two finals)
      - Whisper hallucinated boilerplate ("thanks for watching",
        Karpathy loop)

    If any of these cases drops out of the prompt, the regression
    risk is real — PR 8's deferred coverage moves silently back to
    "no defense at all"."""
    must_mention = [
        "Echo of the assistant",
        "VAD-split duplicate",
        "Karpathy",
        "screen-reader",
    ]
    for keyword in must_mention:
        assert keyword in _TIER1_PROMPT, (
            f"PR 8 absorption regression: _TIER1_PROMPT no longer mentions "
            f"{keyword!r}. Restore the duplicate-detection cases."
        )


def test_tier1_prompt_bias_doc_favors_answer_on_doubt() -> None:
    """Better to spend a Tier 2 call than to swallow a real question.
    The bias section is part of the prompt's contract with the LLM."""
    assert "When in doubt" in _TIER1_PROMPT
    assert "answer" in _TIER1_PROMPT.lower()


# ---- gate_decide formatting helper ------------------------------------------


def test_format_last_n_handles_empty() -> None:
    """First turn of a session — no prior context. The helper renders
    a sensible placeholder rather than an empty string so the prompt
    doesn't have a dangling header."""
    out = pre_filter._format_last_n(None)
    assert "first turn" in out.lower() or "none" in out.lower()
    out2 = pre_filter._format_last_n([])
    assert "first turn" in out2.lower() or "none" in out2.lower()


def test_format_last_n_truncates_per_turn() -> None:
    """A single long answer can't blow the gate's token budget."""
    long_turn = {"role": "assistant", "content": "x" * 1000}
    out = pre_filter._format_last_n([long_turn])
    # 200-char cap per turn + ellipsis
    assert "…" in out
    assert "x" * 1000 not in out


def test_format_last_n_caps_item_count() -> None:
    """Only the most recent 4 turns reach the prompt — older context
    is in the rolling summary."""
    msgs = [{"role": "user", "content": f"turn {i}"} for i in range(10)]
    out = pre_filter._format_last_n(msgs, max_items=4)
    assert "turn 6" in out
    assert "turn 7" in out
    assert "turn 8" in out
    assert "turn 9" in out
    assert "turn 0" not in out
    assert "turn 5" not in out
