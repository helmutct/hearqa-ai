"""E2 — prompt_construction_failure event emit tests.

The event is a single ``log.warning`` line with a stable schema so
the CloudWatch metric filter in observability.tf can extract:

  * failure_type → CloudWatch dimension ``FailureType``
  * endpoint     → CloudWatch dimension ``Endpoint``

These tests pin the wire shape so a refactor doesn't accidentally
break the metric filter's pattern match.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from hearqa_ai.shared.quality_events import FailureType, emit_failure


def _captured_warning_kwargs(mock_log: Any, event: str) -> dict[str, Any]:
    calls = [
        c
        for c in mock_log.warning.call_args_list
        if c.args and c.args[0] == event
    ]
    assert len(calls) == 1, f"expected 1 {event} log, got {len(calls)}"
    return dict(calls[0].kwargs)


def test_emit_failure_writes_warning_with_canonical_schema() -> None:
    with patch("hearqa_ai.shared.quality_events.log") as mock_log:
        emit_failure(
            failure_type=FailureType.QUESTION_EMBED_FAILED,
            endpoint="/v1/live-ai/stream",
            correlation_id="cid-abc",
            detail="reason: titan timeout",
        )
        kwargs = _captured_warning_kwargs(mock_log, "prompt_construction_failure")

    assert kwargs["failure_type"] == "question_embed_failed"
    assert kwargs["endpoint"] == "/v1/live-ai/stream"
    assert kwargs["correlation_id"] == "cid-abc"
    assert kwargs["detail"] == "reason: titan timeout"


def test_emit_failure_tolerates_null_correlation_id() -> None:
    """Some emit-sites don't have access to the request's correlation_id
    (the soft-failure happens inside a fire-and-forget background task,
    or inside a generator that was handed a sub-context). Null is
    handled gracefully — emitted as empty string for CloudWatch
    parseability."""
    with patch("hearqa_ai.shared.quality_events.log") as mock_log:
        emit_failure(
            failure_type=FailureType.RAG_UPFRONT_FAILED,
            endpoint="/v1/live-ai/stream",
            correlation_id=None,
            detail="x",
        )
        kwargs = _captured_warning_kwargs(mock_log, "prompt_construction_failure")

    assert kwargs["correlation_id"] == ""


def test_failure_type_enum_values_are_stable_dimension_strings() -> None:
    """Each enum value becomes a CloudWatch dimension VALUE. Any
    change to these strings would change the metric series identity
    and break dashboards.

    If you need a new failure_type, ADD to the enum — never rename
    the existing ones. This test pins the rename surface."""
    assert FailureType.QUESTION_EMBED_FAILED.value == "question_embed_failed"
    assert FailureType.RAG_BOTH_PATHS_FAILED.value == "rag_both_paths_failed"
    assert FailureType.RAG_UPFRONT_FAILED.value == "rag_upfront_failed"
    assert FailureType.TOOL_INPUT_UNPARSEABLE.value == "tool_input_unparseable"
    assert FailureType.UNKNOWN_TOOL_CALLED.value == "unknown_tool_called"
    assert FailureType.MULTI_SAMPLE_EMBED_FAILED.value == "multi_sample_embed_failed"
    assert FailureType.MULTI_SAMPLE_PARTIAL.value == "multi_sample_partial"


def test_emit_failure_never_raises_even_with_weird_inputs() -> None:
    """The emit-site is on a fall-back path — by definition, the
    caller has already handled the original failure and just wants
    to record it. ``emit_failure`` must not raise itself."""
    # Empty endpoint, empty detail — both legal.
    with patch("hearqa_ai.shared.quality_events.log"):
        emit_failure(
            failure_type=FailureType.UNKNOWN_TOOL_CALLED,
            endpoint="",
            correlation_id=None,
        )

    # All FailureType values usable.
    with patch("hearqa_ai.shared.quality_events.log"):
        for ft in FailureType:
            emit_failure(
                failure_type=ft,
                endpoint="/v1/test",
                correlation_id="cid",
                detail="",
            )
