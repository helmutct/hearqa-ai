"""Client for Java's `GET /api/sessions/{id}/ai-precheck` endpoint.

Called from the live-AI streaming router on every request, BEFORE we
burn a Bedrock token. The Java service is authoritative on:

- The pre-launch maintenance gate (also checked Python-side as a mirror).
- Daily AI budget (`AiBudgetGuard`).
- Per-session AI cap (`session.maxRequests`).
- Session terminal-state check.

Cost without cache: ~213 ms p50 / 300 ms p95 against the API Gateway →
Java Lambda hop (measured via PerfHUD, not the 30 ms claim from a
previous docstring). At 1 + n turns per session this dominates the
per-turn server-time budget after Bedrock and prompt build.

With the in-process cache (`cached_ai_precheck`), only the first AI
turn per session pays the Java round-trip; subsequent turns return
from memory in < 1 ms while a local decrement keeps the daily budget
counter honest. Java's `POST /api/sessions/{id}/record-ai` remains the
canonical accounting source — the cache is hot-path optimization, not
ground truth.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from typing import Literal

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import HearqaAiError

log = get_logger(__name__)


class PrecheckDenied(HearqaAiError):
    """Java's precheck endpoint returned `allowed=false`.

    Reason carries through to the SSE error envelope so the frontend can
    render the right modal (limit-reached, session-expired, maintenance,
    etc.) without a second round-trip.
    """

    error_code = "PRECHECK_DENIED"
    http_status = 402  # LIM_001-shaped — central frontend interceptor handles it
    user_message = "AI pre-check denied"


class PrecheckUpstreamError(HearqaAiError):
    """Java's precheck endpoint was unreachable or returned a 5xx.

    On upstream failure we **deny the request** rather than fail-open.
    Quality over availability: an outage on the budget-check shouldn't
    let abusive traffic blow through to Bedrock.
    """

    error_code = "PRECHECK_UNAVAILABLE"
    http_status = 503
    user_message = "Pre-check upstream unavailable"


@dataclass(frozen=True)
class PrecheckResult:
    allowed: bool
    reason: Literal[
        "AI_BUDGET_EXHAUSTED",
        "SESSION_TERMINAL",
        "SESSION_NOT_FOUND",
        "SESSION_AI_CAP",
        "MAINTENANCE_MODE",
        "UPSTREAM_ERROR",
    ] | None
    remaining_ai_calls_today: int | None
    session_status: str
    maintenance_gate_passed: bool


# Module-level shared client. Connection pool is reused across warm-Lambda
# invocations. Timeout chosen to keep the precheck under 5 % of typical
# stream latency.
_PRECHECK_TIMEOUT = httpx.Timeout(connect=2.0, read=3.0, write=2.0, pool=2.0)


# ===== In-process session-scoped cache =====
#
# Keyed by ``session_id``. Survives across warm-Lambda invocations on
# the same container. PC=1 + single-container assumption means we don't
# need cross-instance coherence — Java's ``record-ai`` reconciles
# anything stale at session end.

_CACHE_TTL_SECONDS = 600.0  # 10 minutes; see plan for rationale


@dataclass
class _CacheEntry:
    result: PrecheckResult
    fetched_at_monotonic: float


_cache: dict[str, _CacheEntry] = {}
_cache_lock = asyncio.Lock()


def _is_stale(entry: _CacheEntry, now_monotonic: float) -> bool:
    return (now_monotonic - entry.fetched_at_monotonic) >= _CACHE_TTL_SECONDS


def invalidate_precheck_cache(session_id: str) -> None:
    """Drop the cached entry for one session. Called after backend events
    that change session state in ways the local decrement can't track —
    pause, terminate, externally-recorded usage that we didn't fire."""
    _cache.pop(session_id, None)


def clear_precheck_cache() -> None:
    """Empty the entire cache. Tests use this; production never should."""
    _cache.clear()


