"""The tool loop, for the model that can hear.

WHAT THIS IS FOR
================
`chats/router.py` runs a tool loop on Claude via Bedrock. It is the spine of the
product — 14 tools spanning media, IPTV and the user's documents — and it cannot
accept audio, because Claude on Bedrock cannot.

So the music app, whose input IS audio, was cut off from all of it. Its
`/v1/voice/understand` path returns a fixed six-verb transport vocabulary, and
anything outside it falls through to a music search: asking that app "what does
my contract say?" searches YouTube for the words. Measured, see
`hearqa-music/src/lib/voice/useAmbient.ts`.

This module closes that gap by running the SAME executors against Gemini, which
is audio-native. Nothing here re-implements a tool.

WHAT IS DELIBERATELY SHARED WITH THE BEDROCK PATH
=================================================
  * the executors      — `home/chat_tools.py`, plain `dict -> dict`, no vendor
                         types (that is why this was cheap)
  * the round cap      — `MAX_TOOL_USE_ROUNDS`, imported not redefined, so the
                         two paths cannot disagree about how long a chain may be
  * the tool schemas   — via `gemini_tools.to_gemini_tools`, a key rename;
                         `test_gemini_tools.py` asserts both vendors expose an
                         identical set of names

The one thing NOT shared is the transport: Bedrock streams, this returns whole.
A voice turn is answered by an action envelope and a short line of speech, so
there is nothing to stream to — and a streaming loop would add failure modes
(partial tool args, mid-stream aborts) for no user-visible gain.

WHY NOT REPLACE THE SIX-VERB FAST PATH
======================================
`voice/agent.py` is measured and tuned — its comments record that Flash-Lite
INVENTED an artist from audio containing none, and that a four-line field
description turned "Caetano Veloso" into "Kaitano Veloso". "Next track" through
a tool loop would be slower and no better. This runs only when the ask is
OUTSIDE that vocabulary, so the common path is untouched.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable

from google.genai import types

from hearqa_ai.config import get_settings
from hearqa_ai.live_ai.tools import MAX_TOOL_USE_ROUNDS
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.gemini_tools import to_gemini_tools
from hearqa_ai.shared.web_search import (
    WEB_SEARCH_TOOL,
    WEB_SEARCH_TOOL_NAME,
    execute_web_search,
)
from hearqa_ai.video.vertex_client import get_vertex_client

log = get_logger(__name__)

# One executor: takes the model's raw arguments, returns the shared
# `{content, is_error, action}` envelope. Identical to what the Bedrock path
# holds — the type is spelled out here so a future refactor of one side breaks
# loudly rather than drifting.
Executor = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class ToolTurn:
    """What one turn produced: the reply, and any actions the client must run.

    `actions` is a LIST because a single ask can legitimately drive more than one
    (search the web, then play what it found). The Bedrock path returns these as
    SSE frames; here they are collected, because the caller is a request/response
    voice turn rather than a stream.
    """

    __slots__ = ("text", "actions", "tool_names", "rounds", "latency_ms")

    def __init__(self) -> None:
        self.text: str = ""
        self.actions: list[dict[str, Any]] = []
        self.tool_names: list[str] = []
        self.rounds: int = 0
        self.latency_ms: int = 0


def _parts_of(response: Any) -> list[Any]:
    """Every part of the first candidate, or nothing.

    Defensive because a blocked or empty response has `candidates == []` and
    indexing it raises — which would turn a content filter into a 500.
    """
    try:
        return list(response.candidates[0].content.parts or [])
    except (AttributeError, IndexError, TypeError):
        return []


async def run_tool_turn(
    *,
    prompt: str,
    executors: dict[str, Executor],
    tool_schemas: list[dict[str, Any]],
    audio: bytes | None = None,
    audio_media_type: str = "audio/wav",
    system_instruction: str | None = None,
    allow_web_search: bool = False,
    model_id: str | None = None,
) -> ToolTurn:
    """Answer one ask, calling tools as needed.

    `audio` is optional so the same loop serves a typed ask and a spoken one —
    the whole point being that a capability should not depend on which one the
    user chose.

    Bounded by `MAX_TOOL_USE_ROUNDS`, the SAME constant the Bedrock loop uses.
    An unbounded loop is a model deciding how much of someone's quota to spend.
    """
    settings = get_settings()
    client = get_vertex_client()
    model = model_id or settings.vertex_voice_model_id

    # WEB SEARCH IS A TOOL IN THE REGISTRY, NOT A FLAG ON THE REQUEST. Vertex
    # rejects grounding alongside function declarations (400 INVALID_ARGUMENT,
    # "Multiple tools are supported only when they are all search tools"), and
    # the shape that returns 200 is silently ungrounded. `web_search` wraps its
    # own grounded call — see `shared/web_search.py`.
    schemas = list(tool_schemas)
    executors = dict(executors)
    if allow_web_search:
        schemas.append(WEB_SEARCH_TOOL)
        executors.setdefault(WEB_SEARCH_TOOL_NAME, execute_web_search)

    tools = to_gemini_tools(schemas)

    parts: list[Any] = []
    if audio:
        parts.append(types.Part.from_bytes(data=audio, mime_type=audio_media_type))
    parts.append(types.Part.from_text(text=prompt))
    # Gemini requires an explicit role; omitting it returns 400 — learned on the
    # video path and repeated in `voice/agent.py`.
    history: list[Any] = [types.Content(role="user", parts=parts)]

    config = types.GenerateContentConfig(
        temperature=0.0,
        tools=tools,
        system_instruction=system_instruction or None,
    )

    turn = ToolTurn()
    started = time.monotonic()

    for _ in range(MAX_TOOL_USE_ROUNDS):
        turn.rounds += 1
        try:
            # google-genai 2.x is synchronous; keep it off the event loop.
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=model,
                contents=history,
                config=config,
            )
        except Exception as exc:
            # DEGRADE, DO NOT RAISE. A voice turn that fails should say it did
            # not understand, not 500 — the caller has no way to retry a spoken
            # sentence that has already ended.
            log.warning("gemini_tool_turn_failed", error=f"{type(exc).__name__}")
            turn.latency_ms = int((time.monotonic() - started) * 1000)
            return turn

        calls = [p.function_call for p in _parts_of(response) if getattr(p, "function_call", None)]
        text = (getattr(response, "text", "") or "").strip()
        if text:
            turn.text = text

        if not calls:
            break

        # Keep the model's own turn in history before answering it — Gemini
        # rejects a function_response that does not follow its function_call.
        try:
            history.append(response.candidates[0].content)
        except (AttributeError, IndexError):
            break

        results: list[Any] = []
        for call in calls:
            name = str(getattr(call, "name", "") or "")
            args = dict(getattr(call, "args", None) or {})
            executor = executors.get(name)
            if executor is None:
                # A model naming a tool we did not offer is a prompt/registry
                # mismatch. Tell it so it can recover within the round budget,
                # rather than silently dropping the call.
                payload = {"error": "unknown_tool", "tool": name}
                results.append(
                    types.Part.from_function_response(name=name or "unknown", response=payload)
                )
                continue

            turn.tool_names.append(name)
            try:
                out = await executor(args)
            except Exception as exc:
                # ONE BAD TOOL MUST NOT END THE TURN. The others may still
                # answer, and the model can say what failed.
                log.warning("gemini_tool_failed", tool=name, error=f"{type(exc).__name__}")
                out = {"content": json.dumps({"error": "tool_failed"}), "is_error": True}

            action = out.get("action")
            if action:
                turn.actions.append(action)  # type: ignore[arg-type]
            results.append(
                types.Part.from_function_response(
                    name=name,
                    response={"result": out.get("content", "")},
                )
            )

        history.append(types.Content(role="user", parts=results))

    turn.latency_ms = int((time.monotonic() - started) * 1000)
    log.info(
        "gemini_tool_turn",
        rounds=turn.rounds,
        tools=",".join(turn.tool_names)[:80],
        actions=len(turn.actions),
        latency_ms=turn.latency_ms,
    )
    return turn
