"""D7 — multi-call tool-use loop integration tests.

Asserts the router's end-to-end behaviour:

  * When the user has ``rag_doc_ids``, the Bedrock invocation
    carries the ``search_user_docs`` tool definition.
  * When Claude emits a tool_use block, the router executes the
    tool and re-invokes Bedrock with the assistant + tool_result
    turns appended.
  * The user sees text deltas streamed through across all
    iterations (the multi-call dance is invisible from the SSE
    side except for added latency).
  * Token counts accumulate across iterations.
  * The cap (MAX_TOOL_USE_ROUNDS) ends the turn cleanly when hit.
  * E1 telemetry records tool_calls + tool_iterations + tool_cap_hit.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.live_ai import router as router_module
from hearqa_ai.live_ai.tools import MAX_TOOL_USE_ROUNDS


def _parse_sse_lines(stream_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw in stream_text.split("\n\n"):
        line = raw.strip()
        if not line:
            continue
        assert line.startswith("data: "), f"unexpected SSE line: {line!r}"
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


def _bypass_auth_and_rag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Helper — bypass precheck + JWT validation + upfront RAG fetch
    so we can drive the tool_use loop with a fixed user_id + doc_ids
    without standing up the Java precheck dependency."""

    class _FakePrecheck:
        remaining_ai_calls_today = 100
        session_status = "ACTIVE"

    async def _ok_precheck(*_a: Any, **_kw: Any) -> Any:
        return _FakePrecheck()

    monkeypatch.setattr(router_module, "cached_ai_precheck", _ok_precheck)

    class _FakeClaims:
        sub = "user-1"
        # The permission gate reads claims.email; without it every
        # authenticated route 500s inside the fixture, not the code.
        email = "test@hearqa.com"

    monkeypatch.setattr(
        router_module, "validate_jwt", lambda _: _FakeClaims(),
    )

    # Skip the upfront D4 hybrid retrieval; we want to test the
    # TOOL-USE path explicitly, which requires user_id + rag_doc_ids
    # but not a populated reference_context.
    async def _no_rag(*_a: Any, **_kw: Any) -> str | None:
        return None

    monkeypatch.setattr(
        router_module, "_resolve_rag_reference_context", _no_rag,
    )


# ---- Tool not enabled when no rag_doc_ids ------------------------------


def test_tools_not_enabled_when_no_rag_doc_ids(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """User without rag_doc_ids → no tool definitions sent. Backward
    compat with the pre-D7 path."""
    captured_tools: list[Any] = []

    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        captured_tools.append(kwargs.get("tools"))
        yield {"kind": "text", "text": "hi"}
        yield {
            "kind": "stop",
            "stop_reason": "end_turn",
            "input_tokens": 10,
            "output_tokens": 5,
            "assistant_content_blocks": [{"type": "text", "text": "hi"}],
        }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "no docs here",
            "locale": "en-US",
            "in_topic": False,
            "conversation_history": [],
        },
    ) as resp:
        resp.read()
        assert resp.status_code == 200

    assert captured_tools == [None]


# ---- Tools enabled when rag_doc_ids present ----------------------------


def test_tools_passed_when_rag_doc_ids_present(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bypass_auth_and_rag(monkeypatch)
    captured_tools: list[Any] = []

    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        captured_tools.append(kwargs.get("tools"))
        yield {"kind": "text", "text": "hi"}
        yield {
            "kind": "stop",
            "stop_reason": "end_turn",
            "input_tokens": 10,
            "output_tokens": 5,
            "assistant_content_blocks": [{"type": "text", "text": "hi"}],
        }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "search please",
            "locale": "en-US",
            "in_topic": False,
            "conversation_history": [],
            "rag_doc_ids": ["d1", "d2"],
        },
        headers={
            "Authorization": "Bearer fake-jwt",
            "X-Session-ID": "sess-1",
        },
    ) as resp:
        resp.read()
        assert resp.status_code == 200

    assert captured_tools[0] is not None
    assert len(captured_tools[0]) == 1
    assert captured_tools[0][0]["name"] == "search_user_docs"


# ---- Multi-call loop: tool_use → execute → continue --------------------


