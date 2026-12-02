"""D7 — bedrock_stream tool_use parsing tests.

Verifies the stream layer's Anthropic-protocol handling:

  * Tools array is included in the payload when ``tools=`` is passed.
  * Streamed ``input_json_delta`` events are accumulated into a
    single parsed tool_use event on content_block_stop.
  * Text content blocks AND tool_use content blocks are
    reconstructed into ``assistant_content_blocks`` in index order
    on the terminal ``stop`` event.
  * Backward-compat: when ``tools`` is None, no tools field is sent
    and the stop event still carries an (empty / text-only)
    assistant_content_blocks list.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest

from hearqa_ai.live_ai.bedrock_stream import (
    _reset_bedrock_client_cache,
    build_anthropic_payload,
    stream_claude_response,
)
from hearqa_ai.live_ai.prompt_builder import ClaudeMessage
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.live_ai.tools import SEARCH_USER_DOCS_TOOL


@pytest.fixture(autouse=True)
def _reset_client_cache():
    """Force `_get_bedrock_client` to re-run lazy init on every test so
    the per-test `_get_session` mock is actually consulted."""
    _reset_bedrock_client_cache()
    yield
    _reset_bedrock_client_cache()


def _user(content: str) -> ClaudeMessage:
    return ClaudeMessage(role="user", content=content)


# ---- Payload ------------------------------------------------------------


def test_payload_omits_tools_when_none() -> None:
    payload = build_anthropic_payload(
        system_prompt="sys",
        messages=[_user("hi")],
    )
    assert "tools" not in payload


def test_payload_includes_tools_array_when_passed() -> None:
    payload = build_anthropic_payload(
        system_prompt="sys",
        messages=[_user("hi")],
        tools=[SEARCH_USER_DOCS_TOOL],
    )
    assert payload["tools"] == [SEARCH_USER_DOCS_TOOL]


# ---- Streaming protocol — fake Bedrock event sequence -------------------


def _chunk(d: dict[str, Any]) -> dict[str, Any]:
    """Wrap a parsed event in the Bedrock event-stream envelope."""
    return {"chunk": {"bytes": json.dumps(d).encode("utf-8")}}


class _FakeBedrockBody:
    """Mimics an async iterator over Bedrock event-stream events."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = events

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self._gen()

    async def _gen(self) -> AsyncIterator[dict[str, Any]]:
        for e in self._events:
            yield e


class _FakeBedrockClient:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = events

    async def __aenter__(self) -> _FakeBedrockClient:
        return self

    async def __aexit__(self, *_a: Any) -> None:
        pass

    async def invoke_model_with_response_stream(
        self, **_kwargs: Any,
    ) -> dict[str, Any]:
        return {"body": _FakeBedrockBody(self._events)}


class _FakeBedrockSession:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = events

    def client(self, _name: str) -> _FakeBedrockClient:
        return _FakeBedrockClient(self._events)


@pytest.mark.asyncio
async def test_text_only_stream_reconstructs_assistant_text_block() -> None:
    """Pre-D7 happy path. No tool_use blocks; the stream emits text
    deltas and a single text-only assistant_content_blocks list on
    stop."""
    events = [
        _chunk({"type": "message_start", "message": {"usage": {"input_tokens": 12}}}),
        _chunk({
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        }),
        _chunk({
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Hello "},
        }),
        _chunk({
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "world."},
        }),
        _chunk({"type": "content_block_stop", "index": 0}),
        _chunk({
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 5},
        }),
        _chunk({"type": "message_stop"}),
    ]

    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_FakeBedrockSession(events),
    ):
        collected: list[dict[str, Any]] = []
        async for ev in stream_claude_response(
            system_prompt="sys",
            messages=[_user("hi")],
        ):
            collected.append(ev)

    texts = [e["text"] for e in collected if e["kind"] == "text"]
    assert texts == ["Hello ", "world."]
    stop = collected[-1]
    assert stop["kind"] == "stop"
    assert stop["stop_reason"] == "end_turn"
    assert stop["assistant_content_blocks"] == [
        {"type": "text", "text": "Hello world."},
    ]


