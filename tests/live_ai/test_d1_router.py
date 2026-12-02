"""D1 — end-to-end multi-sample fork tests via the live-AI router.

Asserts that:
  * Certification template fires the D1 path (single delta + metadata
    with confidence instead of streaming).
  * Non-D1 templates (interview / conversation) keep the streaming
    path (multi-delta + metadata, no confidence chip).
  * D1 metadata carries multi_sample_count + multi_sample_confidence.
  * E1 telemetry on the D1 path includes the multi_sample dimensions.
  * D1 errors emit a clean SseError envelope (no half-stream).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.live_ai import router as router_module


def _parse_sse(stream_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw in stream_text.split("\n\n"):
        line = raw.strip()
        if not line:
            continue
        assert line.startswith("data: "), f"bad SSE line: {line!r}"
        events.append(json.loads(line[len("data: ") :]))
    return events


def _ai_call_complete_payload(mock_log: Any) -> dict[str, Any]:
    calls = [
        c
        for c in mock_log.info.call_args_list
        if c.args and c.args[0] == "ai_call_complete"
    ]
    assert len(calls) == 1, f"expected 1 ai_call_complete, got {len(calls)}"
    return dict(calls[0].kwargs)


# ---- D1 fork: certification fires multi-sample, single delta + metadata ----


def test_certification_routes_to_multi_sample(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cert questions go down the D1 path. The SSE wire is a single
    delta (the consensus answer) + metadata with multi_sample_count
    and multi_sample_confidence."""
    captured: dict[str, Any] = {}

    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        # Used by the multi-sample orchestrator. Each call yields a
        # complete sample response.
        text = f'sample-{captured.setdefault("counter", [0])[0]}'
        captured["counter"][0] += 1
        yield {"kind": "text", "text": text}
        yield {
            "kind": "stop",
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", gen,
    )

    # Patch embed_batch so the centroid pick is deterministic.
    async def _embed(
        texts: list[str], **_kw: Any,
    ) -> tuple[list[list[float]], int]:
        # Three identical vectors → all same cluster, centroid = vec
        # → confidence = 1.0.
        return ([[1.0, 0.0, 0.0]] * len(texts), 9)

    from unittest.mock import AsyncMock as _AM
    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.embed_batch",
        _AM(side_effect=_embed),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "Which AWS service is BEST for X?",
            "locale": "en-US",
            "template": "certification",
            "in_topic": False,
            "conversation_history": [],
        },
    ) as resp:
        body = resp.read().decode("utf-8")
        assert resp.status_code == 200

    events = _parse_sse(body)
    deltas = [e for e in events if e.get("kind") == "delta"]
    metadata = next(e for e in events if e.get("kind") == "metadata")

    # Multi-sample path emits exactly ONE delta with the chosen text.
    assert len(deltas) == 1
    assert deltas[0]["text"].startswith("sample-")

    # Metadata carries D1 confidence dimensions.
    assert metadata["multi_sample_count"] == 3
    assert metadata["multi_sample_confidence"] == pytest.approx(1.0)
    # Tokens sum across the 3 successful samples.
    assert metadata["input_tokens"] == 300  # 100 × 3
    assert metadata["output_tokens"] == 60  # 20 × 3


