"""Orchestration for D5 rolling conversation summaries.

Two entry points:

  - ``load_summary_for_prompt(user_id, session_id)`` — read the
    cached summary (if any) for use during prompt building. Best-
    effort; failures return None so the live-AI fire isn't blocked
    by a DDB hiccup.

  - ``maybe_trigger_summary_update(history, user_id, session_id)``
    — decide whether the history has crossed the rolling threshold
    and, if so, kick off an asyncio.create_task background job to
    compute + persist a new summary. Returns immediately; the
    background task runs in parallel with the streaming response.

The trigger respects:

  - HISTORY_TURNS_BEFORE_SUMMARY (20): no summary attempt below this.
  - RECENT_TURNS_TO_KEEP_RAW (10): always retain the last 10 turns
    in the live-AI's raw history so the model sees the immediate
    conversational state.
  - The existing summary's coverage: if the prior summary already
    covers everything older than the last-10 window, no work to do.
"""

from __future__ import annotations

import asyncio
import time

from hearqa_ai.config import get_settings
from hearqa_ai.live_ai.schemas import ContextualMessage
from hearqa_ai.logging_config import get_logger
from hearqa_ai.memory.repository import (
    get_conversation_summary,
    upsert_conversation_summary,
)
from hearqa_ai.memory.schemas import (
    HISTORY_TURNS_BEFORE_SUMMARY,
    RECENT_TURNS_TO_KEEP_RAW,
    StoredConversationSummary,
    target_tokens_for_coverage,
)
from hearqa_ai.memory.summariser import summarise

log = get_logger(__name__)


# Process-wide registry of in-flight background tasks keyed by
# (user_id, session_id). Prevents two concurrent calls for the same
# session from BOTH firing the summariser — second caller sees the
# task already running and skips. Lambda warm-container scope.
_INFLIGHT: dict[tuple[str, str], asyncio.Task[None]] = {}


def _key(user_id: str, session_id: str) -> tuple[str, str]:
    return (user_id, session_id)


# ---------- In-process load cache (Phase 3) -------------------------------
#
# Sessions are < 90 min and the rolling summary updates O(turns/10) times
# per session. The DDB get_item on every AI fire (127 ms p50 measured
# via PerfHUD) dominates the per-turn memory-load budget. Cache the
# result locally — on warm Lambda containers this turns "every turn"
# into "every Nth turn".
#
# Cache value semantics:
#   - StoredConversationSummary instance: session has a persisted summary
#   - None: confirmed no summary yet (DDB miss); still a cache hit
#
# Invalidation:
#   - `_run_summary_task` clears the entry after upserting a fresh row,
#     so the next load reads the new version from DDB.
#   - TTL backstop (60 min) protects against the unlikely case of a
#     write happening through some other path (replay, admin tool).

_CONV_SUMMARY_CACHE_TTL_SECONDS = 60.0 * 60.0


class _SummaryCacheEntry:
    __slots__ = ("fetched_at_monotonic", "value")

    def __init__(
        self,
        value: StoredConversationSummary | None,
        fetched_at_monotonic: float,
    ) -> None:
        self.value = value
        self.fetched_at_monotonic = fetched_at_monotonic


_SUMMARY_CACHE: dict[tuple[str, str], _SummaryCacheEntry] = {}


def invalidate_summary_cache(user_id: str, session_id: str) -> None:
    """Drop the cached summary entry for one session. Called from the
    summariser background task after a successful upsert so the next
    load reads the new version from DDB."""
    _SUMMARY_CACHE.pop(_key(user_id, session_id), None)


def clear_summary_cache() -> None:
    """Empty the entire summary cache. Tests use this; production never should."""
    _SUMMARY_CACHE.clear()


# ---------- Load path (sync, fast) ----------------------------------------