@pytest.mark.asyncio
async def test_tool_use_event_carries_parsed_input() -> None:
    """input_json_delta events are concatenated then JSON-parsed
    into the tool_use event's ``input`` field."""
    events = [
        _chunk({"type": "message_start", "message": {"usage": {"input_tokens": 20}}}),
        _chunk({
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_xyz",
                "name": "search_user_docs",
            },
        }),
        _chunk({
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"qu'},
        }),
        _chunk({
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": 'ery": "AssumeRole"}'},
        }),
        _chunk({"type": "content_block_stop", "index": 0}),
        _chunk({
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 8},
        }),
        _chunk({"type": "message_stop"}),
    ]

    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_FakeBedrockSession(events),
    ):
        collected: list[dict[str, Any]] = []
        async for ev in stream_claude_response(
            system_prompt="sys",
            messages=[_user("hi")],
            tools=[SEARCH_USER_DOCS_TOOL],
        ):
            collected.append(ev)

    tool_use_events = [e for e in collected if e["kind"] == "tool_use"]
    assert len(tool_use_events) == 1
    assert tool_use_events[0]["id"] == "toolu_xyz"
    assert tool_use_events[0]["name"] == "search_user_docs"
    assert tool_use_events[0]["input"] == {"query": "AssumeRole"}

    stop = next(e for e in collected if e["kind"] == "stop")
    assert stop["stop_reason"] == "tool_use"
    # assistant_content_blocks holds the tool_use payload verbatim
    # so the next-turn re-invoke can replay it.
    assert stop["assistant_content_blocks"] == [
        {
            "type": "tool_use",
            "id": "toolu_xyz",
            "name": "search_user_docs",
            "input": {"query": "AssumeRole"},
        },
    ]


@pytest.mark.asyncio
async def test_mixed_text_and_tool_use_preserves_block_order() -> None:
    """Claude emits some text, then a tool_use block. The
    assistant_content_blocks list reconstructs both in index order
    so the next-turn re-invoke replays the model's reasoning
    verbatim."""
    events = [
        _chunk({"type": "message_start", "message": {"usage": {"input_tokens": 30}}}),
        # Block 0: text "Let me check..."
        _chunk({
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        }),
        _chunk({
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Let me check..."},
        }),
        _chunk({"type": "content_block_stop", "index": 0}),
        # Block 1: tool_use
        _chunk({
            "type": "content_block_start",
            "index": 1,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_1",
                "name": "search_user_docs",
            },
        }),
        _chunk({
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '{"query": "x"}'},
        }),
        _chunk({"type": "content_block_stop", "index": 1}),
        _chunk({
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 10},
        }),
        _chunk({"type": "message_stop"}),
    ]

    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_FakeBedrockSession(events),
    ):
        collected: list[dict[str, Any]] = []
        async for ev in stream_claude_response(
            system_prompt="sys",
            messages=[_user("hi")],
            tools=[SEARCH_USER_DOCS_TOOL],
        ):
            collected.append(ev)

    stop = next(e for e in collected if e["kind"] == "stop")
    assert stop["assistant_content_blocks"] == [
        {"type": "text", "text": "Let me check..."},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "search_user_docs",
            "input": {"query": "x"},
        },
    ]


@pytest.mark.asyncio
async def test_malformed_tool_input_json_falls_back_to_empty_dict() -> None:
    """If Claude streams unparseable tool_use input (an edge that's
    theoretically possible during partial JSON), the stream surfaces
    the tool_use event with ``input={}`` rather than raising —
    Claude then sees the empty-query result and pivots."""
    events = [
        _chunk({"type": "message_start", "message": {"usage": {"input_tokens": 5}}}),
        _chunk({
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_x",
                "name": "search_user_docs",
            },
        }),
        _chunk({
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": '{"query":'},
        }),
        _chunk({"type": "content_block_stop", "index": 0}),
        _chunk({
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 3},
        }),
        _chunk({"type": "message_stop"}),
    ]

    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_FakeBedrockSession(events),
    ):
        collected: list[dict[str, Any]] = []
        async for ev in stream_claude_response(
            system_prompt="sys",
            messages=[_user("hi")],
            tools=[SEARCH_USER_DOCS_TOOL],
        ):
            collected.append(ev)

    tool_use_events = [e for e in collected if e["kind"] == "tool_use"]
    assert len(tool_use_events) == 1
    assert tool_use_events[0]["input"] == {}


# ---- Groq failover ------------------------------------------------------
#
# Before this, the ONLY fallback here was Bedrock -> Bedrock: on AccessDenied,
# retry the primary Haiku model. A Bedrock REGION outage raised
# UpstreamUnavailable and Adi was down across every streamed surface.


