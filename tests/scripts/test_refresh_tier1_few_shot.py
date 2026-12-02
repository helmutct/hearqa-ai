"""PR 20 — unit tests for the offline few-shot refresh script.

Only the pure functions are covered — the CloudWatch fetch path is
operator-side (boto3 + IAM) and verified via the actual run.
"""

from __future__ import annotations

import importlib
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

# Make the project's scripts/ directory importable. We don't ship it
# inside the hearqa_ai package because the script is an operator
# tool, not runtime code.
_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(_SCRIPTS))
refresh = importlib.import_module("refresh_tier1_few_shot")


# ---- parse_since ------------------------------------------------------------


def test_parse_since_accepts_hours() -> None:
    assert refresh.parse_since("12h") == timedelta(hours=12)


def test_parse_since_accepts_days() -> None:
    assert refresh.parse_since("30d") == timedelta(days=30)


def test_parse_since_accepts_weeks() -> None:
    assert refresh.parse_since("4w") == timedelta(weeks=4)


def test_parse_since_treats_months_as_30_days() -> None:
    assert refresh.parse_since("1m") == timedelta(days=30)


def test_parse_since_rejects_malformed() -> None:
    with pytest.raises(Exception):
        refresh.parse_since("not-a-duration")


def test_parse_since_rejects_unknown_unit() -> None:
    with pytest.raises(Exception):
        refresh.parse_since("5y")


# ---- select_top_k -----------------------------------------------------------


def _ev(transcript: str, reason: str) -> dict[str, Any]:
    """Build a synthetic ai_call_complete event with the shape the
    script expects from CloudWatch."""
    return {
        "event": "ai_call_complete",
        "custom": {
            "tier1_action": "skip_hallucination",
            "transcript": transcript,
            "tier1_reason": reason,
        },
    }


def test_select_top_k_dedupes_by_transcript() -> None:
    events = [
        _ev("thanks for watching", "Karpathy loop boilerplate phrase"),
        _ev("thanks for watching", "Whisper hallucination on quiet audio"),
        _ev("subscribe now", "Whisper boilerplate after silence"),
    ]
    out = refresh.select_top_k(events, top_k=10)
    transcripts = [ex.transcript for ex in out]
    assert "thanks for watching" in transcripts
    assert "subscribe now" in transcripts
    assert len(transcripts) == 2


def test_select_top_k_orders_by_occurrence() -> None:
    """Most-frequent transcript should land first in the rank."""
    events = (
        [_ev("repeated noise", "Karpathy loop boilerplate phrase")] * 5
        + [_ev("rare noise", "Whisper boilerplate after silence")]
    )
    out = refresh.select_top_k(events, top_k=5)
    assert out[0].transcript == "repeated noise"
    assert out[0].occurrence_count == 5


def test_select_top_k_filters_short_reasons() -> None:
    """One-word verdicts ("yes") aren't useful few-shot anchors."""
    events = [
        _ev("uh huh", "uh"),  # Reason too short → drop.
        _ev("uh huh", "Whisper boilerplate after silence"),  # Survives.
    ]
    out = refresh.select_top_k(events, top_k=10, min_reason_chars=10)
    assert len(out) == 1
    assert out[0].reason == "Whisper boilerplate after silence"


def test_select_top_k_caps_at_top_k() -> None:
    events = [_ev(f"transcript {i}", "Karpathy loop boilerplate phrase") for i in range(20)]
    out = refresh.select_top_k(events, top_k=5)
    assert len(out) == 5


def test_select_top_k_skips_malformed_events() -> None:
    """Events missing the structured shape don't crash the script."""
    events: list[dict[str, Any]] = [
        {"event": "ai_call_complete"},  # No custom at all.
        {"event": "ai_call_complete", "custom": "not-a-dict"},
        {"event": "ai_call_complete", "custom": {"tier1_reason": "x"}},  # No transcript.
        _ev("real one", "Karpathy loop boilerplate phrase"),
    ]
    out = refresh.select_top_k(events, top_k=10)
    assert len(out) == 1
    assert out[0].transcript == "real one"


# ---- render_python_snippet --------------------------------------------------


def test_render_empty_emits_compileable_python() -> None:
    snippet = refresh.render_python_snippet([])
    assert "_FEW_SHOT_EXAMPLES" in snippet
    assert "[]" in snippet
    # Empty snippets MUST be valid Python so paste-into-pre_filter.py
    # never breaks the import.
    compile(snippet, "<snippet>", "exec")


def test_render_with_examples_emits_compileable_python() -> None:
    examples = [
        refresh.FewShotExample(
            transcript="thanks for watching",
            reason="Karpathy loop boilerplate phrase",
            occurrence_count=12,
        ),
        refresh.FewShotExample(
            transcript='quote " inside',
            reason="contains an escapable double quote",
            occurrence_count=3,
        ),
    ]
    snippet = refresh.render_python_snippet(examples)
    assert "thanks for watching" in snippet
    assert "observed 12x" in snippet
    assert "observed 3x" in snippet
    compile(snippet, "<snippet>", "exec")


def test_render_escapes_backslashes_and_quotes() -> None:
    """A transcript containing characters that would otherwise close
    the Python string literal must round-trip safely."""
    examples = [
        refresh.FewShotExample(
            transcript='backslash \\ and "quote"',
            reason='escape me \\ and "this"',
            occurrence_count=1,
        ),
    ]
    snippet = refresh.render_python_snippet(examples)
    # Must still compile + actually load the data back.
    ns: dict[str, object] = {}
    exec(snippet, ns)
    out = ns["_FEW_SHOT_EXAMPLES"]
    assert isinstance(out, list) and len(out) == 1
    transcript, reason = out[0]  # type: ignore[misc]
    assert transcript == 'backslash \\ and "quote"'
    assert reason == 'escape me \\ and "this"'
