"""Tests for the shared answer engine — the generic agentic tool-use loop.

Mocks ``stream_claude_response`` + supplies fake tool executors so the loop
logic (dispatch by name, action side-channel, round cap) is exercised without
Bedrock or any real service.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

import hearqa_ai.shared.answer_engine as engine

FAKE_TOOL = {
    "name": "fake_tool",
    "description": "x",
    "input_schema": {"type": "object", "properties": {}},
}


async def _drain(agen: AsyncIterator[dict[str, object]]) -> list[dict[str, object]]:
    return [ev async for ev in agen]


@pytest.mark.asyncio
async def test_plain_text_passthrough_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        assert kwargs.get("tools") is None  # no tools when none passed
        yield {"kind": "text", "text": "Hello "}
        yield {"kind": "text", "text": "world"}
        yield {
            "kind": "stop",
            "stop_reason": "end_turn",
            "input_tokens": 50,
            "output_tokens": 5,
            "assistant_content_blocks": [{"type": "text", "text": "Hello world"}],
        }

    monkeypatch.setattr(engine, "stream_claude_response", gen)
    events = await _drain(
        engine.stream_answer(system_prompt="sys", messages=[{"role": "user", "content": "hi"}])
    )
    texts = "".join(e["text"] for e in events if e["kind"] == "text")
    stops = [e for e in events if e["kind"] == "stop"]
    assert texts == "Hello world"
    assert len(stops) == 1 and stops[0]["tool_iterations"] == 0


@pytest.mark.asyncio
async def test_tool_loop_dispatches_executor_then_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invocations: list[dict[str, Any]] = []

    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        invocations.append(kwargs)
        if len(invocations) == 1:
            yield {"kind": "text", "text": "looking… "}
            yield {"kind": "tool_use", "id": "t1", "name": "fake_tool", "input": {"q": "x"}}
            yield {
                "kind": "stop",
                "stop_reason": "tool_use",
                "input_tokens": 100,
                "output_tokens": 20,
                "assistant_content_blocks": [
                    {"type": "text", "text": "looking… "},
                    {"type": "tool_use", "id": "t1", "name": "fake_tool", "input": {"q": "x"}},
                ],
            }
        else:
            yield {"kind": "text", "text": "answer."}
            yield {
                "kind": "stop",
                "stop_reason": "end_turn",
                "input_tokens": 150,
                "output_tokens": 30,
                "assistant_content_blocks": [{"type": "text", "text": "answer."}],
            }

    calls: list[dict[str, Any]] = []

    async def executor(ri: dict) -> dict:
        calls.append(ri)
        return {"content": "tool said hi", "is_error": False, "action": None}

    monkeypatch.setattr(engine, "stream_claude_response", gen)
    events = await _drain(
        engine.stream_answer(
            system_prompt="sys",
            messages=[{"role": "user", "content": "hi"}],
            tools=[FAKE_TOOL],
            executors={"fake_tool": executor},
        )
    )
    texts = "".join(e["text"] for e in events if e["kind"] == "text")
    stop = next(e for e in events if e["kind"] == "stop")
    assert texts == "looking… answer."
    assert len(invocations) == 2 and calls == [{"q": "x"}]
    assert stop["tool_iterations"] == 1 and stop["input_tokens"] == 250


@pytest.mark.asyncio
async def test_action_event_is_emitted(monkeypatch: pytest.MonkeyPatch) -> None:
    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        if not getattr(gen, "done", False):
            gen.done = True  # type: ignore[attr-defined]
            yield {"kind": "tool_use", "id": "t1", "name": "fake_tool", "input": {}}
            yield {
                "kind": "stop", "stop_reason": "tool_use",
                "assistant_content_blocks": [
                    {"type": "tool_use", "id": "t1", "name": "fake_tool", "input": {}}
                ],
            }
        else:
            yield {"kind": "text", "text": "now playing."}
            yield {"kind": "stop", "stop_reason": "end_turn", "assistant_content_blocks": []}

    async def executor(_ri: dict) -> dict:
        return {"content": "ok", "is_error": False,
                "action": {"type": "play", "envelope": {"id": "e1", "title": "Song"}}}

    monkeypatch.setattr(engine, "stream_claude_response", gen)
    events = await _drain(
        engine.stream_answer(
            system_prompt="sys", messages=[{"role": "user", "content": "play"}],
            tools=[FAKE_TOOL], executors={"fake_tool": executor},
        )
    )
    actions = [e for e in events if e["kind"] == "action"]
    assert len(actions) == 1
    assert actions[0]["action"]["type"] == "play"
    assert actions[0]["action"]["envelope"]["title"] == "Song"


@pytest.mark.asyncio
async def test_unknown_tool_returns_error_not_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        if not getattr(gen, "done", False):
            gen.done = True  # type: ignore[attr-defined]
            yield {"kind": "tool_use", "id": "t1", "name": "ghost_tool", "input": {}}
            yield {"kind": "stop", "stop_reason": "tool_use",
                   "assistant_content_blocks": [
                       {"type": "tool_use", "id": "t1", "name": "ghost_tool", "input": {}}]}
        else:
            yield {"kind": "text", "text": "ok"}
            yield {"kind": "stop", "stop_reason": "end_turn", "assistant_content_blocks": []}

    monkeypatch.setattr(engine, "stream_claude_response", gen)
    # No executor registered for "ghost_tool" → must not raise.
    events = await _drain(
        engine.stream_answer(
            system_prompt="sys", messages=[{"role": "user", "content": "x"}],
            tools=[FAKE_TOOL], executors={},
        )
    )
    assert any(e["kind"] == "stop" for e in events)


@pytest.mark.asyncio
async def test_round_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    async def gen(**_kw: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"kind": "tool_use", "id": "t", "name": "fake_tool", "input": {}}
        yield {"kind": "stop", "stop_reason": "tool_use",
               "assistant_content_blocks": [
                   {"type": "tool_use", "id": "t", "name": "fake_tool", "input": {}}]}

    async def executor(_ri: dict) -> dict:
        return {"content": "again", "is_error": False, "action": None}

    monkeypatch.setattr(engine, "stream_claude_response", gen)
    events = await _drain(
        engine.stream_answer(
            system_prompt="sys", messages=[{"role": "user", "content": "x"}],
            tools=[FAKE_TOOL], executors={"fake_tool": executor},
        )
    )
    stop = next(e for e in events if e["kind"] == "stop")
    assert stop["tool_iterations"] == engine.MAX_TOOL_USE_ROUNDS
