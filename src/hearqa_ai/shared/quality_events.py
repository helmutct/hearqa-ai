"""E2 — explicit prompt-construction-failure events for CloudWatch metrics.

Why
===

Phase 2 / 3 introduced several SOFT-failure paths that don't bubble
up as ``error_code`` on the E1 canonical event because the call
still succeeded (with degraded inputs):

  * Question-embed failure inside the live-AI router → B7 semantic
    re-ranking falls back to recency-only. The user still gets an
    answer, the answer is potentially less context-relevant.
  * RAG reranker + vector both failing → tool_use returns is_error.
    The AI call continues but without retrieval.
  * Tool_use input JSON parse failure mid-stream → the tool fires
    with input={} and probably returns empty results. The AI call
    completes, but the model wasted a tool round on garbage.
  * Prompt overflow → the prompt builder truncates aggressively.
    The user's question runs through, but some context (history,
    reference docs) was dropped.

All of these are logged as ``log.warning`` events today — useful
for per-call debugging, but invisible to aggregate metrics. E2
unifies them into a single ``prompt_construction_failure`` event
with a typed ``failure_type`` dimension so CloudWatch metric
filters can count them and alarm > 1 % rate (per the plan).

These are QUALITY-REGRESSION signals, not user-visible failures.
The pattern is "the call completed but we shipped a degraded
answer because something upstream was broken." Aggregate rate
crossing 1 % typically means an upstream dependency (Titan,
Cohere) is degraded OR a recent code change introduced a regression
that's silently rolling back quality.

Schema
======

Single structured event:

  prompt_construction_failure
    failure_type:  one of FailureType enum values
    endpoint:      the AI endpoint that hit the failure
    correlation_id: matches the per-request correlation_id from the
                    correlation middleware so this event can be
                    joined to the ai_call_complete telemetry for
                    the same request
    detail:        free-text context for debugging (NOT a dimension)

CloudWatch metric filter on this event:

  PromptConstructionFailureCount
    Endpoint     - dimension
    FailureType  - dimension

Alarm: ``PromptConstructionFailureCount`` / ``AICallCount`` > 1 %
per (Endpoint, FailureType) pair, 15-min window. The per-pair
breakdown matters: a Titan-down spike is a different operational
response than a Cohere-down spike.
"""

from __future__ import annotations

from enum import StrEnum

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


class FailureType(StrEnum):
    """The taxonomy of prompt-construction soft-failures we track.

    Each value is one CloudWatch dimension value. Keep this enum
    SMALL — every new value creates a new dimension cardinality in
    CloudWatch (metric series count multiplies). When adding a new
    failure type, also add the matching alarm in observability.tf.
    """

    # B7 — question embedding failed mid-request. The semantic
    # history re-ranker falls back to legacy recency+importance
    # ranking. Detection: live-AI router catches the embed failure
    # and proceeds.
    QUESTION_EMBED_FAILED = "question_embed_failed"

    # D7 — Cohere rerank failed AND the vector-only retry also failed.
    # The tool call returns is_error to Claude; the model pivots
    # without retrieval. Detection: ``execute_search_user_docs``
    # is_error=True after both paths failed.
    RAG_BOTH_PATHS_FAILED = "rag_both_paths_failed"

    # B6/D4 — same as RAG_BOTH_PATHS_FAILED but on the UPFRONT
    # static-context fetch (before the AI fire), not the tool_use
    # path. Detection: ``_resolve_rag_reference_context`` returns
    # None after both paths failed.
    RAG_UPFRONT_FAILED = "rag_upfront_failed"

    # D7 — Claude streamed unparseable JSON as the tool_use input.
    # We supply input={} to the tool which returns is_error
    # immediately. Detection: bedrock_stream
    # ``bedrock_stream_tool_input_unparseable``.
    TOOL_INPUT_UNPARSEABLE = "tool_input_unparseable"

    # Catch-all for unknown tools Claude tries to call (drift between
    # the tool definition we shipped and what Claude believes is
    # available). Detection:
    # router.py ``live_ai_unknown_tool_called``.
    UNKNOWN_TOOL_CALLED = "unknown_tool_called"

    # D1 — embed batch failed AFTER 3 samples succeeded. We picked
    # the longest text as a weak proxy; confidence is null. Different
    # from QUESTION_EMBED_FAILED (which is about pre-call B7) —
    # this one is mid-D1 path.
    MULTI_SAMPLE_EMBED_FAILED = "multi_sample_embed_failed"

    # D1 — fewer than the full MULTI_SAMPLE_COUNT samples succeeded.
    # We proceeded with survivors. This is a Bedrock reliability
    # signal — if the rate climbs, Bedrock throughput is being
    # squeezed (rate-limited, regional issue, etc.).
    MULTI_SAMPLE_PARTIAL = "multi_sample_partial"

    # Diarization side-channel: GET /api/sessions/{id}/voice-profile
    # against Java returned non-200 OR threw. Critical because every
    # silent failure here means the user's stored profile is
    # invisible to Python — every chunk re-enters capture mode and
    # the self-filter UX never activates. Detection:
    # diarization/service.py ``_read_profile_from_java``.
    VOICE_PROFILE_READ_FAILED = "voice_profile_read_failed"

    # Diarization side-channel: POST /api/sessions/{id}/voice-profile
    # against Java returned non-200 OR threw. Critical because the
    # captured embedding is lost — the next chunk re-enters capture
    # mode (wasting one extra WeSpeaker inference) and the UX never
    # finishes the "Voice recorded" toast. Detection:
    # diarization/service.py ``_write_profile_to_java``.
    VOICE_PROFILE_WRITE_FAILED = "voice_profile_write_failed"

    # /v1/turn-classify Authorization header was missing or
    # malformed. The diarization path can't proceed without a JWT to
    # forward to Java (the voice-profile endpoints sit behind the
    # Cognito authorizer). Detection: turn_detection/router.py when
    # self_filter_enabled=True but no Bearer token in the request.
    TURN_CLASSIFY_NO_JWT = "turn_classify_no_jwt"


def emit_failure(
    *,
    failure_type: FailureType,
    endpoint: str,
    correlation_id: str | None,
    detail: str = "",
) -> None:
    """Emit one structured ``prompt_construction_failure`` event.

    Fire-and-forget — never raises; never blocks. The caller has
    already handled the soft-failure (set a fallback, etc.) and is
    just recording it for dashboards.

    The metric filter in observability.tf turns these into the
    ``PromptConstructionFailureCount`` metric with dimensions
    ``Endpoint`` + ``FailureType``.
    """
    log.warning(
        "prompt_construction_failure",
        failure_type=failure_type.value,
        endpoint=endpoint,
        correlation_id=correlation_id or "",
        detail=detail,
    )


__all__ = ["FailureType", "emit_failure"]
