"""E1 — live-AI stream end-to-end telemetry tests.

Asserts that the canonical ``ai_call_complete`` event fires once per
stream lifecycle and carries the full dimension set: model_id,
selection reason, history_size, RAG flags, summary flags, token
counts, stop_reason, latency, correlation_id.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.live_ai import router as router_module


def _parse_sse_lines(stream_text: str) -> list[dict[str, Any]]:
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
    cache_creation_input_tokens: int | None = 200,
    cache_read_input_tokens: int | None = 4500,
):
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


def _ai_call_complete_payload(mock_log: Any) -> dict[str, Any]:
    calls = [
        c
        for c in mock_log.info.call_args_list
        if c.args and c.args[0] == "ai_call_complete"
    ]
    assert len(calls) == 1, f"expected 1 ai_call_complete, got {len(calls)}"
    return dict(calls[0].kwargs)


def test_happy_path_emits_canonical_telemetry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One stream → one ``ai_call_complete`` event with the full set
    of populated dimensions."""
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(["Hello", " ", "world"]),
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "What is recursion?",
                "locale": "en-US",
                "template": "interview",
                "in_topic": False,
                "conversation_history": [],
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    assert payload["endpoint"] == "/v1/live-ai/stream"
    assert payload["template"] == "interview"
    assert payload["locale"] == "en-US"
    assert payload["input_tokens"] == 100
    assert payload["output_tokens"] == 50
    assert payload["cache_creation_input_tokens"] == 200
    assert payload["cache_read_input_tokens"] == 4500
    assert payload["stop_reason"] == "end_turn"
    # D3 model routing decision recorded.
    assert "model_id" in payload
    assert payload["model_id"].startswith("us.")
    assert "model_selection_reason" in payload
    # Latency was measured.
    assert payload["latency_ms"] >= 0
    # output_text_chars populates in custom.
    assert payload["custom"]["output_text_chars"] == len("Hello world")
    # Precheck was skipped (no X-Session-ID header in the test).
    assert payload["custom"]["precheck_outcome"] == "skipped"


def test_correlation_id_pinned_from_request_header(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An inbound X-Correlation-ID header is threaded into the
    canonical telemetry event, enabling cross-service tracing."""
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(["ok"]),
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "anything",
                "locale": "en-US",
                "in_topic": False,
                "conversation_history": [],
            },
            headers={"X-Correlation-ID": "trace-from-upstream-abcd1234"},
        ) as resp:
            resp.read()
            assert resp.status_code == 200
            # Echoed back so the caller can correlate client-side.
            assert resp.headers.get("x-correlation-id") == "trace-from-upstream-abcd1234"

        payload = _ai_call_complete_payload(mock_log)

    assert payload["correlation_id"] == "trace-from-upstream-abcd1234"


def test_history_size_propagates(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``history_size`` records the count of conversation turns the
    request brought in, useful for D5 / B7 effectiveness analysis."""
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(["ok"]),
    )

    history = [
        {"role": "user", "content": f"q{i}", "importance": 5}
        for i in range(8)
    ]

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "follow up",
                "locale": "en-US",
                "in_topic": False,
                "conversation_history": history,
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    assert payload["history_size"] == 8


def test_d3_routing_decision_propagates_to_telemetry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D3 routing rules — a coding-practice + evaluate_response call
    routes to Sonnet, and the telemetry records the decision."""
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(['{"score": 80}']),
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "My answer.",
                "locale": "en-US",
                "mode": "evaluate_response",
                "practice_sub_type": "coding",
                "challenge_context": "Write fizzbuzz.",
                "in_topic": False,
                "conversation_history": [],
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    # D3 routes coding practice to Sonnet 4.5; the telemetry surfaces
    # the model + the reason that fired.
    assert payload["is_complex_route"] is True
    assert "sonnet" in payload["model_id"]
    assert payload["model_selection_reason"]


def test_telemetry_records_template_and_mode(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both template (e.g. ``practice``) and mode (e.g.
    ``evaluate_response``) propagate.

    ``certification + practice_sub_type=exam`` triggers the D1
    multi-sample fork. That module imports ``stream_claude_response``
    independently of ``router_module``, so we mock BOTH bindings
    here — otherwise multi-sample's reference resolves to the real
    function and the test hits live Bedrock (and pytest fails on the
    unraisable-exception warning from the unclosed aiobotocore
    connection at teardown)."""
    monkeypatch.setattr(
        router_module,
        "stream_claude_response",
        _fake_stream(["ok"]),
    )
    monkeypatch.setattr(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response",
        _fake_stream(["ok"]),
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "anything",
                "locale": "en-US",
                "template": "certification",
                "mode": "generate_challenge",
                "practice_sub_type": "exam",
                "in_topic": False,
                "conversation_history": [],
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    assert payload["template"] == "certification"
    assert payload["mode"] == "generate_challenge"
    assert payload["sub_type"] == "exam"