async def cached_ai_precheck(
    session_id: str,
    authorization_header: str,
) -> PrecheckResult:
    """Cached wrapper around :func:`ai_precheck`.

    First call per session (or first call after expiry / hard
    invalidation) fetches from Java and stores in the in-process cache.
    Subsequent calls within the TTL window:
      - decrement ``remaining_ai_calls_today`` locally (predictive)
      - return the cached :class:`PrecheckResult` without I/O

    Hard re-fetch is triggered when any of the following are true:
      - no entry in cache
      - entry's TTL has elapsed
      - cached ``remaining_ai_calls_today`` would drop to 0 — we need
        Java's authoritative answer before denying the call
      - cached ``session_status != "ACTIVE"`` — terminal-state check is
        only safe when Java has confirmed it recently

    On Java errors (transport / 5xx) the underlying
    :func:`ai_precheck` raises :class:`PrecheckUpstreamError`; the
    caller treats that as fail-closed exactly like today.
    """
    now = time.monotonic()
    async with _cache_lock:
        entry = _cache.get(session_id)
        # PENDING and ACTIVE are both non-terminal states Java's
        # precheck endpoint passes through; treat both as cache-eligible.
        # `remaining_ai_calls_today` semantics from Java:
        #   None  → field absent (shouldn't happen for success)
        #   -1    → uncapped (plan limit < 0); never decrement, always hit
        #    0    → exhausted (Java would have returned AI_BUDGET_EXHAUSTED
        #          before this branch, but defend against the race)
        #   N>0   → finite remaining; cache-hit only when N > 1 so the
        #          last quota call goes to Java for authoritative deny
        remaining = entry.result.remaining_ai_calls_today if entry else None
        remaining_ok = (
            remaining is None
            or remaining < 0  # uncapped sentinel
            or remaining > 1
        )
        cache_hit_eligible = (
            entry is not None
            and not _is_stale(entry, now)
            and entry.result.session_status in ("ACTIVE", "PENDING")
            and remaining_ok
        )
        if cache_hit_eligible and entry is not None:
            # Predictive decrement: assume this call will succeed and
            # consume one quota. Java's record-ai reconciles at the end
            # of the stream — if Bedrock errors out and the request is
            # never fired, the local counter is one off until the next
            # fresh fetch, which is acceptable for hot-path optimization.
            # Uncapped (-1) and None are pass-through — no decrement.
            current = entry.result.remaining_ai_calls_today
            if current is None or current < 0:
                decremented = current
            else:
                decremented = current - 1
            entry.result = replace(
                entry.result,
                remaining_ai_calls_today=decremented,
            )
            log.debug(
                "precheck_cache_hit",
                session_id=session_id,
                remaining_after_decrement=decremented,
            )
            return entry.result

    # Cache miss / stale / would-cross-zero. Drop lock during the I/O
    # call, then re-acquire to store the fresh result. A second concurrent
    # call for the same session could race here and both will fetch —
    # acceptable, double-fetching costs less than holding the lock during
    # a network round-trip.
    fresh = await ai_precheck(session_id, authorization_header)
    async with _cache_lock:
        _cache[session_id] = _CacheEntry(
            result=fresh,
            fetched_at_monotonic=time.monotonic(),
        )
    log.debug(
        "precheck_cache_miss_fetched",
        session_id=session_id,
        remaining=fresh.remaining_ai_calls_today,
        session_status=fresh.session_status,
    )
    return fresh


async def ai_precheck(
    session_id: str,
    authorization_header: str,
) -> PrecheckResult:
    """Call `GET /api/sessions/{session_id}/ai-precheck` on hearqa-api.

    `authorization_header` is the raw `Authorization: Bearer <jwt>` value
    we already validated locally — Java will re-validate it itself and
    apply the maintenance gate again.

    Raises `PrecheckDenied` on `allowed=false`. Raises
    `PrecheckUpstreamError` on transport / 5xx failures.
    """
    settings = get_settings()
    url = f"{settings.hearqa_api_base_url}/api/sessions/{session_id}/ai-precheck"

    try:
        async with httpx.AsyncClient(timeout=_PRECHECK_TIMEOUT) as client:
            response = await client.get(
                url,
                headers={"Authorization": authorization_header},
            )
    except httpx.HTTPError as e:
        log.warning("precheck_transport_error", url=url, error=str(e))
        raise PrecheckUpstreamError(
            f"Precheck transport failed: {type(e).__name__}"
        ) from e

    if response.status_code == 403:
        # Java enforced the maintenance gate; surface the same code Python
        # uses so the frontend gets one consistent error envelope.
        raise PrecheckDenied("Maintenance mode (Java gate)")

    if response.status_code >= 500:
        log.error(
            "precheck_upstream_5xx",
            url=url,
            status=response.status_code,
            body=response.text[:500],
        )
        raise PrecheckUpstreamError(f"Precheck upstream {response.status_code}")

    if response.status_code != 200:
        log.warning(
            "precheck_unexpected_status",
            url=url,
            status=response.status_code,
            body=response.text[:200],
        )
        raise PrecheckUpstreamError(f"Precheck unexpected {response.status_code}")

    payload = response.json()
    result = PrecheckResult(
        allowed=bool(payload.get("allowed", False)),
        reason=payload.get("reason"),
        remaining_ai_calls_today=payload.get("remainingAiCallsToday"),
        session_status=str(payload.get("sessionStatus", "UNKNOWN")),
        maintenance_gate_passed=bool(payload.get("maintenanceGatePassed", False)),
    )

    if not result.allowed:
        log.info(
            "precheck_denied",
            session_id=session_id,
            reason=result.reason,
            session_status=result.session_status,
        )
        # Map specific reasons to error_code values the central frontend
        # interceptor knows how to handle.
        denied = PrecheckDenied(f"Precheck denied: {result.reason}")
        denied.metadata = {
            "reason": result.reason,
            "remaining_ai_calls_today": result.remaining_ai_calls_today,
            "session_status": result.session_status,
        }
        raise denied

    return result


