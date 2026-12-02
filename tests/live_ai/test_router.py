"""Integration tests for POST /v1/live-ai/stream with a mocked Bedrock stream.

The real Bedrock call is replaced by a deterministic async generator so the
router's SSE framing + topic-marker detection can be tested end-to-end
without network or AWS credentials.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.live_ai import router as router_module


def _parse_sse_lines(stream_text: str) -> list[dict[str, Any]]:
    """Parse the raw SSE response body into a list of envelopes."""
    events: list[dict[str, Any]] = []
    for raw in stream_text.split("\n\n"):
        line = raw.strip()
        if not line:
            continue
        assert line.startswith("data: "), f"unexpected SSE line: {line!r}"
        events.append(json.loads(line[len("data: ") :]))
    return events


def _fake_stream(
    text_chunks: list[str],
    *,
    input_tokens: int = 100,
    output_tokens: int = 50,
    stop_reason: str = "end_turn",
    cache_creation_input_tokens: int | None = None,
    cache_read_input_tokens: int | None = None,
):
    """Build a callable that returns an async generator mimicking
    ``stream_claude_response``."""

    async def gen(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        for chunk in text_chunks:
            yield {"kind": "text", "text": chunk}
        yield {
            "kind": "stop",
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "stop_reason": stop_reason,
            "cache_creation_input_tokens": cache_creation_input_tokens,
            "cache_read_input_tokens": cache_read_input_tokens,
        }

    return gen


def test_stream_emits_deltas_then_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(["Hello", " ", "world", "!"]),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "Say hi",
            "locale": "en-US",
            "position": "assistant",
            "template": "conversation",
        },
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        body = resp.read().decode("utf-8")

    events = _parse_sse_lines(body)
    # 4 deltas + 1 metadata = 5 events.
    assert len(events) == 5
    assert [e["kind"] for e in events] == ["delta", "delta", "delta", "delta", "metadata"]
    assert [e["text"] for e in events[:4]] == ["Hello", " ", "world", "!"]
    meta = events[-1]
    assert meta["topic_shifted"] is False
    assert meta["input_tokens"] == 100
    assert meta["output_tokens"] == 50
    assert meta["stop_reason"] == "end_turn"


def test_stream_in_topic_mode_metadata_topic_shifted_always_false(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The post-hoc ``__topic_status__`` marker was removed in favor of a
    pre-fire ``/v1/topic-classify`` call. The streaming metadata field
    ``topic_shifted`` is now always False; the frontend reads the
    pre-classify result upstream of the live-AI fire instead.
    """
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(["Different topic.\n\n", "__topic_status__: shifted"]),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "follow up?",
            "locale": "en-US",
            "in_topic": True,
            "topic_id": "t-abc",
            "topic_anchor_question": "Original Q",
            "topic_anchor_answer": "Original A",
        },
    ) as resp:
        body = resp.read().decode("utf-8")

    events = _parse_sse_lines(body)
    assert events[-1]["kind"] == "metadata"
    # Always False after the migration — regardless of model output.
    assert events[-1]["topic_shifted"] is False


def test_stream_not_in_topic_ignores_marker_text(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the user is NOT in topic mode the metadata stays default
    (topic_shifted=false). Marker text in the body, if any, is left for
    the frontend render-time scrub to remove."""
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(["text.\n\n", "__topic_status__: shifted"]),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={"question": "Q?", "locale": "en-US", "in_topic": False},
    ) as resp:
        body = resp.read().decode("utf-8")

    events = _parse_sse_lines(body)
    assert events[-1]["topic_shifted"] is False


def test_stream_upstream_error_emits_sse_error_event(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bedrock raising mid-stream surfaces as a clean SSE error event,
    not a hung connection or a half-written response."""

    async def boom(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"kind": "text", "text": "starting..."}
        raise RuntimeError("bedrock blew up")

    monkeypatch.setattr(router_module, "stream_claude_response", boom)

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={"question": "Q?", "locale": "en-US"},
    ) as resp:
        body = resp.read().decode("utf-8")

    events = _parse_sse_lines(body)
    # The first event is the partial delta; the second is the wrapped error.
    assert events[0]["kind"] == "delta"
    assert events[0]["text"] == "starting..."
    assert events[-1]["kind"] == "error"
    assert events[-1]["error_code"] == "AI_001"


def test_stream_propagates_cache_token_counts_into_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B3 — the cache_creation / cache_read token counts surfaced by
    Bedrock when prompt caching is active must flow through the SSE
    metadata envelope so the frontend + observability dashboards can
    compute the session-level cache hit rate."""
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(
            ["ok"],
            cache_creation_input_tokens=1234,
            cache_read_input_tokens=567,
        ),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={"question": "Q?", "locale": "en-US"},
    ) as resp:
        body = resp.read().decode("utf-8")

    events = _parse_sse_lines(body)
    meta = events[-1]
    assert meta["kind"] == "metadata"
    assert meta["cache_creation_input_tokens"] == 1234
    assert meta["cache_read_input_tokens"] == 567


def test_stream_validates_request_shape(client: TestClient) -> None:
    """Pydantic validation runs before we ever open a stream — bad
    payloads come back as 422 without burning a Bedrock call."""
    resp = client.post(
        "/v1/live-ai/stream",
        json={"locale": "en-US"},  # missing required `question`
    )
    assert resp.status_code == 422


def test_stream_practice_evaluate_response_path(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end of the evaluate-response path — server must accept the
    practice mode fields, the prompt builder must route, and the stream
    must still come back as SSE."""
    captured: dict[str, str] = {}

    captured_messages: list[dict[str, str]] = []

    async def gen(
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        **_kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        captured["system"] = system_prompt
        captured_messages.extend(messages)
        yield {"kind": "text", "text": '{"score": 80}'}
        yield {"kind": "stop", "stop_reason": "end_turn", "input_tokens": 50, "output_tokens": 10}

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "My answer.",
            "locale": "en-US",
            "mode": "evaluate_response",
            "practice_sub_type": "coding",
            "challenge_context": "Write fizzbuzz.",
        },
    ) as resp:
        body = resp.read().decode("utf-8")

    events = _parse_sse_lines(body)
    assert events[0]["text"] == '{"score": 80}'
    # The eval-rubric must have made it into the system prompt.
    assert "Evaluate the candidate's code solution" in captured["system"]
    # Messages API shape: at least one user turn carrying the challenge
    # and the user's answer.
    assert any("Write fizzbuzz." in m["content"] for m in captured_messages)
    assert any("My answer." in m["content"] for m in captured_messages)
    # Final turn must be a user turn (Anthropic Messages API requirement).
    assert captured_messages[-1]["role"] == "user"