async def load_summary_for_prompt(
    user_id: str, session_id: str,
    *,
    excerpt_chars: int = 0,
) -> StoredConversationSummary | None:
    """Read the rolling summary. Cached in-process; first call per
    session pays the DDB get_item (~127 ms p50), subsequent calls
    within the TTL return from memory. Failures swallowed (return
    None) — the live-AI fire is more valuable than the summary, so a
    DDB blip means "no summary this turn" not "no response this turn".

    Args:
        excerpt_chars: PR 10 — when nonzero, return a copy whose
            ``summary_text`` is truncated to the first ``excerpt_chars``
            characters. Tier 1's gate prompt needs a short header
            (~80 chars) to bias decisions without spending tokens on
            the full Tier 2 summary. The cached entry stays untouched
            so a follow-up Tier 2 call within the TTL window still
            sees the full text.
    """
    key = _key(user_id, session_id)
    now = time.monotonic()

    entry = _SUMMARY_CACHE.get(key)
    if entry is not None and (now - entry.fetched_at_monotonic) < _CONV_SUMMARY_CACHE_TTL_SECONDS:
        return _maybe_truncate(entry.value, excerpt_chars)

    try:
        loaded = await get_conversation_summary(user_id, session_id)
    except Exception:
        log.warning(
            "conv_summary_load_failed_returning_none",
            user_id=user_id,
            session_id=session_id,
            exc_info=True,
        )
        return None

    # Cache both hit (Some) and miss (None) — both states are
    # informative to subsequent turns until a writer invalidates.
    _SUMMARY_CACHE[key] = _SummaryCacheEntry(
        value=loaded, fetched_at_monotonic=time.monotonic(),
    )
    return _maybe_truncate(loaded, excerpt_chars)


def _maybe_truncate(
    summary: StoredConversationSummary | None,
    excerpt_chars: int,
) -> StoredConversationSummary | None:
    """PR 10 — return a shallow copy with ``summary_text`` truncated
    when ``excerpt_chars > 0``. Pydantic's ``model_copy(update=...)``
    keeps every other field (anchors, version, etc.) intact."""
    if summary is None or excerpt_chars <= 0:
        return summary
    if len(summary.summary_text) <= excerpt_chars:
        return summary
    return summary.model_copy(
        update={"summary_text": summary.summary_text[:excerpt_chars]},
    )


# ---------- Trigger path (sync decision + async work) --------------------


def _split_turns_by_summary(
    history: list[ContextualMessage],
    existing: StoredConversationSummary | None,
) -> tuple[list[ContextualMessage], list[ContextualMessage]]:
    """Partition history into (already_summarised, raw_after_summary)
    using the timestamp cursor on the existing summary.

    Turns with no timestamp_ms are treated as PRE-summary (legacy
    rows) so they survive the partition; they're not re-summarised.
    """
    if existing is None:
        return [], list(history)
    cutoff = existing.covered_through_timestamp
    summarised: list[ContextualMessage] = []
    raw: list[ContextualMessage] = []
    for m in history:
        ts = m.timestamp_ms if m.timestamp_ms is not None else 0
        if ts <= cutoff:
            summarised.append(m)
        else:
            raw.append(m)
    return summarised, raw


def _should_trigger(
    *,
    history: list[ContextualMessage],
    existing: StoredConversationSummary | None,
) -> tuple[bool, list[ContextualMessage]]:
    """Decide if a new rolling update is warranted, and return the
    turns the update should absorb.

    Returns ``(trigger, turns_to_absorb)``. ``turns_to_absorb`` is
    the slice of history older than the last RECENT_TURNS_TO_KEEP_RAW
    that's NOT already in the existing summary.
    """
    if len(history) <= HISTORY_TURNS_BEFORE_SUMMARY:
        return False, []

    # Target: keep the last RECENT_TURNS_TO_KEEP_RAW raw; everything
    # else should be in the summary.
    head_count = len(history) - RECENT_TURNS_TO_KEEP_RAW
    target_head = history[:head_count]

    if existing is None:
        # No prior summary; absorb the whole target head.
        return True, target_head

    # We have a prior summary. Compute which target-head turns AREN'T
    # already covered by it.
    cutoff = existing.covered_through_timestamp
    new_to_absorb = [
        m for m in target_head
        if (m.timestamp_ms is None or m.timestamp_ms > cutoff)
    ]
    if not new_to_absorb:
        return False, []
    return True, new_to_absorb