def test_tool_use_triggers_second_invocation_with_tool_result(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 1: Claude emits tool_use → router executes →
    Round 2: Claude emits text + end_turn. User sees concatenated
    text across both rounds; the tool execution is invisible."""
    _bypass_auth_and_rag(monkeypatch)

    invocations: list[dict[str, Any]] = []

    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        invocations.append(kwargs)
        round_n = len(invocations)
        if round_n == 1:
            # Claude "thinks out loud" then invokes the tool.
            yield {"kind": "text", "text": "Let me search... "}
            yield {
                "kind": "tool_use",
                "id": "toolu_1",
                "name": "search_user_docs",
                "input": {"query": "AssumeRole syntax"},
            }
            yield {
                "kind": "stop",
                "stop_reason": "tool_use",
                "input_tokens": 100,
                "output_tokens": 20,
                "assistant_content_blocks": [
                    {"type": "text", "text": "Let me search... "},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "search_user_docs",
                        "input": {"query": "AssumeRole syntax"},
                    },
                ],
            }
        else:
            # Claude continues with the result.
            yield {"kind": "text", "text": "found it: foo bar."}
            yield {
                "kind": "stop",
                "stop_reason": "end_turn",
                "input_tokens": 150,
                "output_tokens": 30,
                "assistant_content_blocks": [
                    {"type": "text", "text": "found it: foo bar."}
                ],
            }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    async def _exec(*_a: Any, **_kw: Any) -> dict[str, object]:
        return {
            "chunks": [{"doc_id": "d1", "content": "x", "score": 0.9}],
            "is_error": False,
            "error": None,
        }

    monkeypatch.setattr(
        router_module, "execute_search_user_docs", AsyncMock(side_effect=_exec),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "How does IAM cross-account work?",
            "locale": "en-US",
            "in_topic": False,
            "conversation_history": [],
            "rag_doc_ids": ["d1"],
        },
        headers={
            "Authorization": "Bearer fake-jwt",
            "X-Session-ID": "sess-1",
        },
    ) as resp:
        body = resp.read().decode("utf-8")
        assert resp.status_code == 200

    # Two Bedrock invocations: one with the tool_use, one after
    # tool_result.
    assert len(invocations) == 2

    # Round 2's messages must include the assistant tool_use turn +
    # the user tool_result turn appended.
    round2_messages = invocations[1]["messages"]
    assert len(round2_messages) >= 3  # original user + assistant + tool_result
    assistant_turn = round2_messages[-2]
    user_tool_result_turn = round2_messages[-1]
    assert assistant_turn["role"] == "assistant"
    assert any(
        b.get("type") == "tool_use" for b in assistant_turn["content"]
    )
    assert user_tool_result_turn["role"] == "user"
    assert user_tool_result_turn["content"][0]["type"] == "tool_result"
    assert user_tool_result_turn["content"][0]["tool_use_id"] == "toolu_1"

    # User-visible text concatenates across rounds.
    events = _parse_sse_lines(body)
    deltas = [e["text"] for e in events if e.get("kind") == "delta"]
    assert "Let me search... " in deltas
    assert "found it: foo bar." in deltas

    # Final metadata reports cumulative tokens.
    metadata = next(e for e in events if e.get("kind") == "metadata")
    assert metadata["input_tokens"] == 250  # 100 + 150
    assert metadata["output_tokens"] == 50  # 20 + 30
    assert metadata["stop_reason"] == "end_turn"


# ---- Cap enforcement ---------------------------------------------------


def test_tool_use_cap_hit_ends_turn(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If Claude keeps emitting tool_use beyond MAX_TOOL_USE_ROUNDS,
    the router ends the turn gracefully (no further Bedrock calls,
    no exception)."""
    _bypass_auth_and_rag(monkeypatch)

    invocation_count = 0

    async def gen(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        nonlocal invocation_count
        invocation_count += 1
        # Always returns tool_use - cap should kick in.
        yield {"kind": "text", "text": f"round{invocation_count} "}
        yield {
            "kind": "tool_use",
            "id": f"toolu_{invocation_count}",
            "name": "search_user_docs",
            "input": {"query": "again"},
        }
        yield {
            "kind": "stop",
            "stop_reason": "tool_use",
            "input_tokens": 50,
            "output_tokens": 10,
            "assistant_content_blocks": [
                {"type": "text", "text": f"round{invocation_count} "},
                {
                    "type": "tool_use",
                    "id": f"toolu_{invocation_count}",
                    "name": "search_user_docs",
                    "input": {"query": "again"},
                },
            ],
        }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    async def _exec(*_a: Any, **_kw: Any) -> dict[str, object]:
        return {
            "chunks": [{"doc_id": "d1", "content": "x", "score": 0.5}],
            "is_error": False,
            "error": None,
        }

    monkeypatch.setattr(
        router_module, "execute_search_user_docs", AsyncMock(side_effect=_exec),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "exhaust my tool budget",
            "locale": "en-US",
            "in_topic": False,
            "conversation_history": [],
            "rag_doc_ids": ["d1"],
        },
        headers={
            "Authorization": "Bearer fake-jwt",
            "X-Session-ID": "sess-1",
        },
    ) as resp:
        body = resp.read().decode("utf-8")
        assert resp.status_code == 200

    # Total invocations = MAX_TOOL_USE_ROUNDS + 1 (the original).
    assert invocation_count == MAX_TOOL_USE_ROUNDS + 1

    # Stream still ends cleanly with a metadata event.
    events = _parse_sse_lines(body)
    metadata = [e for e in events if e.get("kind") == "metadata"]
    assert len(metadata) == 1
    assert metadata[0]["stop_reason"] == "tool_use"


# ---- E1 telemetry surfaces D7 dimensions ------------------------------


def test_d7_telemetry_records_tool_call_count(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ai_call_complete`` carries tool_calls + tool_iterations in
    the custom dict so dashboards can answer:
      * what fraction of calls invoke the tool
      * average tool_iterations per call
      * tool_cap_hit fraction.
    """
    _bypass_auth_and_rag(monkeypatch)

    invocation = 0

    async def gen(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        nonlocal invocation
        invocation += 1
        if invocation == 1:
            yield {
                "kind": "tool_use",
                "id": "t1",
                "name": "search_user_docs",
                "input": {"query": "x"},
            }
            yield {
                "kind": "stop",
                "stop_reason": "tool_use",
                "input_tokens": 50,
                "output_tokens": 5,
                "assistant_content_blocks": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "search_user_docs",
                        "input": {"query": "x"},
                    }
                ],
            }
        else:
            yield {"kind": "text", "text": "done"}
            yield {
                "kind": "stop",
                "stop_reason": "end_turn",
                "input_tokens": 100,
                "output_tokens": 10,
                "assistant_content_blocks": [{"type": "text", "text": "done"}],
            }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    async def _exec(*_a: Any, **_kw: Any) -> dict[str, object]:
        return {
            "chunks": [{"doc_id": "d1", "content": "x", "score": 0.5}],
            "is_error": False,
            "error": None,
        }

    monkeypatch.setattr(
        router_module, "execute_search_user_docs", AsyncMock(side_effect=_exec),
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "ask",
                "locale": "en-US",
                "in_topic": False,
                "conversation_history": [],
                "rag_doc_ids": ["d1"],
            },
            headers={
                "Authorization": "Bearer fake-jwt",
                "X-Session-ID": "sess-1",
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    custom = payload["custom"]
    assert custom["tools_enabled"] is True
    assert custom["tool_calls"] == 1
    assert custom["tool_iterations"] == 1
    assert custom["tool_cap_hit"] is False


# ---- Tool error surfaces gracefully ------------------------------------


def test_tool_is_error_returns_as_tool_result_so_claude_can_pivot(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the tool returns is_error=True, the router still appends
    a tool_result turn (with is_error=True) and re-invokes Bedrock.
    Claude is trained to handle this — it doesn't terminate the
    stream."""
    _bypass_auth_and_rag(monkeypatch)
    invocations: list[dict[str, Any]] = []

    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        invocations.append(kwargs)
        if len(invocations) == 1:
            yield {
                "kind": "tool_use",
                "id": "t1",
                "name": "search_user_docs",
                "input": {"query": "x"},
            }
            yield {
                "kind": "stop",
                "stop_reason": "tool_use",
                "input_tokens": 50,
                "output_tokens": 5,
                "assistant_content_blocks": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "search_user_docs",
                        "input": {"query": "x"},
                    }
                ],
            }
        else:
            yield {"kind": "text", "text": "pivoting without docs."}
            yield {
                "kind": "stop",
                "stop_reason": "end_turn",
                "input_tokens": 100,
                "output_tokens": 10,
                "assistant_content_blocks": [
                    {"type": "text", "text": "pivoting without docs."}
                ],
            }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)

    async def _exec_error(*_a: Any, **_kw: Any) -> dict[str, object]:
        return {
            "chunks": [],
            "is_error": True,
            "error": "Cohere unavailable",
        }

    monkeypatch.setattr(
        router_module,
        "execute_search_user_docs",
        AsyncMock(side_effect=_exec_error),
    )

    with client.stream(
        "POST",
        "/v1/live-ai/stream",
        json={
            "question": "anything",
            "locale": "en-US",
            "in_topic": False,
            "conversation_history": [],
            "rag_doc_ids": ["d1"],
        },
        headers={
            "Authorization": "Bearer fake-jwt",
            "X-Session-ID": "sess-1",
        },
    ) as resp:
        body = resp.read().decode("utf-8")
        assert resp.status_code == 200

    assert len(invocations) == 2

    # Round-2 tool_result has is_error=True.
    round2_messages = invocations[1]["messages"]
    user_turn = round2_messages[-1]
    tool_result = user_turn["content"][0]
    assert tool_result["is_error"] is True
    assert "Cohere unavailable" in tool_result["content"]

    # Stream continued cleanly to end_turn.
    events = _parse_sse_lines(body)
    assert any(e.get("text") == "pivoting without docs." for e in events)