# ===== User-scoped daily-budget pre-check (session-less chat path) =====
#
# The general Adi chat (/v1/chats/{id}/messages) has no session, so it can't
# use the session-keyed precheck above. It calls Java's user-scoped
# /api/users/ai-budget-precheck before streaming, so the per-tier daily HARD
# call/$ cap (AiBudgetGuard.budgetState) blocks a scripted caller before any
# Bedrock spend. Cached briefly per user to avoid a Java round-trip on every
# turn. FAILS OPEN on any error — a guard hiccup must never block a real user.


@dataclass(frozen=True)
class BudgetPrecheck:
    allowed: bool
    reason: str | None
    remaining_calls_today: int | None
    # Backend entitlement for the real-time Live copilot (live_audio /
    # live_visual). True = Advanced plan or active Advanced Pass. None when the
    # field is absent (old Java, or the fail-open `{"allowed": true}` path) —
    # callers must treat None as "don't block" (fail open), only an explicit
    # False denies. This is the sole server-side Live gate on the chat path.
    can_use_copilot: bool | None = None


_BUDGET_CACHE_TTL_SECONDS = 60.0  # short: re-check the daily cap ~every minute
_budget_cache: dict[str, tuple[BudgetPrecheck, float]] = {}


def clear_budget_cache() -> None:
    """Tests only."""
    _budget_cache.clear()


async def cached_budget_precheck(
    user_key: str, authorization_header: str
) -> BudgetPrecheck:
    """Cached per-user daily-budget pre-check. Returns allowed=True on any
    error (fail open)."""
    now = time.monotonic()
    entry = _budget_cache.get(user_key)
    if entry is not None and (now - entry[1]) < _BUDGET_CACHE_TTL_SECONDS:
        return entry[0]
    result = await _budget_precheck(authorization_header)
    _budget_cache[user_key] = (result, time.monotonic())
    return result


async def _budget_precheck(authorization_header: str) -> BudgetPrecheck:
    settings = get_settings()
    url = f"{settings.hearqa_api_base_url}/api/users/ai-budget-precheck"
    try:
        async with httpx.AsyncClient(timeout=_PRECHECK_TIMEOUT) as client:
            response = await client.get(
                url, headers={"Authorization": authorization_header}
            )
    except httpx.HTTPError as e:
        log.warning("budget_precheck_transport_error", error=str(e))
        return BudgetPrecheck(True, None, None)  # fail open

    if response.status_code != 200:
        # Maintenance (403) is already enforced upstream by validate_jwt; any
        # non-200 here → fail open rather than block a legitimate chat.
        return BudgetPrecheck(True, None, None)

    try:
        payload = response.json()
    except Exception:
        return BudgetPrecheck(True, None, None)

    allowed = bool(payload.get("allowed", True))
    if not allowed:
        log.info("budget_precheck_denied", reason=payload.get("reason"))
    # Absent ⇒ None (fail open for Live gating); present ⇒ explicit bool.
    raw_copilot = payload.get("canUseCopilot")
    return BudgetPrecheck(
        allowed=allowed,
        reason=payload.get("reason"),
        remaining_calls_today=payload.get("remainingCallsToday"),
        can_use_copilot=None if raw_copilot is None else bool(raw_copilot),
    )
