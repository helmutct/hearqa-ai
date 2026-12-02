"""Async wrapper around Bedrock ``invoke_model_with_response_stream``.

Yields parsed events from the Anthropic message-stream protocol:

  - ``text``      : a token delta. ``payload["text"]`` is the chunk.
  - ``tool_use``  : a complete tool_use block. Carries the tool name,
                    the Anthropic ``tool_use_id``, and the parsed
                    JSON input the model wants the tool called with.
                    Only emitted when ``tools`` was passed (D7).
  - ``stop``      : terminal event. ``payload["stop_reason"]``,
                    ``payload["input_tokens"]``, ``payload["output_tokens"]``.

Anthropic event types we care about (Bedrock wraps each in
``{"chunk": {"bytes": <utf-8 JSON>}}``):

  - ``message_start``         → carries usage.input_tokens
  - ``content_block_start``   → carries the tool_use header (id, name)
                                when ``content_block.type == "tool_use"``.
                                Ignored for text blocks.
  - ``content_block_delta``   → ``delta.type == "text_delta"`` carries text
                                ``delta.type == "input_json_delta"`` carries
                                a partial JSON-input chunk for tool_use.
  - ``content_block_stop``    → completes a content block. We use this to
                                finalize a tool_use block's input JSON
                                and emit it as a single ``tool_use`` event.
  - ``message_delta``         → carries usage.output_tokens + stop_reason
  - ``message_stop``          → end-of-stream sentinel (we close after)

The client is created lazily and reused across invocations on a warm
Lambda container. aioboto3 owns the connection pool.

D7 — tool_use streaming
=======================

When ``tools`` is provided, the model may emit one or more tool_use
blocks instead of (or alongside) text. Each tool_use block streams as:

  content_block_start with content_block.type == "tool_use"
  content_block_delta x N with delta.type == "input_json_delta"
  content_block_stop

We accumulate the streamed JSON-input deltas in ``_in_progress_blocks``
keyed by content-block index, then emit a single ``{"kind": "tool_use",
"id": ..., "name": ..., "input": <dict>}`` event on the matching
content_block_stop. Caller (live_ai/router.py) executes the tool,
appends an assistant turn + tool_result turn to the messages list,
and re-invokes ``stream_claude_response`` to continue.

Stop_reason will be ``"tool_use"`` when the model paused to invoke a
tool — that's the signal for the caller's tool-execution loop to fire
the tool and re-invoke. Stop_reason ``"end_turn"`` means the model
finished without (or after handling) any tool calls.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import TYPE_CHECKING

import aioboto3

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.shared.gemini_stream import (
    gemini_is_configured,
    stream_gemini_response,
)
from hearqa_ai.shared.quality_events import FailureType, emit_failure

if TYPE_CHECKING:
    # Forward import to avoid a circular dependency at runtime. The TypedDict
    # is only used for type signatures here.
    from hearqa_ai.live_ai.prompt_builder import ClaudeMessage

log = get_logger(__name__)

_session: aioboto3.Session | None = None


def _get_session() -> aioboto3.Session:
    """Process-wide aioboto3 session. Lambda containers reuse on warm starts."""
    global _session
    if _session is None:
        _session = aioboto3.Session(region_name=get_settings().aws_region)
    return _session


# Phase 5: process-wide bedrock-runtime client. Previously the client
# was instantiated per invocation via ``async with session.client(...)``
# which paid the service-model load + endpoint resolution + TLS setup
# on every Bedrock call (~100-200 ms cold-after-idle). By holding the
# client open across Lambda invocations on the same warm container,
# the TLS connection stays in botocore's pool and subsequent invokes
# go straight to ``invoke_model_with_response_stream``.
#
# We deliberately never __aexit__ the context manager — Lambda recycles
# the container, taking the connection with it. The trade-off is the
# kernel TCP socket lives one Lambda lifetime instead of one request
# lifetime, which is the right call here.
_bedrock_client_lock = asyncio.Lock()
_bedrock_client: object | None = None


async def _get_bedrock_client() -> object:
    """Cached bedrock-runtime client. Created lazily on first call and
    reused for the lifetime of the Lambda container."""
    global _bedrock_client
    if _bedrock_client is not None:
        return _bedrock_client
    async with _bedrock_client_lock:
        # Re-check inside the lock — a concurrent first call may have
        # populated the slot while we waited.
        if _bedrock_client is not None:
            return _bedrock_client
        session = _get_session()
        # aioboto3's session.client(...) returns an async context manager.
        # We __aenter__ it to extract the underlying client and intentionally
        # do not __aexit__ — see module comment above.
        cm = session.client("bedrock-runtime")  # type: ignore[reportGeneralTypeIssues]
        _bedrock_client = await cm.__aenter__()
    return _bedrock_client


def _reset_bedrock_client_cache() -> None:
    """Test-only helper. Drops the cached client + session so the next
    invocation re-runs the lazy-init path against a freshly-patched
    ``_get_session``. Production never calls this — the cache is meant
    to live for the Lambda container's lifetime."""
    global _bedrock_client, _session
    _bedrock_client = None
    _session = None