def test_interview_keeps_streaming_path(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-D1 template (interview) keeps the streaming path: multi
    deltas + metadata WITHOUT multi_sample_* fields."""

    async def gen(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"kind": "text", "text": "Hello "}
        yield {"kind": "text", "text": "world!"}
        yield {
            "kind": "stop",
            "input_tokens": 50,
            "output_tokens": 5,
            "stop_reason": "end_turn",
            "assistant_content_blocks": [
                {"type": "text", "text": "Hello world!"}
            ],
        }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "Tell me about yourself",
            "locale": "en-US",
            "template": "interview",
            "in_topic": False,
            "conversation_history": [],
        },
    ) as resp:
        body = resp.read().decode("utf-8")
        assert resp.status_code == 200

    events = _parse_sse(body)
    deltas = [e for e in events if e.get("kind") == "delta"]
    metadata = next(e for e in events if e.get("kind") == "metadata")

    # Streaming path emits multiple deltas as tokens arrive.
    assert len(deltas) == 2
    # Multi-sample fields are NOT set on the streaming-path metadata.
    assert metadata.get("multi_sample_count") is None
    assert metadata.get("multi_sample_confidence") is None


# ---- E1 telemetry on the D1 path ---------------------------------------


def test_d1_telemetry_records_multi_sample_dimensions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E1 ``ai_call_complete`` event on the D1 path records the
    multi_sample dimensions in ``custom`` so dashboards can answer:
      * Fraction of cert/exam calls firing D1.
      * Distribution of confidence by template.
      * Sample-success rate (3/3 vs 2/3 vs 1/3).
    """
    counter = {"n": 0}

    async def gen(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        counter["n"] += 1
        yield {"kind": "text", "text": "answer."}
        yield {
            "kind": "stop",
            "input_tokens": 80,
            "output_tokens": 10,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", gen,
    )

    async def _embed(
        texts: list[str], **_kw: Any,
    ) -> tuple[list[list[float]], int]:
        return ([[1.0, 0.0]] * len(texts), 9)

    from unittest.mock import AsyncMock as _AM
    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.embed_batch",
        _AM(side_effect=_embed),
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "What's the right answer?",
                "locale": "en-US",
                "template": "exam",
                "in_topic": False,
                "conversation_history": [],
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    custom = payload["custom"]
    assert custom["multi_sample"] == "on"
    assert custom["multi_sample_count"] == 3
    assert custom["multi_sample_attempted"] == 3
    assert custom["multi_sample_confidence"] == pytest.approx(1.0)


# ---- D1 error path emits clean SseError --------------------------------


def test_d1_all_samples_failing_emits_sse_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When all 3 samples fail, the D1 path emits a single SseError
    envelope and closes — no half-stream, no metadata."""
    from hearqa_ai.shared.errors import UpstreamUnavailable

    async def gen(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        raise UpstreamUnavailable("bedrock down")
        yield  # pragma: no cover

    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", gen,
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "Q?",
            "locale": "en-US",
            "template": "certification",
            "in_topic": False,
            "conversation_history": [],
        },
    ) as resp:
        body = resp.read().decode("utf-8")
        assert resp.status_code == 200

    events = _parse_sse(body)
    # Exactly one error envelope, nothing else.
    assert len(events) == 1
    assert events[0]["kind"] == "error"
    assert events[0]["error_code"] == "AI_001"


# ---- D1 metadata wire format -------------------------------------------


def test_d1_metadata_confidence_is_null_when_embed_fails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the embed batch fails on the D1 path, we still serve
    the longest response but emit confidence=null so the frontend's
    confidence-chip can degrade gracefully (e.g. show 'Unable to
    measure confidence' instead of a wrong number)."""
    texts = ["short", "longest sample text here", "med text"]
    counter = {"n": 0}

    async def gen(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        idx = counter["n"]
        counter["n"] += 1
        yield {"kind": "text", "text": texts[idx]}
        yield {
            "kind": "stop",
            "input_tokens": 50,
            "output_tokens": 10,
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", gen,
    )

    from unittest.mock import AsyncMock as _AM

    async def _embed_broken(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("titan unavailable")

    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.embed_batch",
        _AM(side_effect=_embed_broken),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "Q?",
            "locale": "en-US",
            "template": "certification",
            "in_topic": False,
            "conversation_history": [],
        },
    ) as resp:
        body = resp.read().decode("utf-8")
        assert resp.status_code == 200

    events = _parse_sse(body)
    delta = next(e for e in events if e.get("kind") == "delta")
    metadata = next(e for e in events if e.get("kind") == "metadata")

    # Longest text wins on the degraded path.
    assert delta["text"] == "longest sample text here"
    # Confidence is null — frontend handles "we couldn't measure it".
    assert metadata["multi_sample_confidence"] is None
    # Count still reports the sample count.
    assert metadata["multi_sample_count"] == 3
