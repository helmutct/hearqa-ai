"""Stream an answer from Gemini, in the SAME event shape Bedrock yields.

WHY THIS EXISTS
---------------
When Bedrock refuses an image turn, the fallback has to be able to SEE the
image. Groq could not: of the 14 models on that account only two decode
pictures, and the usable one answered 2 of 12 calls — every refusal taking a
full 30 seconds to arrive. A dropped image left the user with no answer at all.

Gemini was already in the product for video analysis, through this same client
and the same ``Part.from_bytes`` call. Measured on the image path: 8 of 8
answers, 1.19s average, and it reads code out of a screenshot correctly. It is
the fallback the image path should have had from the start.

Kinds emitted: ``text``, ``tool_use``, and exactly one terminal ``stop`` — the
contract ``stream_claude_response`` and ``stream_groq_response`` already share.

TOOL USE IS BRIDGED, and the shim was already written. ``shared/gemini_tools``
renames one key (``input_schema`` -> ``parameters``) and nothing else, because
the executors in ``home/chat_tools`` are provider-neutral ``dict -> dict``. So
carrying tools here costs a translation, not a second registry — and without it
a Bedrock outage silently downgrades every tool-bearing turn to a plain
sentence, which is how "play the news" stops playing anything.

This module now serves BOTH fallback paths, image and text. Groq was the text
fallback and is retired: it required a whole second vendor's SDK, key, and
message shape for a job the provider already in the product does, and its
message converter is what dropped images in the first place.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


def gemini_is_configured() -> bool:
    """True when Vertex has a project to talk to.

    Mirrors ``groq_is_configured``: the caller checks before falling back, so
    an unconfigured environment degrades to the next option instead of raising
    from inside the stream.
    """
    return bool(get_settings().google_project_id)


def _to_gemini_contents(
    system_prompt: str, messages: list[dict[str, Any]]
) -> tuple[str, list[Any]]:
    """Anthropic message blocks → Gemini ``Content`` list.

    Two shape differences that matter:

    * Gemini takes the system prompt as its own parameter, not as a message,
      so it is returned separately rather than pushed into the turn list.
    * The assistant role is called ``model``.

    Images are carried through as inline bytes — the whole reason this module
    exists — using the same ``Part.from_bytes`` call the video path uses.
    """
    from google.genai.types import Content, Part

    contents: list[Content] = []
    for message in messages:
        role = "model" if message.get("role") == "assistant" else "user"
        content = message.get("content")
        parts: list[Part] = []

        if isinstance(content, str):
            if content.strip():
                parts.append(Part.from_text(text=content))
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "text" and str(block.get("text") or "").strip():
                    parts.append(Part.from_text(text=str(block["text"])))
                elif kind == "image":
                    src = block.get("source") or {}
                    data = src.get("data")
                    if not data:
                        continue
                    import base64

                    try:
                        raw = base64.b64decode(data)
                    except Exception:
                        # A malformed attachment must not take the whole turn
                        # down — the text still carries the question.
                        log.warning("gemini_image_decode_failed")
                        continue
                    parts.append(
                        Part.from_bytes(
                            data=raw,
                            mime_type=src.get("media_type") or "image/jpeg",
                        )
                    )
                elif kind == "tool_use":
                    # A previous assistant turn's call. Gemini rejects a
                    # function_response that does not follow its function_call,
                    # so replaying the history without this makes a multi-round
                    # tool conversation 400 on the SECOND round only.
                    parts.append(
                        Part.from_function_call(
                            name=str(block.get("name") or "unknown"),
                            args=block.get("input")
                            if isinstance(block.get("input"), dict)
                            else {},
                        )
                    )
                elif kind == "tool_result":
                    inner = block.get("content")
                    name = str(block.get("name") or "unknown")
                    # Gemini wants the result as a structured function_response
                    # paired to the call above, not as loose text.
                    parts.append(
                        Part.from_function_response(
                            name=name, response={"result": str(inner)}
                        )
                    )

        if parts:
            contents.append(Content(role=role, parts=parts))

    return system_prompt, contents


async def stream_gemini_response(
    *,
    system_prompt: str,
    messages: list[dict[str, Any]],
    model_id: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.2,
    tools: list[dict[str, Any]] | None = None,
) -> AsyncIterator[dict[str, object]]:
    """Yield the same event dicts ``stream_claude_response`` yields."""
    from google.genai.types import GenerateContentConfig, ThinkingConfig

    from hearqa_ai.shared.gemini_tools import to_gemini_tools
    from hearqa_ai.video.vertex_client import get_vertex_client

    settings = get_settings()
    # The fallback runs in its OWN region. Model availability is per-region:
    # every 3.x Flash id answers on `global` and 404s on us-central1, so
    # pinning the model without the region would break the fallback outright.
    client = get_vertex_client(settings.vertex_fallback_location or None)
    model = model_id or settings.vertex_fallback_model_id

    system, contents = _to_gemini_contents(system_prompt, messages)
    if not contents:
        # Nothing to answer. Saying so beats streaming an empty response the
        # user cannot tell from a hang — the exact failure this path was built
        # to remove.
        raise ValueError("Gemini fallback received no user content")

    config = GenerateContentConfig(
        temperature=temperature,
        max_output_tokens=max_tokens,
        system_instruction=system or None,
        # `to_gemini_tools` is the audited key-rename shim; passing None when
        # the caller sent no tools keeps the plain-answer path byte-identical.
        tools=to_gemini_tools(tools) if tools else None,
        # GEMINI 2.5 THINKS BEFORE ANSWERING, and those tokens count against
        # max_output_tokens. Measured: a 20-token budget was spent entirely on
        # 17 thinking tokens, so `finish_reason` came back MAX_TOKENS with an
        # EMPTY answer — indistinguishable from a broken model. The user never
        # sees the reasoning here, so it is pure latency and pure risk.
        thinking_config=ThinkingConfig(thinking_budget=0),
    )

    text_seen = False
    tool_calls_seen = 0
    try:
        # The SDK's streaming call is synchronous; run it off the event loop so
        # a slow first token cannot block every other request in this worker.
        stream = await asyncio.to_thread(
            client.models.generate_content_stream,
            model=model,
            contents=contents,
            config=config,
        )
        for chunk in stream:
            piece = getattr(chunk, "text", None)
            if piece:
                text_seen = True
                yield {"kind": "text", "text": piece}

            # Gemini delivers a function call as a COMPLETE part, not as the
            # incremental JSON fragments Anthropic streams — so there is no
            # accumulator here. Callers branch on the Anthropic spelling
            # (`tool_use`), which is why the name is translated rather than
            # passed through as `function_call`.
            for part in _parts_of(chunk):
                call = getattr(part, "function_call", None)
                if not call or not getattr(call, "name", None):
                    continue
                tool_calls_seen += 1
                raw_args = getattr(call, "args", None)
                yield {
                    "kind": "tool_use",
                    # Gemini issues no call id. The executor only needs a value
                    # that is unique within the turn to pair the result back.
                    "id": getattr(call, "id", None) or f"gemini-{tool_calls_seen}",
                    "name": call.name,
                    "input": dict(raw_args) if isinstance(raw_args, dict) else {},
                }
    except Exception:
        log.exception("gemini_stream_failed", model_id=model)
        raise

    if not text_seen and not tool_calls_seen:
        log.warning("gemini_stream_empty", model_id=model)

    yield {
        "kind": "stop",
        # A turn that asked for a tool must SAY so, or the caller treats the
        # empty answer as the final one and the tool never runs.
        "stop_reason": "tool_use" if tool_calls_seen else "end_turn",
        "input_tokens": None,
        "output_tokens": None,
        "cache_creation_input_tokens": None,
        "cache_read_input_tokens": None,
    }


def _parts_of(chunk: Any) -> list[Any]:
    """Every part of the first candidate, or nothing.

    Defensive because a streamed chunk legitimately arrives with no candidate
    at all (a safety-blocked or purely metadata chunk), and reaching into
    ``.candidates[0]`` unguarded turns that into an IndexError mid-stream.
    """
    candidates = getattr(chunk, "candidates", None) or []
    if not candidates:
        return []
    content = getattr(candidates[0], "content", None)
    return list(getattr(content, "parts", None) or [])