async def _run_summary_task(
    *,
    user_id: str,
    session_id: str,
    existing: StoredConversationSummary | None,
    turns_to_absorb: list[ContextualMessage],
    history_total: int,
) -> None:
    """The async body of the background task. Runs the summariser,
    writes the result. Exceptions are logged and swallowed — the
    next live-AI call will retry the trigger if the threshold is
    still crossed."""
    try:
        prior = existing.summary_text if existing else None
        prior_count = existing.covered_turn_count if existing else 0
        new_count = prior_count + len(turns_to_absorb)
        target = target_tokens_for_coverage(new_count)

        summary, _anchors, speaker_fingerprint, actual_tokens = await summarise(
            prior_summary=prior,
            new_turns=turns_to_absorb,
            target_tokens=target,
        )

        # Compute the cursor: the latest turn we just absorbed sets
        # the new covered_through_timestamp.
        timestamps = [
            t.timestamp_ms for t in turns_to_absorb
            if t.timestamp_ms is not None
        ]
        new_through_ts = max(timestamps) if timestamps else int(time.time() * 1000)

        # PR 19 — persist the speaker fingerprint alongside the
        # summary. When the summariser returned an empty list (early
        # turns lack signal) carry the prior fingerprint forward so
        # the live AI doesn't lose the persona that was already
        # established. None signals the repository to leave whatever
        # was on the DDB row in place.
        if speaker_fingerprint:
            fingerprint_to_persist: list[str] | None = speaker_fingerprint
        elif existing is not None and existing.speaker_fingerprint:
            fingerprint_to_persist = existing.speaker_fingerprint
        else:
            fingerprint_to_persist = None

        settings = get_settings()
        await upsert_conversation_summary(
            user_id=user_id,
            session_id=session_id,
            summary_text=summary,
            covered_through_timestamp=new_through_ts,
            covered_turn_count=new_count,
            target_tokens=target,
            actual_token_count=actual_tokens,
            model_id=settings.bedrock_primary_model_id,
            expected_prior_version=existing.version if existing else 0,
            speaker_fingerprint=fingerprint_to_persist,
        )

        # Drop the cached entry so the next live-AI turn re-reads
        # the freshly-written summary from DDB.
        invalidate_summary_cache(user_id, session_id)

        log.info(
            "conv_summary_background_task_done",
            user_id=user_id,
            session_id=session_id,
            history_total=history_total,
            absorbed=len(turns_to_absorb),
            new_covered_turn_count=new_count,
        )
    except Exception:
        log.warning(
            "conv_summary_background_task_failed",
            user_id=user_id,
            session_id=session_id,
            exc_info=True,
        )
    finally:
        _INFLIGHT.pop(_key(user_id, session_id), None)


async def maybe_trigger_summary_update(
    *,
    history: list[ContextualMessage],
    user_id: str,
    session_id: str,
) -> bool:
    """Decide and fire-and-forget. Returns True iff a background task
    was started this call.

    Safe to call on every live-AI invocation — internal guard
    short-circuits below-threshold cases without any DDB read; the
    in-flight registry deduplicates concurrent triggers.
    """
    if len(history) <= HISTORY_TURNS_BEFORE_SUMMARY:
        return False

    key = _key(user_id, session_id)
    if key in _INFLIGHT and not _INFLIGHT[key].done():
        # Another call's background task is still running. Skip.
        return False

    # Read existing summary state.
    try:
        existing = await get_conversation_summary(user_id, session_id)
    except Exception:
        log.warning(
            "conv_summary_trigger_load_failed_skipping",
            user_id=user_id,
            session_id=session_id,
            exc_info=True,
        )
        return False

    trigger, turns_to_absorb = _should_trigger(
        history=history, existing=existing,
    )
    if not trigger or not turns_to_absorb:
        return False

    task = asyncio.create_task(
        _run_summary_task(
            user_id=user_id,
            session_id=session_id,
            existing=existing,
            turns_to_absorb=turns_to_absorb,
            history_total=len(history),
        ),
    )
    _INFLIGHT[key] = task
    # WHY A DETACHED TASK IS SAFE *HERE*, unlike elsewhere in this service.
    #
    # We run behind the AWS Lambda Web Adapter, which freezes the execution
    # environment the instant the HTTP response completes — so a task created
    # AFTER the response is suspended mid-flight and may never resume. That bug
    # was real and measured twice today (station harvesting, and resolution
    # re-verification: 30 index hits in 24h, zero re-verifications), and both
    # were fixed by awaiting.
    #
    # This one is different, and the difference is WHEN it is scheduled: both
    # callers (`live_ai/router.py`, `chats/router.py`) fire it at the START of a
    # turn and then spend seconds streaming an LLM response. The task runs
    # concurrently with that stream, so it has the whole turn to finish rather
    # than racing a freeze. Awaiting it instead would put a Bedrock round-trip
    # directly in front of the user's first token.
    #
    # The rule, if this moves: a detached task is safe only while the response
    # is still streaming. Scheduled after the last byte, it is lost.
    log.info(
        "conv_summary_background_task_started",
        user_id=user_id,
        session_id=session_id,
        history_total=len(history),
        absorbing=len(turns_to_absorb),
    )
    return True


__all__ = [
    "load_summary_for_prompt",
    "maybe_trigger_summary_update",
]
