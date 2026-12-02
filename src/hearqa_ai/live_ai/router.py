"""POST /v1/live-ai/stream — SSE stream of Claude tokens.

Wire format: ``text/event-stream``. Each event is a single ``data:`` line
carrying a JSON envelope from ``schemas.py``:

  data: {"kind": "delta", "text": "Hello"}

  data: {"kind": "delta", "text": " world"}

  data: {"kind": "metadata", "topic_shifted": false, "input_tokens": 123, "output_tokens": 45, "stop_reason": "end_turn"}

The browser reads with a ``ReadableStream`` reader (NOT EventSource — we
need to send the body over POST, which EventSource cannot). On any
error mid-stream the server emits a final ``{"kind": "error", ...}``
envelope and closes.

Topic-mode handling: tokens stream through verbatim; the final
``metadata`` event carries ``topic_shifted`` derived from the full
buffered response via ``parse_topic_marker``. The frontend has a
mirror scrub on render so the marker never reaches the UI even if
this server-side detection misses an edge case.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse

from hearqa_ai.category.agent import classify_subject
from hearqa_ai.embed.agent import embed_one
from hearqa_ai.embed.schemas import DEFAULT_DIMENSIONS
from hearqa_ai.live_ai.bedrock_stream import stream_claude_response
from hearqa_ai.live_ai.model_selector import select_model
from hearqa_ai.live_ai.multi_sample import (
    run_multi_sample,
    should_use_multi_sample,
)
from hearqa_ai.live_ai.pre_filter import fail_open_decision, gate_decide
from hearqa_ai.live_ai.prompt_builder import build_split_prompt
from hearqa_ai.live_ai.schemas import (
    GateAction,
    GateDecision,
    LiveAiRequest,
    SseDelta,
    SseError,
    SseGateSkip,
    SseGateWait,
    SseMetadata,
)
from hearqa_ai.live_ai.tools import (
    MAX_TOOL_USE_ROUNDS,
    SEARCH_USER_DOCS_TOOL,
    SEARCH_USER_DOCS_TOOL_NAME,
    execute_search_user_docs,
)
from hearqa_ai.live_ai.variants import resolve_variant
from hearqa_ai.logging_config import get_logger
from hearqa_ai.memory.service import (
    load_summary_for_prompt,
    maybe_trigger_summary_update,
)
from hearqa_ai.rag.service import RAG_MIN_SCORE, search_chunks
from hearqa_ai.shared.auth import AuthError, Permission, has_permission, validate_jwt
from hearqa_ai.shared.circuit_breaker import (
    bedrock_circuit_breaker,
    is_bedrock_5xx,
)
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.errors import HearqaAiError, UpstreamUnavailable
from hearqa_ai.shared.pii_scrubber import scrub as scrub_pii
from hearqa_ai.shared.precheck import (
    PrecheckDenied,
    PrecheckUpstreamError,
    cached_ai_precheck,
)
from hearqa_ai.shared.quality_events import FailureType, emit_failure
from hearqa_ai.shared.telemetry import AICallTelemetry

log = get_logger(__name__)

router = APIRouter(prefix="/v1", tags=["live-ai"])


def _sse_line(
    model: SseDelta | SseMetadata | SseError | SseGateSkip | SseGateWait,
) -> bytes:
    """Encode one Pydantic envelope as a single SSE event line."""
    return f"data: {model.model_dump_json()}\n\n".encode()


async def _load_summary_for_gate(
    user_id: str | None,
    session_id: str | None,
    *,
    excerpt_chars: int,
) -> tuple[str | None, str | None]:
    """PR 10 + PR 19 — fetch the rolling summary excerpt and the
    first ~80 chars of the speaker fingerprint for the Tier 1 gate.

    Returns ``(summary_excerpt, fingerprint_excerpt)``. Either may be
    None when the row is absent / DDB fails / the field hasn't
    populated yet (early turns). The in-process summary cache means a
    follow-up Tier 2 call within the TTL window pays zero DDB cost.
    """
    if not user_id or not session_id:
        return None, None
    try:
        summary = await load_summary_for_prompt(
            user_id, session_id, excerpt_chars=excerpt_chars,
        )
    except Exception:
        return None, None
    if summary is None:
        return None, None
    summary_excerpt = summary.summary_text or None
    # PR 19 — flatten the fingerprint bullets into a single ~80-char
    # excerpt for the gate. The bullets are short by construction
    # (capped at 80 chars by the summariser); we join with "; " and
    # truncate to keep the gate's prompt budget tight.
    fingerprint_excerpt: str | None = None
    if summary.speaker_fingerprint:
        joined = "; ".join(b for b in summary.speaker_fingerprint if b)
        if joined:
            fingerprint_excerpt = joined[:80]
    return summary_excerpt, fingerprint_excerpt


async def _load_summary_excerpt(
    user_id: str | None,
    session_id: str | None,
    *,
    excerpt_chars: int,
) -> str | None:
    """Legacy single-value helper kept for ``_generate_sse`` callers
    that don't yet consume the fingerprint. New code should call
    ``_load_summary_for_gate`` directly."""
    if not user_id or not session_id:
        return None
    try:
        summary = await load_summary_for_prompt(
            user_id, session_id, excerpt_chars=excerpt_chars,
        )
    except Exception:
        return None
    if summary is None:
        return None
    return summary.summary_text


def _last_assistant_excerpt(req: LiveAiRequest, max_chars: int = 200) -> str | None:
    """PR 10 — return the first ``max_chars`` of the most recent
    assistant message in conversation_history, for the Tier 1 gate's
    echo-of-prior-answer duplicate check. None when the conversation
    has no assistant turns yet (first user message of the session)."""
    for msg in reversed(req.conversation_history):
        if msg.role == "assistant" and msg.content:
            return msg.content[:max_chars]
    return None


# Live-AI RAG defaults. ``top_k=8`` is the plan's "5-8 chunks as
# reference_context" target — the upper end maximises recall, with
# the per-chunk content-length cap on the live-AI's reference_context
# (20K chars) keeping the prompt budget intact even at top_k=8.
_LIVE_AI_RAG_TOP_K = 8


def _accum_int(running: int | None, incoming: object) -> int | None:
    """Sum incoming int across multiple Bedrock iterations (D7).

    Used to total ``input_tokens`` / ``output_tokens`` /
    ``cache_creation_input_tokens`` / ``cache_read_input_tokens``
    across all tool-use round-trips so the final SSE metadata
    envelope + telemetry event report the COMPLETE cost of the user-
    visible turn, not just the last sub-call's slice.
    """
    if not isinstance(incoming, int):
        return running
    if running is None:
        return incoming
    return running + incoming


async def _resolve_rag_reference_context(
    *,
    user_id: str,
    question: str,
    doc_ids: list[str],
) -> str | None:
    """Try hybrid retrieval first; fall back to vector-only on
    reranker errors so a Cohere outage / unconfigured key doesn't
    silently kill the user's live-AI fire.

    Returns concatenated chunk content as the new reference_context,
    or None if retrieval found nothing AND no fallback path
    produced content. Failures are logged but never raise — the
    caller proceeds with the existing reference_context.

    NOTE: this is the ONE place we silently fall back. The RAG
    service itself fails loud (B5 lesson). The live-AI router
    treats RAG-degradation as recoverable because the alternative
    (failing the whole AI fire because the reranker is down) is
    strictly worse for the user than producing a slightly less
    well-ranked answer.
    """
    rag_result = None
    try:
        rag_result = await search_chunks(
            user_id=user_id,
            query=question,
            doc_ids=doc_ids,
            top_k=_LIVE_AI_RAG_TOP_K,
            min_score=RAG_MIN_SCORE,
            rerank=True,
        )
    except UpstreamUnavailable:
        log.warning(
            "live_ai_rag_rerank_unavailable_retrying_vector_only",
            exc_info=True,
        )
        try:
            rag_result = await search_chunks(
                user_id=user_id,
                query=question,
                doc_ids=doc_ids,
                top_k=_LIVE_AI_RAG_TOP_K,
                min_score=RAG_MIN_SCORE,
                rerank=False,
            )
        except Exception:
            log.warning(
                "live_ai_rag_vector_also_failed_proceeding_without_rag",
                exc_info=True,
            )
            emit_failure(
                failure_type=FailureType.RAG_UPFRONT_FAILED,
                endpoint="/v1/live-ai/stream",
                correlation_id=None,
                detail="rerank+vector both failed",
            )
            return None
    except Exception:
        log.warning(
            "live_ai_rag_unexpected_error_proceeding_without_rag",
            exc_info=True,
        )
        emit_failure(
            failure_type=FailureType.RAG_UPFRONT_FAILED,
            endpoint="/v1/live-ai/stream",
            correlation_id=None,
            detail="unexpected error",
        )
        return None

    if not rag_result or not rag_result.get("chunks"):
        return None

    chunks = rag_result["chunks"]  # type: ignore[assignment]
    assert isinstance(chunks, list)
    contexts = [str(c["content"]) for c in chunks]
    joined = "\n\n".join(contexts)
    log.info(
        "live_ai_rag_context_populated",
        chunk_count=len(contexts),
        char_count=len(joined),
    )
    return joined


async def _generate_sse(
    req: LiveAiRequest,
    request: Request | None = None,
    user_id: str | None = None,
    session_id: str | None = None,
    telemetry: AICallTelemetry | None = None,
) -> AsyncIterator[bytes]:
    """Run Bedrock and emit SSE-framed chunks. All exceptions are caught
    here so the client always sees a clean terminal event (error or
    metadata) rather than a half-finished stream.

    Barge-in (Section C1): when ``request`` is supplied, we poll
    ``request.is_disconnected()`` between each yielded Bedrock chunk. On
    detected disconnect, we stop reading the Bedrock iterator, mark
    ``stop_reason='client_aborted'``, and emit the final ``metadata``
    envelope. Bedrock keeps generating for the rest of the invocation
    window (no SDK abort exists), but the iterator close means no further
    tokens cost CPU on our side, and the next fire can start immediately.

    E1: ``telemetry`` carries the AICallTelemetry seed from the
    handler. Generators that don't get a seed (legacy callers + unit
    tests bypassing the handler) construct a fresh one so the
    canonical ``ai_call_complete`` event still fires.
    """
    if telemetry is None:
        telemetry = AICallTelemetry(endpoint="/v1/live-ai/stream")
        telemetry.user_id = user_id
        telemetry.session_id = session_id
        telemetry.template = req.template.value if req.template else None
        telemetry.mode = req.mode.value if req.mode else None
        telemetry.sub_type = (
            req.practice_sub_type.value if req.practice_sub_type else None
        )
        telemetry.locale = req.locale
        telemetry.in_topic = req.in_topic
        telemetry.history_size = len(req.conversation_history)
        telemetry.has_reference_context = bool(
            req.reference_context and req.reference_context.strip()
        )
        telemetry.has_question_embedding = req.question_embedding is not None

    async with telemetry as t:
        async for chunk in _generate_sse_inner(
            req, request, user_id, session_id, t,
        ):
            yield chunk


async def _emit_multi_sample(
    *,
    req: LiveAiRequest,
    t: AICallTelemetry,
    system_prompt: str,
    messages: list[dict[str, object]],
    model_id: str,
    request: Request | None,
) -> AsyncIterator[bytes]:
    """D1 path. Fire MULTI_SAMPLE_COUNT parallel Bedrock calls,
    centroid-pick the chosen response, emit it as a single SSE
    delta + metadata. Preserves the same SSE wire shape as the
    streaming path so the frontend's consumer code doesn't fork —
    the only frontend-visible difference is the new
    multi_sample_count + multi_sample_confidence fields on the
    metadata envelope (rendered as a confidence chip)."""
    _t_ms_start = time.monotonic()
    try:
        result = await run_multi_sample(
            system_prompt=system_prompt,
            messages=messages,  # type: ignore[arg-type]
            model_id=model_id,
        )
    except HearqaAiError as e:
        t.error_code = e.error_code
        t.custom["multi_sample"] = "all_failed"
        yield _sse_line(SseError(error_code=e.error_code, message=str(e)))
        return
    except Exception as e:
        log.exception("multi_sample_unhandled")
        wrapped = UpstreamUnavailable(f"Live AI multi-sample failed: {e}")
        t.error_code = wrapped.error_code
        yield _sse_line(
            SseError(
                error_code=wrapped.error_code,
                message=wrapped.user_message,
            )
        )
        return

    # Telemetry — surface D1 dimensions so dashboards can answer:
    #  * What fraction of high-stakes calls fired D1?
    #  * What's the mean confidence on cert vs exam vs practice/exam?
    #  * What's the sample-success rate (sample_count_succeeded / 3)?
    t.input_tokens = result.input_tokens
    t.output_tokens = result.output_tokens
    t.cache_creation_input_tokens = result.cache_creation_input_tokens
    t.cache_read_input_tokens = result.cache_read_input_tokens
    t.stop_reason = result.stop_reason
    t.custom["multi_sample"] = "on"
    t.custom["multi_sample_count"] = result.sample_count_succeeded
    t.custom["multi_sample_attempted"] = result.sample_count_attempted
    t.custom["output_text_chars"] = len(result.chosen_text)
    if result.confidence is not None:
        t.custom["multi_sample_confidence"] = round(result.confidence, 4)

    # Honour barge-in even on the D1 path. If the client disconnected
    # while we were waiting for the 3 samples to finish, don't emit
    # the response — the user has moved on.
    if request is not None and await request.is_disconnected():
        t.stop_reason = "client_aborted"
        log.info(
            "multi_sample_client_aborted_before_emit",
            output_text_chars=len(result.chosen_text),
        )
        return

    t_multi_sample_ms = int((time.monotonic() - _t_ms_start) * 1000)
    t.custom["t_multi_sample_ms"] = t_multi_sample_ms
    _t_precheck_emit = t.custom.get("t_precheck_ms")
    if not isinstance(_t_precheck_emit, int):
        _t_precheck_emit = None
    _tier1_gate_emit = t.custom.get("tier1_latency_ms")
    if not isinstance(_tier1_gate_emit, int):
        _tier1_gate_emit = None

    yield _sse_line(SseDelta(text=result.chosen_text))
    yield _sse_line(
        SseMetadata(
            topic_shifted=False,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            stop_reason=result.stop_reason,
            cache_creation_input_tokens=result.cache_creation_input_tokens,
            cache_read_input_tokens=result.cache_read_input_tokens,
            multi_sample_count=result.sample_count_succeeded,
            multi_sample_confidence=result.confidence,
            t_precheck_ms=_t_precheck_emit,
            tier1_gate_ms=_tier1_gate_emit,
            t_multi_sample_ms=t_multi_sample_ms,
        )
    )


async def _generate_sse_inner(
    req: LiveAiRequest,
    request: Request | None,
    user_id: str | None,
    session_id: str | None,
    t: AICallTelemetry,
) -> AsyncIterator[bytes]:
    """The actual streaming body. Split out from ``_generate_sse`` so
    the telemetry context manager wraps the whole lifecycle including
    the initial RAG / embed / summary-load latency, not just the
    Bedrock streaming."""
    # Per-step latency capture. Each ``t_*`` is wall-clock ms wrapping
    # a single concrete operation; null means "step did not run for
    # this call" (e.g. RAG was skipped because rag_doc_ids was empty).
    # Emitted in the terminal SseMetadata event for the browser
    # PerfHUD + ai_turn_complete breadcrumb. Total request latency
    # already lives on the telemetry context manager (latency_ms in
    # ai_call_complete) — these fields slice it.
    t_rag_ms: int | None = None
    t_question_embed_ms: int | None = None
    t_summary_ms: int | None = None
    t_prompt_build_ms: int | None = None
    t_bedrock_first_byte_ms: int | None = None
    t_bedrock_total_ms: int | None = None
    t_tool_use_total_ms: int | None = None
    t_category_classify_ms: int | None = None

    # PR 10 — Tier 1 gate. Runs FIRST so a skip / wait verdict aborts
    # before we pay for RAG retrieval, embedding, summary load, or
    # the Tier 2 Claude call. The gate itself is ~$0.0000123 + ~150-
    # 200 ms p50 against Nova Micro.
    #
    # On `answer`: continue with the existing flow; the gate's
    # `question_kind` + `speaker_hint` are passed through to
    # `build_split_prompt` so Tier 2's response formatting matches
    # the question type and the right speaker is addressed.
    # On `skip_*`: emit one SseGateSkip and close. Frontend keeps the
    # transcript chip; PR 3's "Answer this" override stays as the
    # escape hatch.
    # On `wait_more_speech` / `merge_with_previous`: emit SseGateWait
    # and close. The next final transcript from the same turn will
    # re-trigger the gate on a fresh request.
    # On Tier 1 unavailable (Bedrock 5xx / IAM / validation): fail
    # open with action=ANSWER so a Tier 1 outage doesn't black-hole
    # the user's session.
    gate_decision: GateDecision
    _t_gate_start = time.monotonic()
    # PR 17 — circuit breaker around the Tier 1 call. When the
    # breaker is open we skip Bedrock entirely and fail open so the
    # router proceeds straight to Tier 2 — cost spike, no user-
    # visible error. A 30-second probe window lets exactly one call
    # through after each trip to test for recovery.
    if not bedrock_circuit_breaker.allow():
        gate_latency_ms = 0
        gate_decision = fail_open_decision("tier1 circuit breaker open")
        t.custom["tier1_action"] = gate_decision.action.value
        t.custom["tier1_reason"] = gate_decision.reason
        t.custom["tier1_latency_ms"] = gate_latency_ms
        t.custom["tier1_failed_open"] = True
        t.custom["tier1_circuit_open"] = True
    else:
        # PR 19 — load both the summary excerpt and the speaker
        # fingerprint in one DDB round-trip so the gate gets persona
        # signal alongside topical context.
        gate_summary_excerpt, gate_fingerprint_excerpt = await _load_summary_for_gate(
            user_id, session_id, excerpt_chars=80,
        )
        try:
            gate_decision, gate_latency_ms = await gate_decide(
                transcript=req.question,
                last_n=[
                    {"role": m.role, "content": m.content}
                    for m in req.conversation_history[-4:]
                ],
                scenario=req.template.value if req.template else None,
                summary_excerpt=gate_summary_excerpt,
                source_hint=req.source_hint,
                # PR 12 — DO computes this from the trailing 500ms of
                # utterance audio; the frontend forwards it through
                # the /v1/live-ai/stream request body. Defaults to
                # False so typed-input fires and legacy callers don't
                # trip the wait_more_speech bias.
                prosodic_continuation=req.prosodic_continuation,
                # PR 16 — accessibility mode for stutter / speech
                # disability. Biases Tier 1 toward wait_more_speech
                # / merge_with_previous on fragmented input.
                accessibility_mode=req.accessibility_mode,
                last_assistant_excerpt=_last_assistant_excerpt(req),
                # PR 19 — first ~80 chars of the rolling summary's
                # speaker fingerprint so the gate can interpret
                # fragmented input against the user's known
                # communication style.
                speaker_fingerprint_excerpt=gate_fingerprint_excerpt,
            )
            bedrock_circuit_breaker.record_success()
            # PR 17 — scrub PERSON / ORG / LOC / DATE entities from
            # the LLM's verbatim reason before it lands in CloudWatch
            # logs / DDB observability. Best-effort: regex EMAIL /
            # PHONE / SSN / CARD always runs, Comprehend coverage
            # falls back to regex on init / call failure.
            scrubbed_reason = scrub_pii(gate_decision.reason)
            t.custom["tier1_action"] = gate_decision.action.value
            t.custom["tier1_reason"] = scrubbed_reason
            t.custom["tier1_latency_ms"] = gate_latency_ms
        except Exception as gate_exc:
            gate_latency_ms = int((time.monotonic() - _t_gate_start) * 1000)
            if is_bedrock_5xx(gate_exc):
                bedrock_circuit_breaker.record_failure()
            log.warning(
                "tier1_gate_failed_failing_open",
                session_id=session_id,
                latency_ms=gate_latency_ms,
                exc_info=True,
            )
            gate_decision = fail_open_decision("tier1 unavailable; failing open")
            t.custom["tier1_action"] = gate_decision.action.value
            t.custom["tier1_reason"] = gate_decision.reason
            t.custom["tier1_latency_ms"] = gate_latency_ms
            t.custom["tier1_failed_open"] = True

    if gate_decision.action in (
        GateAction.WAIT_MORE_SPEECH,
        GateAction.MERGE_WITH_PREVIOUS,
    ):
        t.stop_reason = "gate_wait"
        yield _sse_line(
            SseGateWait(
                action=gate_decision.action,
                reason=gate_decision.reason,
                merge_hint=gate_decision.action == GateAction.MERGE_WITH_PREVIOUS,
            )
        )
        return
    if gate_decision.action != GateAction.ANSWER:
        t.stop_reason = "gate_skip"
        yield _sse_line(
            SseGateSkip(
                action=gate_decision.action,
                reason=gate_decision.reason,
            )
        )
        return

    # B6/D4 — when the client asked for RAG (rag_doc_ids non-empty)
    # AND didn't pre-resolve reference_context client-side, fetch the
    # top chunks via hybrid retrieval (vector + BM25 + Cohere
    # multilingual rerank). Requires user_id from the validated JWT
    # in the outer handler; without it we can't securely scope the
    # search and skip the RAG step entirely.
    rag_doc_ids = req.rag_doc_ids or []
    has_static_reference = bool(req.reference_context and req.reference_context.strip())
    if user_id and rag_doc_ids and not has_static_reference:
        _t_rag_start = time.monotonic()
        rag_context = await _resolve_rag_reference_context(
            user_id=user_id,
            question=req.question,
            doc_ids=rag_doc_ids,
        )
        t_rag_ms = int((time.monotonic() - _t_rag_start) * 1000)
        if rag_context:
            req = req.model_copy(update={"reference_context": rag_context})
            t.used_rag = True
            t.used_rerank = True  # default path uses rerank; falls back to vector-only on Cohere error
            t.has_reference_context = True
            t.custom["rag_context_chars"] = len(rag_context)

    # B7 — when the frontend supplied per-message embeddings on
    # conversation_history but NOT a pre-embed of the current
    # question, embed it server-side here so the prompt builder's
    # semantic re-ranker has the comparison vector. Adds ~30 ms to
    # the call when B7 is active and the frontend hasn't pre-embedded;
    # 0 ms cost when either the question is already embedded OR no
    # history embeddings are present (pre-B7 client). On embed
    # failure we DON'T fall back to legacy ranking silently — better
    # to let the request proceed without semantic ranking than to
    # mask a Titan outage.
    if req.question_embedding is None and any(
        m.embedding for m in req.conversation_history
    ):
        _t_qe_start = time.monotonic()
        try:
            vec, _ = await embed_one(
                req.question,
                dimensions=DEFAULT_DIMENSIONS,
                normalize=True,
            )
            req = req.model_copy(update={"question_embedding": vec})
            t.has_question_embedding = True
            t_question_embed_ms = int((time.monotonic() - _t_qe_start) * 1000)
        except Exception:
            t_question_embed_ms = int((time.monotonic() - _t_qe_start) * 1000)
            log.warning(
                "live_ai_question_embed_failed_falling_back_to_recency_only",
                exc_info=True,
            )
            emit_failure(
                failure_type=FailureType.QUESTION_EMBED_FAILED,
                endpoint="/v1/live-ai/stream",
                correlation_id=t.correlation_id,
                detail="question embedding pre-fire failed",
            )

    # D5 — rolling conversation summary. Two paths:
    #   1. Load any cached summary so the prompt builder can include
    #      it as a synthetic <conversation_summary> turn pair and
    #      drop the absorbed turns from the live-AI history budget.
    #   2. Fire a background asyncio.create_task to roll the summary
    #      forward when the history crosses the next 10-turn
    #      boundary. The streaming response keeps Lambda alive for
    #      the typical ~5-10s of generation, easily covering the
    #      summariser's ~500-1000ms.
    summary_text: str | None = None
    summary_covered_through_ts = 0
    # PR 19 — speaker fingerprint bullets read off the same cached
    # summary row; forwarded to Tier 2 so the AI matches the user's
    # communication style.
    summary_speaker_fingerprint: list[str] | None = None
    if user_id and session_id:
        _t_sum_start = time.monotonic()
        cached = await load_summary_for_prompt(user_id, session_id)
        if cached is not None:
            summary_text = cached.summary_text
            summary_covered_through_ts = cached.covered_through_timestamp
            summary_speaker_fingerprint = cached.speaker_fingerprint or None
            t.used_summary = True
            t.summary_version = cached.version
        # Fire-and-forget. Returns immediately whether or not the
        # task was actually scheduled. The internal guard inside
        # maybe_trigger_summary_update short-circuits when below
        # threshold or when another task is in-flight for the
        # same session.
        await maybe_trigger_summary_update(
            history=req.conversation_history,
            user_id=user_id,
            session_id=session_id,
        )
        t_summary_ms = int((time.monotonic() - _t_sum_start) * 1000)

    _t_pb_start = time.monotonic()
    split = build_split_prompt(
        req,
        conversation_summary_text=summary_text,
        summary_covered_through_timestamp=summary_covered_through_ts,
        # PR 10 — pass Tier 1's labels through to Tier 2's system prompt
        # so the answer format matches the question shape and the right
        # speaker is addressed.
        question_kind=(
            gate_decision.question_kind.value
            if gate_decision.question_kind is not None
            else None
        ),
        speaker_hint=gate_decision.speaker_hint,
        # PR 19 — behavioural bullets on each speaker so Tier 2 can
        # match the user's communication style (terse vs preamble-
        # heavy, etc.).
        speaker_fingerprint=summary_speaker_fingerprint,
    )
    t_prompt_build_ms = int((time.monotonic() - _t_pb_start) * 1000)

    # E3 — A/B variant resolution. Hash (session_id, experiment
    # namespace) into a sticky-per-session bucket; if a registered
    # variant covers this bucket AND its condition matches the
    # request, apply the variant's prompt modifier and stamp
    # prompt_variant_id on E1. Variants that don't match silently
    # route to control (no modification, no stamp).
    chosen_variant = resolve_variant(
        session_id=session_id,
        request=req,
    )
    if chosen_variant is not None:
        # Re-wrap split with the variant-modified system prompt.
        # SplitPrompt is a NamedTuple; _replace returns a fresh
        # instance with the substituted field.
        modified_system = chosen_variant.apply_to_prompt(split.system_prompt)
        split = split._replace(system_prompt=modified_system)
        t.prompt_variant_id = chosen_variant.variant_id

    # D3 — pick the model. Rule-based router; pure function;
    # routing decision logged in structured form so we can audit
    # post-hoc which fraction of calls landed on Sonnet vs Haiku
    # and tune the heuristics based on user-outcome signal.
    selection = select_model(req)
    t.model_id = selection.model_id
    t.is_complex_route = selection.is_complex
    t.model_selection_reason = selection.reason
    t.custom["question_chars"] = len(req.question or "")
    log.info(
        "live_ai_model_selected",
        model_id=selection.model_id,
        is_complex=selection.is_complex,
        reason=selection.reason,
        template=req.template.value if req.template else None,
        mode=req.mode.value if req.mode else None,
        sub_type=req.practice_sub_type.value if req.practice_sub_type else None,
        question_chars=len(req.question or ""),
    )

    # D1 — multi-sample self-consistency fork. For high-stakes
    # templates (cert, exam, practice/coding, practice/exam) we fire
    # 3 parallel non-streaming Bedrock calls + embed + centroid-pick
    # + confidence. The user surface loses streaming on this fork
    # (UX trade-off accepted in the plan; cert/exam users are
    # studying, not chatting) but gets a measurably more accurate
    # answer + a confidence indicator that surfaces uncertainty.
    if should_use_multi_sample(req):
        async for chunk in _emit_multi_sample(
            req=req,
            t=t,
            system_prompt=split.system_prompt,
            messages=list(split.messages),  # type: ignore[arg-type]
            model_id=selection.model_id,
            request=request,
        ):
            yield chunk
        return

    # D7 — enable tool_use when the user has documents to search.
    # The pre-baked reference_context (from D4 hybrid retrieval, or
    # the legacy client-supplied static context) STILL ships to the
    # model — the tool is additive, giving Claude the option to
    # refine its retrieval mid-response when the static slice isn't
    # enough. Plan-mandated: this is the model's CHOICE not a
    # fallback for failure.
    tools_for_call: list[dict[str, object]] | None = None
    if user_id and rag_doc_ids:
        tools_for_call = [SEARCH_USER_DOCS_TOOL]
        t.custom["tools_enabled"] = True

    full_text_chars = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    stop_reason: str | None = None
    cache_creation_input_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    # D7 — tool-use loop state. tool_iterations counts how many times
    # we re-invoked Bedrock to feed back tool_results. Total Bedrock
    # invocations = tool_iterations + 1 (the original).
    tool_iterations = 0
    tool_calls_total = 0
    # Working messages list — extended after each tool_use round with
    # the assistant turn (with tool_use blocks) + user turn (with
    # tool_result blocks). The initial copy avoids mutating the
    # caller's request payload.
    working_messages: list[dict[str, object]] = [
        dict(m) for m in split.messages
    ]

    _t_bedrock_overall_start = time.monotonic()
    _t_tool_use_total = 0.0
    try:
        # Multi-call loop. One iteration per Bedrock invocation:
        #   1. Stream the response, yield text deltas, accumulate
        #      tool_use blocks.
        #   2. If stop_reason != "tool_use" → done.
        #   3. Otherwise execute each tool, append assistant + user
        #      turns to working_messages, loop.
        # Cap at MAX_TOOL_USE_ROUNDS to bound worst-case latency.
        while True:
            pending_tool_uses: list[dict[str, object]] = []
            assistant_content_blocks: list[dict[str, object]] = []
            iteration_stop_reason: str | None = None

            _t_invoke_start = time.monotonic()
            _first_text_seen_this_iter = False

            async for event in stream_claude_response(
                system_prompt=split.system_prompt,
                messages=list(working_messages),  # type: ignore[arg-type]
                model_id=selection.model_id,
                tools=tools_for_call,
            ):
                # Barge-in check between each chunk. The polling is
                # cheap (in-process state check; no I/O) and the
                # granularity is exactly one Bedrock chunk — typical
                # 50-100 ms latency before we notice the disconnect,
                # which is well under the 200 ms perceptual ceiling
                # for "felt instant".
                if request is not None and await request.is_disconnected():
                    stop_reason = "client_aborted"
                    iteration_stop_reason = "client_aborted"
                    log.info(
                        "live_ai_stream_client_aborted",
                        full_text_chars=full_text_chars,
                    )
                    break

                kind = event.get("kind")
                if kind == "text":
                    text = str(event.get("text", ""))
                    # Bedrock first-byte timing: the very first text
                    # chunk on the FIRST Bedrock invocation marks the
                    # critical "model started producing tokens" point.
                    # On D7 tool-use re-invocations we don't overwrite
                    # the field — we want the time from the user's
                    # request to the first token they actually see.
                    if not _first_text_seen_this_iter:
                        _first_text_seen_this_iter = True
                        if t_bedrock_first_byte_ms is None:
                            t_bedrock_first_byte_ms = int(
                                (time.monotonic() - _t_invoke_start) * 1000
                            )
                    full_text_chars += len(text)
                    yield _sse_line(SseDelta(text=text))
                elif kind == "tool_use":
                    # Claude requested a tool. Buffer it; execute
                    # after the model finishes this turn (we'll know
                    # from stop_reason == "tool_use").
                    pending_tool_uses.append(event)
                    tool_calls_total += 1
                    log.info(
                        "live_ai_tool_use_requested",
                        tool_name=event.get("name"),
                        tool_use_id=event.get("id"),
                        iteration=tool_iterations + 1,
                    )
                elif kind == "stop":
                    # Capture usage + assistant content for this
                    # iteration. Cache + token counts accumulate ACROSS
                    # iterations (the user sees the total cost of all
                    # Bedrock invocations in the SSE metadata).
                    in_tok = event.get("input_tokens")
                    out_tok = event.get("output_tokens")
                    stop = event.get("stop_reason")
                    cache_create = event.get("cache_creation_input_tokens")
                    cache_read = event.get("cache_read_input_tokens")
                    iter_blocks = event.get("assistant_content_blocks", [])
                    if isinstance(iter_blocks, list):
                        assistant_content_blocks = iter_blocks  # type: ignore[assignment]
                    input_tokens = _accum_int(input_tokens, in_tok)
                    output_tokens = _accum_int(output_tokens, out_tok)
                    cache_creation_input_tokens = _accum_int(
                        cache_creation_input_tokens, cache_create,
                    )
                    cache_read_input_tokens = _accum_int(
                        cache_read_input_tokens, cache_read,
                    )
                    if isinstance(stop, str):
                        stop_reason = stop
                        iteration_stop_reason = stop

            # Exit the multi-call loop on:
            #   - non-tool stop_reason (end_turn, max_tokens, ...)
            #   - client-aborted barge-in
            #   - no pending tool_uses (defensive — shouldn't happen
            #     when stop_reason is "tool_use")
            #   - tool-iteration cap hit (force-stop with a final
            #     no-tools invocation? No — just stop. Cap = 3 already
            #     gives the model 3 chances to refine; if it still
            #     wants more, we end the turn).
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
                        "live_ai_tool_use_cap_hit_ending_turn",
                        cap=MAX_TOOL_USE_ROUNDS,
                        pending_tools=len(pending_tool_uses),
                    )
                break

            # Execute each tool_use, build the next turn's messages.
            tool_iterations += 1
            _t_tu_start = time.monotonic()
            working_messages.append(
                {"role": "assistant", "content": assistant_content_blocks}
            )
            tool_results: list[dict[str, object]] = []
            for tu in pending_tool_uses:
                tool_name = str(tu.get("name", ""))
                tool_use_id = str(tu.get("id", ""))
                raw_input = tu.get("input", {})
                if tool_name == SEARCH_USER_DOCS_TOOL_NAME:
                    exec_result = await execute_search_user_docs(
                        user_id=user_id or "",
                        doc_ids=rag_doc_ids,
                        raw_input=raw_input if isinstance(raw_input, dict) else {},
                    )
                    # Format the tool_result content per Anthropic
                    # protocol. Content must be a string for non-image
                    # tools; we serialise the chunks list as JSON so
                    # Claude can parse + cite them in the next turn.
                    if exec_result["is_error"]:
                        content_str = exec_result.get("error") or "search failed"
                    else:
                        content_str = json.dumps(
                            {"chunks": exec_result["chunks"]},
                            ensure_ascii=False,
                        )
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_use_id,
                            "content": content_str,
                            "is_error": exec_result["is_error"],
                        }
                    )
                else:
                    # Unknown tool — return is_error so Claude pivots.
                    log.warning(
                        "live_ai_unknown_tool_called",
                        tool_name=tool_name,
                    )
                    emit_failure(
                        failure_type=FailureType.UNKNOWN_TOOL_CALLED,
                        endpoint="/v1/live-ai/stream",
                        correlation_id=t.correlation_id,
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

            working_messages.append(
                {"role": "user", "content": tool_results}
            )
            _t_tool_use_total += time.monotonic() - _t_tu_start

    except HearqaAiError as e:
        t.error_code = e.error_code
        yield _sse_line(
            SseError(
                error_code=e.error_code,
                message=str(e),
            )
        )
        return
    except Exception as e:
        log.exception("live_ai_stream_unhandled")
        wrapped = UpstreamUnavailable(f"Live AI stream failed: {e}")
        t.error_code = wrapped.error_code
        yield _sse_line(
            SseError(
                error_code=wrapped.error_code,
                message=wrapped.user_message,
            )
        )
        return
    finally:
        # Flush token / stop_reason / output_chars into telemetry
        # whether the stream completed normally, was barge-in
        # aborted, or errored.
        if input_tokens is not None:
            t.input_tokens = input_tokens
        if output_tokens is not None:
            t.output_tokens = output_tokens
        if cache_creation_input_tokens is not None:
            t.cache_creation_input_tokens = cache_creation_input_tokens
        if cache_read_input_tokens is not None:
            t.cache_read_input_tokens = cache_read_input_tokens
        if stop_reason is not None:
            t.stop_reason = stop_reason
        t.custom["output_text_chars"] = full_text_chars
        # D7 — surface tool-use telemetry so dashboards can answer:
        #  * Fraction of calls where Claude invoked the tool.
        #  * Distribution of tool-use rounds per call.
        #  * Whether the cap (MAX_TOOL_USE_ROUNDS) is being hit often.
        if tool_calls_total > 0:
            t.custom["tool_calls"] = tool_calls_total
            t.custom["tool_iterations"] = tool_iterations
            t.custom["tool_cap_hit"] = tool_iterations >= MAX_TOOL_USE_ROUNDS
        # Bedrock total: invoke → final message_stop on the LAST
        # iteration. Includes time spent in tool execution (DDB +
        # Cohere) between Bedrock invocations on the D7 path; the
        # separate t_tool_use_total field below breaks that part out.
        t_bedrock_total_ms = int(
            (time.monotonic() - _t_bedrock_overall_start) * 1000
        )
        if _t_tool_use_total > 0:
            t_tool_use_total_ms = int(_t_tool_use_total * 1000)

    # Topic-shift decision moved upstream of the live-AI fire — the frontend
    # calls /v1/topic-classify BEFORE this stream when in_topic=true, and
    # resets the anchor when the classifier says "shifted". `topic_shifted`
    # in the metadata envelope is now always False (the post-hoc marker
    # path was deleted alongside the linguistic-gate work). Field kept in
    # the response shape for backward compat with older frontends until
    # they migrate.
    # Track 3 — classify the session's subject ONCE per session, on the
    # very first AI fire (no history yet). Result rides on the metadata
    # event so the frontend can forward it to Java's /record-ai for
    # idempotent persistence on the UserSession row. Best-effort: any
    # exception is swallowed — the user's stream completed successfully
    # and we must not corrupt the metadata frame on a classifier hiccup.
    category_value: str | None = None
    category_confidence: float | None = None
    if (
        not req.conversation_history
        and req.subject
        and req.subject.strip()
        and len(req.subject.strip()) >= 5
    ):
        _t_cat_start = time.monotonic()
        try:
            classify_result = await classify_subject(req.subject)
            category_value = classify_result.category.value
            category_confidence = classify_result.confidence
        except Exception as exc:
            log.warning(
                "live_ai_category_classify_failed",
                error_type=type(exc).__name__,
                subject_chars=len(req.subject),
            )
        finally:
            t_category_classify_ms = int(
                (time.monotonic() - _t_cat_start) * 1000
            )

    # Pull precheck timing from the telemetry seed (set in the outer
    # handler before this generator was instantiated). The seed's
    # custom dict is mutated in-place, so reading it here is safe.
    t_precheck_ms = t.custom.get("t_precheck_ms")
    if not isinstance(t_precheck_ms, int):
        t_precheck_ms = None

    # Also stamp the per-step timings into the telemetry custom dict
    # so they appear in the canonical ai_call_complete log event
    # alongside the wire-level fields the browser sees. Two surfaces,
    # one source of truth.
    if t_rag_ms is not None:
        t.custom["t_rag_ms"] = t_rag_ms
    if t_question_embed_ms is not None:
        t.custom["t_question_embed_ms"] = t_question_embed_ms
    if t_summary_ms is not None:
        t.custom["t_summary_ms"] = t_summary_ms
    if t_prompt_build_ms is not None:
        t.custom["t_prompt_build_ms"] = t_prompt_build_ms
    if t_bedrock_first_byte_ms is not None:
        t.custom["t_bedrock_first_byte_ms"] = t_bedrock_first_byte_ms
    if t_bedrock_total_ms is not None:
        t.custom["t_bedrock_total_ms"] = t_bedrock_total_ms
    if t_tool_use_total_ms is not None:
        t.custom["t_tool_use_total_ms"] = t_tool_use_total_ms
    if t_category_classify_ms is not None:
        t.custom["t_category_classify_ms"] = t_category_classify_ms

    _tier1_gate_emit_streaming = t.custom.get("tier1_latency_ms")
    if not isinstance(_tier1_gate_emit_streaming, int):
        _tier1_gate_emit_streaming = None

    yield _sse_line(
        SseMetadata(
            topic_shifted=False,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            stop_reason=stop_reason,
            cache_creation_input_tokens=cache_creation_input_tokens,
            cache_read_input_tokens=cache_read_input_tokens,
            category=category_value,
            category_confidence=category_confidence,
            t_precheck_ms=t_precheck_ms,
            tier1_gate_ms=_tier1_gate_emit_streaming,
            t_rag_ms=t_rag_ms,
            t_question_embed_ms=t_question_embed_ms,
            t_summary_ms=t_summary_ms,
            t_prompt_build_ms=t_prompt_build_ms,
            t_bedrock_first_byte_ms=t_bedrock_first_byte_ms,
            t_bedrock_total_ms=t_bedrock_total_ms,
            t_tool_use_total_ms=t_tool_use_total_ms,
            t_category_classify_ms=t_category_classify_ms,
        )
    )


@router.post(
    "/live-ai/stream",
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": (
                "SSE stream of Claude tokens. Sequence: zero or more "
                "`delta` events followed by one terminal `metadata` event, "
                "OR a single `error` event on failure."
            ),
        }
    },
)
async def live_ai_stream(
    req: LiveAiRequest,
    request: Request,
    x_session_id: str | None = Header(default=None, alias="X-Session-ID"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> StreamingResponse:
    log.info(
        "live_ai_request",
        template=req.template.value if req.template else None,
        mode=req.mode.value if req.mode else None,
        sub_type=req.practice_sub_type.value if req.practice_sub_type else None,
        locale=req.locale,
        in_topic=req.in_topic,
        history_size=len(req.conversation_history),
        has_reference_context=bool(req.reference_context and req.reference_context.strip()),
        session_id=x_session_id,
    )

    # Require a valid JWT — this endpoint invokes Bedrock, so it must never be
    # callable anonymously. The CloudFront origin secret stops non-browser
    # callers, but an unauthenticated browser visitor could otherwise reach it
    # and burn Bedrock spend. validate_jwt also re-applies the maintenance gate
    # (raising MaintenanceModeError → 403), keeping this path consistent with
    # the chat path. The live frontend always sends auth.
    try:
        _live_ai_claims = validate_jwt(authorization)
    except AuthError as e:
        raise HTTPException(status_code=401, detail="Authentication required") from e

    # Advanced-surface permission gate (live interview/meeting assist +
    # unproctored coursework assist). See shared/auth.Permission.ADVANCED /
    # hearqa.api.model.Permission on the Java side.
    if not has_permission(_live_ai_claims.email, Permission.ADVANCED):
        log.warning("permission_denied", email=_live_ai_claims.email, permission=Permission.ADVANCED)
        raise HTTPException(
            status_code=403,
            detail="This account does not have the 'advanced' permission",
        )

    # E1 — telemetry seed. Populated with request-level dimensions
    # immediately so the canonical event captures them even when the
    # request short-circuits (precheck denial / upstream failure)
    # before reaching the streaming generator. The seed is handed off
    # to whichever generator runs; that generator enters the context
    # manager (which starts the latency clock + emits on exit).
    telemetry = AICallTelemetry(
        endpoint="/v1/live-ai/stream",
        correlation_id=get_correlation_id(request),
    )
    telemetry.session_id = x_session_id
    telemetry.template = req.template.value if req.template else None
    telemetry.mode = req.mode.value if req.mode else None
    telemetry.sub_type = (
        req.practice_sub_type.value if req.practice_sub_type else None
    )
    telemetry.locale = req.locale
    telemetry.in_topic = req.in_topic
    telemetry.history_size = len(req.conversation_history)
    telemetry.has_reference_context = bool(
        req.reference_context and req.reference_context.strip()
    )
    telemetry.has_question_embedding = req.question_embedding is not None
    telemetry.custom["question_chars"] = len(req.question or "")
    telemetry.custom["rag_doc_count"] = len(req.rag_doc_ids or [])

    # AI budget pre-check — authoritative go/no-go from hearqa-api. Burned
    # BEFORE we open the Bedrock stream so an over-quota user never costs
    # us a Bedrock call. ~30 ms p99 overhead on the happy path.
    if x_session_id and authorization:
        _t_precheck_start = time.monotonic()
        try:
            precheck = await cached_ai_precheck(x_session_id, authorization)
            telemetry.custom["t_precheck_ms"] = int(
                (time.monotonic() - _t_precheck_start) * 1000
            )
            log.debug(
                "precheck_passed",
                session_id=x_session_id,
                remaining_ai_calls_today=precheck.remaining_ai_calls_today,
                session_status=precheck.session_status,
            )
        except PrecheckDenied as denied_exc:
            # Surface the denial as an SSE error envelope so the frontend's
            # streaming consumer handles it through one code path. Status
            # code stays 200 — the body explains the denial.
            denied_code = denied_exc.error_code
            denied_msg = str(denied_exc)
            telemetry.error_code = denied_code

            async def _denied_stream() -> AsyncIterator[bytes]:
                async with telemetry as t:
                    t.custom["precheck_outcome"] = "denied"
                    yield _sse_line(
                        SseError(error_code=denied_code, message=denied_msg)
                    )

            return StreamingResponse(
                _denied_stream(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache, no-transform",
                    "X-Accel-Buffering": "no",
                    "Connection": "keep-alive",
                },
            )
        except PrecheckUpstreamError as upstream_exc:
            log.warning("precheck_upstream_failed", reason=str(upstream_exc))

            # Fail-closed: if we can't verify quota, refuse rather than fire-
            # and-pay. Defense over availability — matches the user's stated
            # "quality, not easy" preference.
            upstream_code = upstream_exc.error_code
            upstream_msg = upstream_exc.user_message
            telemetry.error_code = upstream_code

            async def _upstream_stream() -> AsyncIterator[bytes]:
                async with telemetry as t:
                    t.custom["precheck_outcome"] = "upstream_failed"
                    yield _sse_line(
                        SseError(error_code=upstream_code, message=upstream_msg)
                    )

            return StreamingResponse(
                _upstream_stream(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache, no-transform",
                    "X-Accel-Buffering": "no",
                    "Connection": "keep-alive",
                },
            )
    else:
        log.warning(
            "precheck_skipped",
            reason="missing X-Session-ID or Authorization header",
            session_id=x_session_id,
            has_authorization=bool(authorization),
        )
        telemetry.custom["precheck_outcome"] = "skipped"

    # Extract user_id from the JWT once and reuse for both:
    #   - B6/D4 RAG scoping (PK-scoped DDB query against CHUNK# rows)
    #   - D5 rolling conversation summary (PK-scoped read/write of
    #     CONV_SUMMARY# rows)
    # We do NOT trust a client-supplied user_id; the JWT is the
    # source of truth. Validation failure leaves user_id=None, which
    # disables BOTH RAG and the summary path; the streaming response
    # continues without either. Best-effort posture mirrors the
    # precheck-skipped path.
    rag_user_id: str | None = None
    needs_user_id = bool(req.rag_doc_ids) or bool(x_session_id)
    if needs_user_id:
        try:
            claims = validate_jwt(authorization)
            rag_user_id = claims.sub
        except AuthError:
            log.warning(
                "live_ai_jwt_invalid_skipping_user_scoped_features",
                exc_info=True,
            )

    telemetry.user_id = rag_user_id

    # D5 — the rolling summary repository is per-session, so the
    # handler forwards the same X-Session-ID header that the
    # precheck already uses. When the header is missing (legacy
    # callers) D5 silently no-ops — same fail-soft posture as the
    # RAG integration above.
    return StreamingResponse(
        _generate_sse(
            req,
            request,
            user_id=rag_user_id,
            session_id=x_session_id,
            telemetry=telemetry,
        ),
        media_type="text/event-stream",
        headers={
            # Disable proxy buffering — required for SSE to flush per-event.
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


__all__ = ["_generate_sse", "_sse_line", "router"]


# Re-export so a quick smoke can use the same json shape the SSE wire uses.
def event_to_dict(line: bytes) -> dict[str, object]:
    """Parse a single SSE ``data: ...`` line back into a dict (test helper)."""
    text = line.decode("utf-8").strip()
    assert text.startswith("data: "), f"not an SSE data line: {text!r}"
    return json.loads(text[len("data: "):])
