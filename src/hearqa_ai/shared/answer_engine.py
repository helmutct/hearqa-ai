"""Shared answer engine — the single tool-use streaming loop used by
the Adi-first chats surface (and available to the legacy live-AI path).

Before this module the D7 `search_user_docs` tool-use loop lived inlined
inside ``live_ai/router.py`` and the new ``chats/router.py`` had **no
retrieval at all** — the typed Adi chat could not read the user's
documents. This extracts the loop so the single Adi chat grounds its
answers in the user's library with the same hybrid-RAG + on-demand
search tool the interview path uses.

Design: a thin async generator over ``stream_claude_response``. It
yields ``{"kind":"text","text":...}`` deltas as they stream, and when
the model emits a ``tool_use`` block it executes ``search_user_docs``
server-side, feeds the results back, and re-invokes — capped at
``MAX_TOOL_USE_ROUNDS``. A final ``{"kind":"stop", ...}`` event carries
the accumulated token usage + tool stats so callers can log cost.

The pre-baked ``reference_context`` (when the caller supplies one inside
``messages``) still ships to the model; the tool is **additive** — the
model's choice to refine retrieval, not a failure fallback.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence

from hearqa_ai.live_ai.bedrock_stream import stream_claude_response
from hearqa_ai.live_ai.tools import MAX_TOOL_USE_ROUNDS
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.quality_events import FailureType, emit_failure

log = get_logger(__name__)

AbortCheck = Callable[[], Awaitable[bool]]
# An executor takes the model's raw tool input and returns
# ``{"content": str, "is_error": bool, "action": dict | None}``. ``action``
# (when present) is a side-channel — e.g. ``{"type":"play","envelope":{…}}`` —
# that the caller forwards to the frontend; ``content`` is what the model sees.
ToolExecutor = Callable[[dict], Awaitable[dict]]


def _accum(running: int | None, incoming: object) -> int | None:
    """Sum an int across Bedrock iterations so the final usage reflects
    the COMPLETE cost of the user-visible turn, not the last sub-call."""
    if not isinstance(incoming, int):
        return running
    if running is None:
        return incoming
    return running + incoming


async def stream_answer(
    *,
    system_prompt: str,
    messages: Sequence[dict],
    model_id: str | None = None,
    tools: Sequence[dict] | None = None,
    executors: dict[str, ToolExecutor] | None = None,
    max_tokens: int = 2048,
    temperature: float = 0.3,
    should_abort: AbortCheck | None = None,
    correlation_id: str | None = None,
    endpoint: str = "/v1/chats",
) -> AsyncIterator[dict[str, object]]:
    """Stream an assistant answer, running a generic agentic tool-use loop.

    ``tools`` is the list of Anthropic tool schemas offered to the model;
    ``executors`` maps each tool name → an async executor (the caller pre-
    binds user/scope via closures). On a ``tool_use`` the matching executor
    runs server-side, its ``content`` is fed back to the model, and any
    ``action`` it returns is yielded as a ``{"kind":"action", ...}`` event.

    Yields:
      - ``{"kind":"text","text":str}`` for each token delta.
      - ``{"kind":"action","action":dict}`` when a tool produces a frontend
        action (e.g. play this media envelope).
      - ``{"kind":"stop", ...usage + tool stats...}`` exactly once at the end.
    """
    tools_for_call: list[dict[str, object]] | None = list(tools) if tools else None
    exec_map: dict[str, ToolExecutor] = executors or {}

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_creation: int | None = None
    cache_read: int | None = None
    stop_reason: str | None = None
    tool_iterations = 0
    tool_calls_total = 0
    _t_tool_use_total = 0.0

    # Copy so we never mutate the caller's message list across rounds.
    working_messages: list[dict] = [dict(m) for m in messages]

    while True:
        pending_tool_uses: list[dict] = []
        assistant_content_blocks: list[dict] = []
        iteration_stop_reason: str | None = None

        async for event in stream_claude_response(
            system_prompt=system_prompt,
            messages=list(working_messages),  # type: ignore[arg-type]
            model_id=model_id,
            max_tokens=max_tokens,
            temperature=temperature,
            tools=tools_for_call,
        ):
            # Barge-in: poll between chunks (cheap in-process check).
            if should_abort is not None and await should_abort():
                stop_reason = "client_aborted"
                iteration_stop_reason = "client_aborted"
                break

            kind = event.get("kind")
            if kind == "text":
                yield {"kind": "text", "text": str(event.get("text", ""))}
            elif kind == "tool_use":
                pending_tool_uses.append(event)
                tool_calls_total += 1
                log.info(
                    "answer_engine_tool_use_requested",
                    tool_name=event.get("name"),
                    tool_use_id=event.get("id"),
                    iteration=tool_iterations + 1,
                )
            elif kind == "stop":
                input_tokens = _accum(input_tokens, event.get("input_tokens"))
                output_tokens = _accum(output_tokens, event.get("output_tokens"))
                cache_creation = _accum(
                    cache_creation, event.get("cache_creation_input_tokens")
                )
                cache_read = _accum(
                    cache_read, event.get("cache_read_input_tokens")
                )
                blocks = event.get("assistant_content_blocks", [])
                if isinstance(blocks, list):
                    assistant_content_blocks = blocks  # type: ignore[assignment]
                s = event.get("stop_reason")
                if isinstance(s, str):
                    stop_reason = s
                    iteration_stop_reason = s

        # Exit on: non-tool stop, client abort, no pending tools, or cap hit.
        if (
            iteration_stop_reason != "tool_use"
            or not pending_tool_uses
            or tool_iterations >= MAX_TOOL_USE_ROUNDS
        ):
            if (
                iteration_stop_reason == "tool_use"
                and tool_iterations >= MAX_TOOL_USE_ROUNDS
            ):
                log.warning(
                    "answer_engine_tool_use_cap_hit_ending_turn",
                    cap=MAX_TOOL_USE_ROUNDS,
                    pending_tools=len(pending_tool_uses),
                )
            break

        # Execute the requested tools; build the next turn's messages.
        tool_iterations += 1
        _t = time.monotonic()
        working_messages.append(
            {"role": "assistant", "content": assistant_content_blocks}
        )
        tool_results: list[dict] = []
        for tu in pending_tool_uses:
            tool_use_id = str(tu.get("id", ""))
            tool_name = str(tu.get("name", ""))
            raw_input = tu.get("input", {})
            ri = raw_input if isinstance(raw_input, dict) else {}
            executor = exec_map.get(tool_name)
            if executor is None:
                log.warning("answer_engine_unknown_tool_called", tool_name=tool_name)
                emit_failure(
                    failure_type=FailureType.UNKNOWN_TOOL_CALLED,
                    endpoint=endpoint,
                    correlation_id=correlation_id,
                    detail=f"unknown tool: {tool_name}",
                )
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_use_id,
                        "content": f"Unknown tool: {tool_name}",
                        "is_error": True,
                    }
                )
                continue
            try:
                res = await executor(ri)
            except Exception:
                log.exception("answer_engine_tool_failed", tool_name=tool_name)
                res = {"content": "tool execution failed", "is_error": True, "action": None}
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": str(res.get("content") or ""),
                    "is_error": bool(res.get("is_error")),
                }
            )
            action = res.get("action")
            if action:
                # Side-channel: start playback / other frontend action now,
                # before the model writes its confirmation text.
                yield {"kind": "action", "action": action}
        working_messages.append({"role": "user", "content": tool_results})
        _t_tool_use_total += time.monotonic() - _t

    yield {
        "kind": "stop",
        "stop_reason": stop_reason,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": cache_creation,
        "cache_read_input_tokens": cache_read,
        "tool_iterations": tool_iterations,
        "tool_calls_total": tool_calls_total,
        "t_tool_use_total_ms": int(_t_tool_use_total * 1000),
    }


__all__ = ["stream_answer"]
