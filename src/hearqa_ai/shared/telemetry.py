"""Canonical per-AI-call telemetry (E1).

One structured log event per AI call across the entire service —
the same schema for ``/v1/live-ai/stream``, ``/v1/category-classify``,
``/v1/extract-text``, ``/v1/session-summary``, ``/v1/video-analyze``,
``/v1/embed``, ``/v1/topic-classify``, ``/v1/rag/index``, and
``/v1/rag/search``.

Why a canonical event (vs the existing scattered logs)
=======================================================

Today every endpoint emits 1-3 useful logs (``bedrock_cache_usage``,
``topic_classify_decided``, ``cohere_rerank_complete``, etc.). They
carry slices of the picture. Dashboards joining them have to do N
LEFT JOINs in CloudWatch Logs Insights — fragile, slow, hard to
keep accurate as new endpoints land.

E1 adds ONE event (``ai_call_complete``) emitted at the end of
every AI call with EVERY dimension dashboards need. The existing
intermediate logs STAY — they're useful for debugging individual
problems — but the canonical event is the authoritative source
for aggregate metrics.

Usage — non-streaming endpoint
==============================

::

    async with AICallTelemetry(endpoint="/v1/category-classify") as t:
        t.locale = req.locale
        result = await classify(req.subject)
        t.template = result.category.value
        t.input_tokens = result.input_tokens
        t.output_tokens = result.output_tokens
        t.model_id = result.model_id
        return result

The ``async with`` block captures start + end timestamps and emits
the ``ai_call_complete`` event on exit (normal or exception).

Usage — streaming endpoint with deferred lifecycle
==================================================

The live-AI handler creates the telemetry seed, populates the
request-level fields, then passes it to the SSE generator. The
generator enters the context (which starts the latency clock) and
emits on exit. This pattern preserves correlation_id across the
handler / generator boundary while keeping the latency measurement
scoped to the actual streaming work.

::

    @router.post(...)
    async def handler(req, request):
        telemetry = AICallTelemetry(endpoint="/v1/live-ai/stream")
        telemetry.user_id = user_id
        telemetry.template = req.template.value if req.template else None
        ...
        return StreamingResponse(_generate_sse(req, telemetry, ...))

    async def _generate_sse(req, telemetry, ...):
        async with telemetry:
            # stream chunks; populate t.model_id, t.input_tokens, etc.
            yield ...

If a handler short-circuits before entering the context (e.g.
precheck denial returns an SSE error generator), that generator
also enters ``async with telemetry`` and sets ``error_code`` so
the denial counts as an AI call attempt in dashboards.

Privacy
=======

``user_id`` and ``session_id`` flow through the event verbatim
today — matches the existing per-endpoint logging pattern. A future
privacy-hardening commit can SHA256-hash with a settings salt; the
schema is ready for that swap without changing callers.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Literal, Self

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


def _make_correlation_id() -> str:
    return uuid.uuid4().hex[:16]


@dataclass
class AICallTelemetry:
    """Per-call telemetry accumulator + async context manager.

    Construct with a stable ``endpoint`` (e.g. ``/v1/live-ai/stream``);
    optionally override ``correlation_id`` to thread a parent
    correlation through (cross-service tracing). All other fields
    are populated by the caller as values become known.

    Entering the context with ``async with`` starts the latency
    clock; exiting (normally or via exception) emits the
    ``ai_call_complete`` log event. An uncaught exception inside the
    context sets ``error_code`` from the exception type name; the
    exception still propagates.
    """

    # Identity / correlation. Endpoint is required; correlation_id
    # defaults to a fresh UUID16.
    endpoint: str = ""
    correlation_id: str = field(default_factory=_make_correlation_id)

    # Timing. Filled in by __aenter__ / __aexit__.
    timestamp_start_ms: int = 0
    timestamp_end_ms: int = 0
    latency_ms: int = 0

    # User / session scope (when available).
    user_id: str | None = None
    session_id: str | None = None

    # Request context.
    template: str | None = None
    mode: str | None = None
    sub_type: str | None = None
    locale: str | None = None

    # Model selection (D3). Set by the live-AI router; other
    # endpoints set ``model_id`` directly (no selection logic).
    model_id: str | None = None
    model_selection_reason: str | None = None
    is_complex_route: bool = False

    # Token accounting. Comes from Bedrock for streaming + invoke
    # endpoints; embed endpoint reports input_tokens via Titan's
    # ``inputTextTokenCount``.
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    # Termination.
    stop_reason: str | None = None
    error_code: str | None = None

    # Feature dimensions — which Phase 2 paths fired for this call.
    used_rag: bool = False
    rag_chunk_count: int = 0
    used_rerank: bool = False
    used_summary: bool = False
    summary_version: int = 0

    # Conversation state.
    in_topic: bool = False
    history_size: int = 0
    has_reference_context: bool = False
    has_question_embedding: bool = False

    # Per-endpoint counters. Use ``custom`` for dimensions that don't
    # generalise across endpoints (e.g., embed batch_size, RAG
    # total_chunks_searched).
    custom: dict[str, object] = field(default_factory=dict)

    # Prompt variant (E3 placeholder). When set, joins the canonical
    # event to a specific prompt variant ID for A/B-effectiveness
    # analysis.
    prompt_variant_id: str | None = None

    # ---- async context manager ------------------------------------

    async def __aenter__(self) -> Self:
        self.timestamp_start_ms = int(time.time() * 1000)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: object,
    ) -> Literal[False]:
        # ``Literal[False]`` (not bare ``bool``) so pyright knows the
        # context manager NEVER swallows exceptions. Without this,
        # callers' ``return`` statements inside ``async with`` get
        # flagged as unreachable on the exception branch.
        self.timestamp_end_ms = int(time.time() * 1000)
        self.latency_ms = self.timestamp_end_ms - self.timestamp_start_ms
        if exc is not None and not self.error_code:
            # Use the exception class name. The structured logger
            # already captures the stack trace separately via the
            # caller's exc_info=True; we just want a dimension here.
            self.error_code = type(exc).__name__
        payload = asdict(self)
        log.info("ai_call_complete", **_scrub_defaults(payload))
        return False  # propagate exception


def _scrub_defaults(payload: dict[str, object]) -> dict[str, object]:
    """Strip default-valued fields from the emitted event.

    CloudWatch ingestion costs scale with bytes-per-event; suppressing
    None / 0 / False / "" defaults keeps each event lean (~30-50%
    smaller on the typical case). The five identity/timing fields
    survive regardless because dashboards rely on their presence.
    """
    always_keep = {
        "correlation_id",
        "endpoint",
        "timestamp_start_ms",
        "timestamp_end_ms",
        "latency_ms",
    }
    out: dict[str, object] = {}
    for k, v in payload.items():
        if k in always_keep:
            out[k] = v
            continue
        if v is None or v == "" or v == 0 or v is False:
            continue
        if isinstance(v, dict) and not v:
            # Empty custom dict — drop.
            continue
        out[k] = v
    return out


__all__ = ["AICallTelemetry"]