class _ExplodingClient:
    """A Bedrock client whose invoke fails the way an outage fails."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    async def __aenter__(self) -> "_ExplodingClient":
        return self

    async def __aexit__(self, *_a: Any) -> None:
        pass

    async def invoke_model_with_response_stream(self, **_kwargs: Any):
        raise self._error


class _ExplodingSession:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def client(self, _name: str) -> _ExplodingClient:
        return _ExplodingClient(self._error)


async def _fake_gemini_stream(**kwargs: Any):
    _CAPTURED.update(kwargs)
    yield {"kind": "text", "text": "from gemini"}
    yield {
        "kind": "stop", "stop_reason": "end_turn",
        "input_tokens": None, "output_tokens": None,
        "cache_creation_input_tokens": None, "cache_read_input_tokens": None,
        "assistant_content_blocks": [],
    }


_CAPTURED: dict[str, Any] = {}


@pytest.mark.asyncio
async def test_a_bedrock_outage_falls_back_to_gemini() -> None:
    """THE OUTAGE THIS FIXES. Not AccessDenied — a plain unreachable region."""
    _CAPTURED.clear()
    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_ExplodingSession(RuntimeError("region unreachable")),
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.gemini_is_configured", return_value=True
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.stream_gemini_response", _fake_gemini_stream
    ):
        events = [e async for e in stream_claude_response(
            system_prompt="sys", messages=[_user("hi")],
        )]

    assert [e["kind"] for e in events] == ["text", "stop"]
    assert events[0]["text"] == "from gemini"


@pytest.mark.asyncio
async def test_the_fallback_carries_the_system_prompt_and_tools() -> None:
    """MEASURED: with tools attached but no system prompt, llama-3.3-70b called
    play_media for "what is rock music?" — playback nobody asked for. The rule
    that prevents that lives in the prompt, so it must ride along."""
    _CAPTURED.clear()
    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_ExplodingSession(RuntimeError("down")),
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.gemini_is_configured", return_value=True
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.stream_gemini_response", _fake_gemini_stream
    ):
        [_ async for _ in stream_claude_response(
            system_prompt="THE RULES",
            messages=[_user("hi")],
            tools=[SEARCH_USER_DOCS_TOOL],
        )]

    assert _CAPTURED["system_prompt"] == "THE RULES"
    assert _CAPTURED["tools"] == [SEARCH_USER_DOCS_TOOL]


@pytest.mark.asyncio
async def test_an_unconfigured_gemini_still_raises_the_bedrock_error() -> None:
    """Without a key there is no fallback, and the ORIGINAL failure is what
    should surface — inventing a second error would send whoever reads the log
    chasing the wrong provider."""
    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_ExplodingSession(RuntimeError("down")),
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.gemini_is_configured", return_value=False
    ):
        with pytest.raises(UpstreamUnavailable):
            [_ async for _ in stream_claude_response(
                system_prompt="sys", messages=[_user("hi")],
            )]


@pytest.mark.asyncio
async def test_both_providers_failing_reports_the_bedrock_error() -> None:
    """The Bedrock error describes the PRIMARY path. Surfacing Groq's instead
    would be the wrong diagnosis for an incident."""

    async def _boom(**_kw: Any):
        raise RuntimeError("gemini is down too")
        yield  # pragma: no cover - makes this an async generator

    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_ExplodingSession(RuntimeError("bedrock is down")),
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.gemini_is_configured", return_value=True
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.stream_gemini_response", _boom
    ):
        with pytest.raises(UpstreamUnavailable) as excinfo:
            [_ async for _ in stream_claude_response(
                system_prompt="sys", messages=[_user("hi")],
            )]

    assert "bedrock is down" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_failure_AFTER_tokens_have_been_sent_does_not_fail_over() -> None:
    """NO MID-STREAM FAILOVER, deliberately.

    Half an answer is already on screen. Restarting on another model would
    append a second, differently-worded half — worse than the error, because
    the user cannot tell which half to believe.
    """
    events = [
        _chunk({"type": "message_start", "message": {"usage": {"input_tokens": 1}}}),
        _chunk({"type": "content_block_start", "index": 0,
                "content_block": {"type": "text", "text": ""}}),
        _chunk({"type": "content_block_delta", "index": 0,
                "delta": {"type": "text_delta", "text": "half an answer"}}),
    ]

    class _DiesMidStreamBody:
        def __init__(self, evs: list[dict[str, Any]]) -> None:
            self._evs = evs

        def __aiter__(self):
            async def _gen():
                for e in self._evs:
                    yield e
                raise RuntimeError("connection dropped")
            return _gen()

    class _MidStreamClient:
        async def __aenter__(self): return self
        async def __aexit__(self, *_a: Any) -> None: pass
        async def invoke_model_with_response_stream(self, **_kw: Any):
            return {"body": _DiesMidStreamBody(events)}

    class _MidStreamSession:
        def client(self, _name: str) -> _MidStreamClient:
            return _MidStreamClient()

    called: list[str] = []

    async def _should_not_run(**_kw: Any):
        called.append("gemini")
        yield {"kind": "text", "text": "second half"}

    with patch(
        "hearqa_ai.live_ai.bedrock_stream._get_session",
        return_value=_MidStreamSession(),
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.gemini_is_configured", return_value=True
    ), patch(
        "hearqa_ai.live_ai.bedrock_stream.stream_gemini_response", _should_not_run
    ):
        got: list[dict[str, Any]] = []
        with pytest.raises(UpstreamUnavailable):
            async for e in stream_claude_response(
                system_prompt="sys", messages=[_user("hi")],
            ):
                got.append(e)

    assert [e["text"] for e in got if e["kind"] == "text"] == ["half an answer"]
    assert called == [], "a mid-stream failure must NOT restart on another model"