def build_anthropic_payload(
    *,
    system_prompt: str,
    messages: Sequence[ClaudeMessage],
    max_tokens: int = 4096,
    temperature: float = 0.3,
    enable_caching: bool = False,
    tools: Sequence[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Construct the Bedrock-Anthropic request body in Messages-API shape.

    ``messages`` is the role-tagged turn array the Anthropic Messages
    API expects — one entry per prior turn plus the current user turn.
    Pre-B2 we flattened everything into a single user message; the
    Messages-API shape is what Claude is trained on, so multi-turn
    coherence and self-correction work meaningfully better.

    Prompt caching (B3): the system prompt is identical across every
    turn of a session (persona + template prefix + locale hints +
    response guidelines + phase guidance). Wrapping it in a structured
    text block with a ``cache_control: ephemeral`` breakpoint instructs
    Bedrock to cache the prefix for the configured TTL. We pick the
    1-hour TTL (``extended-cache-ttl-2025-04-11`` beta) because HearQA
    sessions run 25-90 minutes — the 1-hour window keeps the cache warm
    across the entire session, paying the 2× write cost once on turn 1
    in exchange for ~10× cheaper reads on every subsequent turn AND a
    meaningful latency reduction on cached input tokens. Quality > cost.
    """
    body: dict[str, object] = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": list(messages),
    }
    if system_prompt and system_prompt.strip():
        if enable_caching:
            # Prompt caching went GA on Bedrock — the prior
            # ``anthropic_beta`` opt-ins (``prompt-caching-2024-07-31`` +
            # ``extended-cache-ttl-2025-04-11``) are now rejected with
            # ``ValidationException: invalid beta flag``. The
            # ``cache_control`` field on a text block in the ``system``
            # array AND the ``ttl: "1h"`` parameter are both first-class
            # GA features now; no header needed. Tests pin the absence
            # of ``anthropic_beta`` so a future regression that
            # re-introduces a stale flag surfaces here, not in prod.
            #
            # CACHING IS OPT-IN PER CALLER, and defaults OFF on the chat path.
            # Measured 2026-09-03 over 24h of production traffic: 86 answers,
            # `cache_read` null on ALL 86 — zero hits. The cause is the usage
            # shape, not the implementation: 79 of 82 distinct chats had a
            # SINGLE answer, and a prefix cache only pays from the second turn.
            # A 1h cache WRITE costs 2x base input, a read 0.1x, so on a
            # one-turn chat caching costs exactly twice as much as not caching
            # (~$0.0071 vs ~$0.0035 for a 3.5k-token prefix on Haiku 4.5).
            # Break-even is around three turns. Leave it on only where a
            # session genuinely reuses one prefix many times.
            body["system"] = [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral", "ttl": "1h"},
                }
            ]
        else:
            body["system"] = system_prompt
    if tools:
        # D7 — Anthropic's tool_use protocol. When the model decides
        # to invoke a tool, it emits a tool_use content block instead
        # of (or alongside) text. The tools array is part of the
        # cached prefix for free under the 1h TTL because Anthropic
        # treats tools + system as one prefix block.
        body["tools"] = list(tools)
    return body


def _is_anthropic_model(model_id: str) -> bool:
    """True for Claude/Anthropic model ids — which speak the Messages-API
    invoke protocol ``build_anthropic_payload`` builds. Non-Anthropic ids
    (Amazon Nova, used as the economy downgrade target) reject that body
    (e.g. ``extraneous key [max_tokens]``) and must go through the
    model-agnostic Converse API instead."""
    m = (model_id or "").lower()
    return "anthropic" in m or "claude" in m


def _to_converse_messages(
    messages: Sequence[ClaudeMessage],
) -> list[dict[str, object]]:
    """Convert Anthropic-shaped turns to the Bedrock Converse message format
    (``{"role", "content":[{"text": ...}]}``), TEXT-ONLY.

    The economy/downgrade path is text-only: image turns never downgrade
    (the router forces the complex vision model for them), and we drop any
    non-text blocks (tool_use / tool_result) for safety. Converse requires
    strictly alternating user/assistant turns starting with user, so we
    drop leading assistant turns and merge consecutive same-role turns.
    """
    flat: list[dict[str, str]] = []
    for m in messages:
        role = m.get("role")  # type: ignore[union-attr]
        if role not in ("user", "assistant"):
            continue
        content = m.get("content")  # type: ignore[union-attr]
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                elif isinstance(block, str):
                    parts.append(block)
            text = "\n".join(p for p in parts if p)
        text = (text or "").strip()
        if not text:
            continue
        flat.append({"role": str(role), "text": text})

    # Drop leading assistant turns (Converse must start with user).
    while flat and flat[0]["role"] != "user":
        flat.pop(0)

    # Merge consecutive same-role turns (Converse requires alternation).
    merged: list[dict[str, object]] = []
    for turn in flat:
        if merged and merged[-1]["role"] == turn["role"]:
            prev = merged[-1]["content"]  # type: ignore[index]
            prev[0]["text"] = str(prev[0]["text"]) + "\n\n" + turn["text"]  # type: ignore[index]
        else:
            merged.append({"role": turn["role"], "content": [{"text": turn["text"]}]})
    return merged


async def _stream_via_converse(
    *,
    system_prompt: str,
    messages: Sequence[ClaudeMessage],
    model_id: str,
    max_tokens: int,
    temperature: float,
) -> AsyncIterator[dict[str, object]]:
    """Stream a NON-Anthropic model (Amazon Nova economy fallback) via the
    model-agnostic Bedrock ``converse_stream`` API, yielding the SAME event
    dicts as :func:`stream_claude_response` so callers are unchanged.

    Text-only, no tools: this is the cost-defense economy path for a
    downgraded heavy user — plain answers on the cheap model, no agentic
    tool calls or prompt caching.
    """
    conv_messages = _to_converse_messages(messages)
    if not conv_messages or conv_messages[-1]["role"] != "user":  # type: ignore[index]
        # Degenerate (no answerable user turn) — emit a clean terminal event.
        yield {
            "kind": "stop", "stop_reason": "end_turn",
            "input_tokens": None, "output_tokens": None,
            "cache_creation_input_tokens": None, "cache_read_input_tokens": None,
            "assistant_content_blocks": [],
        }
        return

    kwargs: dict[str, object] = {
        "modelId": model_id,
        "messages": conv_messages,
        "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
    }
    if system_prompt and system_prompt.strip():
        kwargs["system"] = [{"text": system_prompt}]

    input_tokens: int | None = None
    output_tokens: int | None = None
    stop_reason: str | None = None

    client = await _get_bedrock_client()
    try:
        response = await client.converse_stream(**kwargs)  # type: ignore[reportGeneralTypeIssues]
        async for event in response["stream"]:
            if "contentBlockDelta" in event:
                text = event["contentBlockDelta"].get("delta", {}).get("text", "")
                if text:
                    yield {"kind": "text", "text": text}
            elif "messageStop" in event:
                stop_reason = event["messageStop"].get("stopReason")
            elif "metadata" in event:
                usage = event["metadata"].get("usage", {})
                if "inputTokens" in usage:
                    input_tokens = int(usage["inputTokens"])
                if "outputTokens" in usage:
                    output_tokens = int(usage["outputTokens"])
    except Exception as e:
        log.exception("bedrock_converse_stream_failed", model_id=model_id)
        raise UpstreamUnavailable(f"Bedrock converse stream failed: {e}") from e

    yield {
        "kind": "stop",
        "stop_reason": stop_reason or "end_turn",
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": None,
        "cache_read_input_tokens": None,
        "assistant_content_blocks": [],
    }


def _is_access_denied(e: Exception) -> bool:
    """True for a Bedrock model-access / AWS-Marketplace subscription denial — the
    error raised when the account hasn't opted into a (usually newer) model. We
    degrade to the primary model rather than failing the answer."""
    code = ""
    resp = getattr(e, "response", None)
    if isinstance(resp, dict):
        code = str(resp.get("Error", {}).get("Code", ""))
    blob = f"{code} {e}"
    return "AccessDenied" in blob or "aws-marketplace" in blob


async def stream_claude_response(
    *,
    system_prompt: str,
    messages: Sequence[ClaudeMessage],
    model_id: str | None = None,
    max_tokens: int = 4096,
    temperature: float = 0.3,
    tools: Sequence[dict[str, object]] | None = None,
) -> AsyncIterator[dict[str, object]]:
    """Async generator yielding parsed Bedrock-Anthropic stream events.

    Yields dicts of shape:
      - ``{"kind": "text", "text": <str>}``
      - ``{"kind": "tool_use", "id": <str>, "name": <str>, "input": <dict>}``
        (only when ``tools`` was passed)
      - ``{"kind": "stop", "stop_reason": <str|None>,
            "input_tokens": <int|None>, "output_tokens": <int|None>,
            "cache_creation_input_tokens": <int|None>,
            "cache_read_input_tokens": <int|None>}``

    When ``stop_reason == "tool_use"``, the caller is expected to:
      1. Execute each emitted ``tool_use`` block server-side.
      2. Append an assistant turn whose content is the tool_use
         blocks Claude emitted (verbatim, with the same ``id``).
      3. Append a user turn whose content is a list of tool_result
         blocks keyed by ``tool_use_id``.
      4. Re-invoke ``stream_claude_response`` with the extended
         messages list to continue the conversation.

    The text content streamed between content_block_start and the
    tool_use block (if any) is yielded as ``text`` events — Claude's
    "thinking out loud" before invoking a tool gets to the user
    immediately, preserving the streaming-feel of the response even
    when retrieval rounds intervene.
    """
    settings = get_settings()
    effective_model_id = model_id or settings.bedrock_primary_model_id

    # Non-Anthropic models (the Amazon Nova economy downgrade target) can't
    # accept the Anthropic Messages-API body below — they reject keys like
    # `max_tokens`. Route them through the model-agnostic Converse API so the
    # graceful-degradation path actually answers instead of erroring.
    if not _is_anthropic_model(effective_model_id):
        async for ev in _stream_via_converse(
            system_prompt=system_prompt,
            messages=messages,
            model_id=effective_model_id,
            max_tokens=max_tokens,
            temperature=temperature,
        ):
            yield ev
        return

    payload = build_anthropic_payload(
        system_prompt=system_prompt,
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
        tools=tools,
    )
    body_bytes = json.dumps(payload).encode("utf-8")

    input_tokens: int | None = None
    output_tokens: int | None = None
    stop_reason: str | None = None
    cache_creation_tokens: int | None = None
    cache_read_tokens: int | None = None

    # D7 — tool_use accumulator. Keyed by content-block index (the
    # Anthropic streaming protocol's stable handle for one content
    # block within a message). On content_block_start we record the
    # block's id + name; on content_block_delta(input_json_delta) we
    # append to the in-progress JSON string; on content_block_stop we
    # parse + emit the tool_use event.
    in_progress_tool_blocks: dict[int, dict[str, object]] = {}

    # D7 — assistant-turn reconstruction. Anthropic's Messages-API
    # contract for tool_use is: when feeding the assistant's tool_use
    # turn back as context for the next call, you supply the
    # ``content`` array verbatim — text blocks AND tool_use blocks,
    # in the order they were emitted. We accumulate per-block in
    # ``assistant_blocks`` keyed by index, then sort + flatten on stop.
    # Text deltas land in the same index's accumulator as the
    # block was started at. Without this, the next-turn re-invoke
    # would lose the "thinking out loud" text the model emitted and
    # Claude would lose context about why it called the tool.
    assistant_blocks: dict[int, dict[str, object]] = {}

    client = await _get_bedrock_client()
    # Invoke in its OWN try so a model-ACCESS denial (a newer model the account hasn't
    # opted into in Bedrock, e.g. Sonnet 4.5) degrades to the primary Haiku 4.5 — which
    # is also vision-capable — instead of killing the whole answer. This fires BEFORE any
    # token is yielded, so the retry is clean. Only fall back if we weren't already on primary.
    try:
        response = await client.invoke_model_with_response_stream(  # type: ignore[reportGeneralTypeIssues]
            modelId=effective_model_id,
            body=body_bytes,
            contentType="application/json",
            accept="application/json",
        )
    except Exception as e:
        if _is_access_denied(e) and effective_model_id != settings.bedrock_primary_model_id:
            log.warning(
                "bedrock_access_denied_fallback",
                denied_model=effective_model_id,
                fallback_model=settings.bedrock_primary_model_id,
            )
            async for ev in stream_claude_response(
                system_prompt=system_prompt,
                messages=messages,
                model_id=settings.bedrock_primary_model_id,
                max_tokens=max_tokens,
                temperature=temperature,
                tools=tools,
            ):
                yield ev
            return
        # A BEDROCK OUTAGE USED TO TAKE ADI DOWN ENTIRELY. The only fallback
        # here was Bedrock → Bedrock (the access-denied retry above), so a
        # region failure raised and there was nowhere else to go.
        #
        # This is the LAST resort and it fires only HERE — before any token has
        # been yielded, so the user gets one clean answer from one model. There
        # is deliberately no mid-stream failover: a stream that dies halfway has
        # already put half an answer on screen, and restarting on another model
        # would append a second, differently-worded half.
        # ONE FALLBACK, BOTH PATHS: Vertex Gemini.
        #
        # Groq used to serve the text path while Gemini served images. That
        # split cost a whole second vendor — SDK, API key, message shape, tool
        # schema — for a job the provider already in the product does, and its
        # message converter is what dropped images and produced ~12% empty
        # answers. Gemini reads a screenshot, streams text, and now carries
        # tools through the audited `gemini_tools` key-rename shim, so the
        # split bought nothing.
        #
        # Model id is PROBED, not assumed: on this project every Gemini 3.x id
        # returns 404 NOT_FOUND, so `vertex_fallback_model_id` pins 2.5-flash
        # and carries the note to re-probe before bumping.
        if gemini_is_configured():
            log.warning(
                "bedrock_unavailable_gemini_fallback",
                failed_model=effective_model_id,
                error=str(e)[:200],
                had_tools=bool(tools),
            )
            try:
                async for ev in stream_gemini_response(
                    system_prompt=system_prompt,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    tools=tools,
                ):
                    yield ev
                return
            except Exception as gemini_error:
                # THE FALLBACK ALSO FAILED. Report the ORIGINAL Bedrock error:
                # it is the one that describes the primary path, and surfacing
                # the fallback's error instead would send whoever reads this
                # log chasing the wrong provider.
                log.warning(
                    "gemini_fallback_failed", error=str(gemini_error)[:200]
                )

        log.exception("bedrock_invoke_failed", model_id=effective_model_id)
        raise UpstreamUnavailable(f"Bedrock stream failed: {e}") from e

    try:
        async for event in response["body"]:
            chunk = event.get("chunk", {})
            raw = chunk.get("bytes")
            if not raw:
                continue
            try:
                parsed = json.loads(
                    raw.decode("utf-8") if isinstance(raw, bytes) else raw
                )
            except json.JSONDecodeError:
                log.warning("bedrock_stream_unparseable_chunk", chunk_len=len(raw))
                continue

            event_type = parsed.get("type")

            if event_type == "message_start":
                usage = parsed.get("message", {}).get("usage", {})
                if "input_tokens" in usage:
                    input_tokens = int(usage["input_tokens"])
                if "cache_creation_input_tokens" in usage:
                    cache_creation_tokens = int(usage["cache_creation_input_tokens"])
                if "cache_read_input_tokens" in usage:
                    cache_read_tokens = int(usage["cache_read_input_tokens"])

            elif event_type == "content_block_start":
                # D7 — track block type at start for both text and
                # tool_use blocks. Text blocks accumulate their
                # deltas into ``assistant_blocks[idx]["text"]`` so
                # the assistant turn can be reconstructed verbatim
                # for the next-turn re-invoke; tool_use blocks
                # additionally accumulate their input JSON.
                cb = parsed.get("content_block", {})
                idx = parsed.get("index")
                if isinstance(idx, int):
                    if cb.get("type") == "tool_use":
                        in_progress_tool_blocks[idx] = {
                            "id": cb.get("id", ""),
                            "name": cb.get("name", ""),
                            "input_json": "",
                        }
                        assistant_blocks[idx] = {
                            "type": "tool_use",
                            "id": cb.get("id", ""),
                            "name": cb.get("name", ""),
                        }
                    elif cb.get("type") == "text":
                        assistant_blocks[idx] = {"type": "text", "text": ""}

            elif event_type == "content_block_delta":
                delta = parsed.get("delta", {})
                delta_type = delta.get("type")
                idx = parsed.get("index")
                if delta_type == "text_delta":
                    text = delta.get("text", "")
                    if text:
                        yield {"kind": "text", "text": text}
                        # Accumulate into the assistant-block
                        # reconstruction so the next-turn re-invoke
                        # can replay the assistant's text verbatim.
                        if isinstance(idx, int) and idx in assistant_blocks:
                            cur = assistant_blocks[idx].get("text", "")
                            assistant_blocks[idx]["text"] = str(cur) + text
                elif delta_type == "input_json_delta":
                    # D7 — partial JSON of a tool_use block's input.
                    # Anthropic streams the JSON char-by-char (or
                    # in small chunks); we accumulate and parse on
                    # content_block_stop.
                    partial = delta.get("partial_json", "")
                    if isinstance(idx, int) and idx in in_progress_tool_blocks:
                        in_progress_tool_blocks[idx]["input_json"] = (
                            str(in_progress_tool_blocks[idx]["input_json"])
                            + str(partial)
                        )

            elif event_type == "content_block_stop":
                # D7 — finalize an in-progress tool_use block.
                idx = parsed.get("index")
                if isinstance(idx, int) and idx in in_progress_tool_blocks:
                    block = in_progress_tool_blocks.pop(idx)
                    try:
                        parsed_input = json.loads(
                            block["input_json"]  # type: ignore[arg-type]
                            or "{}"
                        )
                    except json.JSONDecodeError:
                        log.warning(
                            "bedrock_stream_tool_input_unparseable",
                            tool_name=block.get("name"),
                            raw_input_chars=len(str(block.get("input_json", ""))),
                        )
                        emit_failure(
                            failure_type=FailureType.TOOL_INPUT_UNPARSEABLE,
                            endpoint="/v1/live-ai/stream",
                            correlation_id=None,
                            detail=f"tool={block.get('name')}",
                        )
                        parsed_input = {}
                    yield {
                        "kind": "tool_use",
                        "id": block.get("id", ""),
                        "name": block.get("name", ""),
                        "input": parsed_input,
                    }
                    # Pin the parsed input onto the assistant-block
                    # reconstruction so the next-turn re-invoke
                    # carries the verbatim tool_use payload.
                    if idx in assistant_blocks:
                        assistant_blocks[idx]["input"] = parsed_input

            elif event_type == "message_delta":
                delta = parsed.get("delta", {})
                if "stop_reason" in delta:
                    stop_reason = delta["stop_reason"]
                usage = parsed.get("usage", {})
                if "output_tokens" in usage:
                    output_tokens = int(usage["output_tokens"])

            elif event_type == "message_stop":
                # Anthropic's terminal event. Done collecting.
                break
            # Other event types (ping) — ignore.

    except Exception as e:
        log.exception("bedrock_stream_failed", model_id=effective_model_id)
        raise UpstreamUnavailable(f"Bedrock stream failed: {e}") from e

    # Log cache effectiveness so we can audit the hit-rate in production.
    # cache_read_tokens > 0 = we got the cheap read price; > 0 with
    # cache_creation_tokens > 0 = first turn that primed the cache.
    if cache_creation_tokens is not None or cache_read_tokens is not None:
        log.info(
            "bedrock_cache_usage",
            model_id=effective_model_id,
            cache_creation_tokens=cache_creation_tokens,
            cache_read_tokens=cache_read_tokens,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    # D7 — emit the reconstructed assistant content in index order so
    # the caller (live_ai/router.py:_generate_sse_inner) can replay
    # this turn to the next Bedrock invocation when continuing after
    # tool_use. Empty when no blocks were emitted (degenerate case).
    sorted_blocks: list[dict[str, object]] = [
        assistant_blocks[i] for i in sorted(assistant_blocks.keys())
    ]

    yield {
        "kind": "stop",
        "stop_reason": stop_reason,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": cache_creation_tokens,
        "cache_read_input_tokens": cache_read_tokens,
        "assistant_content_blocks": sorted_blocks,
    }
