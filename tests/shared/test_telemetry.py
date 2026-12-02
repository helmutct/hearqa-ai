"""E1 — canonical AI-call telemetry tests.

Asserts the contract:

  * ``async with AICallTelemetry(...)`` measures latency and emits
    one ``ai_call_complete`` log event.
  * Default-valued fields are scrubbed from the event payload.
  * Identity / timing fields are always present.
  * Exceptions set ``error_code`` and propagate.
  * ``correlation_id`` is stable across the context (caller can pin
    or accept the default).

structlog writes via ``PrintLoggerFactory`` (stdout, bypassing
stdlib logging). To assert structured event payloads we patch the
module-level ``log`` and inspect the call kwargs.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from hearqa_ai.shared.telemetry import AICallTelemetry, _scrub_defaults


def _ai_call_complete_payload(mock_log: Any) -> dict[str, Any]:
    """Return the kwargs dict from the single ``ai_call_complete``
    call against the mocked logger."""
    calls = [c for c in mock_log.info.call_args_list if c.args and c.args[0] == "ai_call_complete"]
    assert len(calls) == 1, f"expected 1 ai_call_complete log, got {len(calls)}"
    return dict(calls[0].kwargs)


# ---- happy path ---------------------------------------------------------


@pytest.mark.asyncio
async def test_basic_lifecycle_emits_one_event() -> None:
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        async with AICallTelemetry(endpoint="/v1/test") as t:
            t.user_id = "u1"
            t.template = "interview"
            t.input_tokens = 100
            t.output_tokens = 50

        payload = _ai_call_complete_payload(mock_log)
    assert payload["endpoint"] == "/v1/test"
    assert payload["user_id"] == "u1"
    assert payload["template"] == "interview"
    assert payload["input_tokens"] == 100
    assert payload["output_tokens"] == 50
    assert isinstance(payload["latency_ms"], int)
    assert payload["latency_ms"] >= 0


@pytest.mark.asyncio
async def test_correlation_id_defaults_to_random_uuid16() -> None:
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        async with AICallTelemetry(endpoint="/v1/x") as t:
            cid_during_call = t.correlation_id

        payload = _ai_call_complete_payload(mock_log)
    assert payload["correlation_id"] == cid_during_call
    assert len(cid_during_call) == 16
    int(cid_during_call, 16)  # hex-only


@pytest.mark.asyncio
async def test_correlation_id_can_be_pinned() -> None:
    """Caller can supply a correlation_id for cross-service tracing."""
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        async with AICallTelemetry(
            endpoint="/v1/x",
            correlation_id="parent-cid-from-upstream",
        ):
            pass
        payload = _ai_call_complete_payload(mock_log)
    assert payload["correlation_id"] == "parent-cid-from-upstream"


# ---- error path ---------------------------------------------------------


@pytest.mark.asyncio
async def test_exception_sets_error_code_and_propagates() -> None:
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with pytest.raises(RuntimeError):
            async with AICallTelemetry(endpoint="/v1/test") as t:
                t.user_id = "u1"
                raise RuntimeError("boom")

        payload = _ai_call_complete_payload(mock_log)
    assert payload["error_code"] == "RuntimeError"
    assert payload["latency_ms"] >= 0


@pytest.mark.asyncio
async def test_explicit_error_code_is_preserved_over_exception() -> None:
    """If the caller sets ``error_code`` before raising, that wins —
    the structured error code the call populated is more useful than
    the exception class name (``BUDGET_001`` > ``RuntimeError``)."""
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with pytest.raises(RuntimeError):
            async with AICallTelemetry(endpoint="/v1/test") as t:
                t.error_code = "BUDGET_001"
                raise RuntimeError("downstream rejected")

        payload = _ai_call_complete_payload(mock_log)
    assert payload["error_code"] == "BUDGET_001"


# ---- scrubbing ----------------------------------------------------------


def test_scrub_drops_none_zero_empty_false() -> None:
    payload = {
        "correlation_id": "abc",
        "endpoint": "/v1/x",
        "timestamp_start_ms": 1,
        "timestamp_end_ms": 2,
        "latency_ms": 1,
        "user_id": None,        # dropped
        "input_tokens": 0,      # dropped
        "used_rag": False,      # dropped
        "template": "",         # dropped
        "custom": {},           # dropped (empty dict)
        "model_id": "claude",   # kept
        "output_tokens": 42,    # kept
    }
    scrubbed = _scrub_defaults(payload)
    assert "user_id" not in scrubbed
    assert "input_tokens" not in scrubbed
    assert "used_rag" not in scrubbed
    assert "template" not in scrubbed
    assert "custom" not in scrubbed
    assert scrubbed["model_id"] == "claude"
    assert scrubbed["output_tokens"] == 42


def test_scrub_always_keeps_identity_timing_fields() -> None:
    """Even when the timing fields are zero (e.g. event constructed
    without entering the context), they survive scrubbing because
    dashboards rely on their presence to count attempted calls."""
    payload = {
        "correlation_id": "abc",
        "endpoint": "/v1/x",
        "timestamp_start_ms": 0,
        "timestamp_end_ms": 0,
        "latency_ms": 0,
    }
    scrubbed = _scrub_defaults(payload)
    assert "correlation_id" in scrubbed
    assert "endpoint" in scrubbed
    assert "timestamp_start_ms" in scrubbed
    assert "timestamp_end_ms" in scrubbed
    assert "latency_ms" in scrubbed


def test_scrub_keeps_populated_custom_dict() -> None:
    payload = {
        "correlation_id": "abc",
        "endpoint": "/v1/x",
        "timestamp_start_ms": 1,
        "timestamp_end_ms": 2,
        "latency_ms": 1,
        "custom": {"batch_size": 5},
    }
    scrubbed = _scrub_defaults(payload)
    assert scrubbed["custom"] == {"batch_size": 5}


# ---- feature dimensions -------------------------------------------------


@pytest.mark.asyncio
async def test_feature_flags_propagate() -> None:
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        async with AICallTelemetry(endpoint="/v1/live-ai/stream") as t:
            t.used_rag = True
            t.rag_chunk_count = 8
            t.used_rerank = True
            t.used_summary = True
            t.summary_version = 3
            t.in_topic = True
            t.has_question_embedding = True
            t.history_size = 15
            t.is_complex_route = True
            t.model_selection_reason = "coding_practice"

        payload = _ai_call_complete_payload(mock_log)
    assert payload["used_rag"] is True
    assert payload["rag_chunk_count"] == 8
    assert payload["used_rerank"] is True
    assert payload["used_summary"] is True
    assert payload["summary_version"] == 3
    assert payload["in_topic"] is True
    assert payload["has_question_embedding"] is True
    assert payload["history_size"] == 15
    assert payload["is_complex_route"] is True
    assert payload["model_selection_reason"] == "coding_practice"


@pytest.mark.asyncio
async def test_token_accounting_includes_cache_fields() -> None:
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        async with AICallTelemetry(endpoint="/v1/live-ai/stream") as t:
            t.input_tokens = 1234
            t.output_tokens = 567
            t.cache_creation_input_tokens = 800
            t.cache_read_input_tokens = 4321
            t.stop_reason = "end_turn"

        payload = _ai_call_complete_payload(mock_log)
    assert payload["input_tokens"] == 1234
    assert payload["output_tokens"] == 567
    assert payload["cache_creation_input_tokens"] == 800
    assert payload["cache_read_input_tokens"] == 4321
    assert payload["stop_reason"] == "end_turn"


# ---- streaming-handler split lifecycle ---------------------------------


@pytest.mark.asyncio
async def test_handler_seed_then_generator_enters() -> None:
    """The streaming pattern: handler creates the telemetry,
    populates request-level fields, hands it to the generator which
    enters the context (starts the latency clock) and exits on
    stream completion."""

    # Step 1: handler-side construction. No latency clock yet.
    telemetry = AICallTelemetry(endpoint="/v1/live-ai/stream")
    telemetry.user_id = "user-xyz"
    telemetry.template = "certification"
    telemetry.locale = "pt"
    assert telemetry.timestamp_start_ms == 0
    assert telemetry.latency_ms == 0

    # Step 2: generator enters the context (real handler returns
    # StreamingResponse with this generator; FastAPI iterates it
    # after the handler returns).
    from collections.abc import AsyncIterator

    async def _generator() -> AsyncIterator[bytes]:
        async with telemetry as t:
            t.model_id = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
            yield b"chunk1"
            yield b"chunk2"

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        chunks = [c async for c in _generator()]
        payload = _ai_call_complete_payload(mock_log)

    assert chunks == [b"chunk1", b"chunk2"]
    # Request-level fields seeded by the handler are present.
    assert payload["user_id"] == "user-xyz"
    assert payload["template"] == "certification"
    assert payload["locale"] == "pt"
    # Generator-set fields are also present.
    assert payload["model_id"] == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    # Latency was measured by the generator's context.
    assert payload["latency_ms"] >= 0


@pytest.mark.asyncio
async def test_custom_dict_used_for_non_generalisable_dimensions() -> None:
    """The ``custom`` dict is the escape hatch for per-endpoint
    dimensions that don't generalise (embed batch_size, RAG
    total_chunks_searched, etc.)."""
    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        async with AICallTelemetry(endpoint="/v1/embed") as t:
            t.custom["batch_size"] = 5
            t.custom["dimensions"] = 1024
            t.custom["normalize"] = True

        payload = _ai_call_complete_payload(mock_log)
    assert payload["custom"] == {
        "batch_size": 5,
        "dimensions": 1024,
        "normalize": True,
    }
