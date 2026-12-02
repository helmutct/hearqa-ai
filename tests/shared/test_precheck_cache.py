"""Tests for the in-process precheck cache (Phase 1).

Locks the behaviour described in the docstring of ``cached_ai_precheck``:
- First call per session populates the cache via ``ai_precheck``.
- Subsequent calls within the TTL return cached + decrement locally.
- TTL expiry forces a fresh fetch.
- Cached ``remaining_ai_calls_today <= 1`` forces a fresh fetch (so we
  don't deny based on a stale local counter near the cap).
- ``session_status != ACTIVE`` forces a fresh fetch (terminal-state
  check is only valid when authoritative).
- ``invalidate_precheck_cache`` drops one session's entry.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.shared import precheck
from hearqa_ai.shared.precheck import (
    PrecheckResult,
    cached_ai_precheck,
    clear_precheck_cache,
    invalidate_precheck_cache,
)


def _result(
    remaining: int | None = 42,
    session_status: str = "ACTIVE",
    allowed: bool = True,
) -> PrecheckResult:
    return PrecheckResult(
        allowed=allowed,
        reason=None,
        remaining_ai_calls_today=remaining,
        session_status=session_status,
        maintenance_gate_passed=True,
    )


@pytest.fixture(autouse=True)
def _reset_cache():
    clear_precheck_cache()
    yield
    clear_precheck_cache()


@pytest.mark.asyncio
async def test_first_call_fetches_from_java():
    mock = AsyncMock(return_value=_result(remaining=10))
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        result = await cached_ai_precheck("sess1", "Bearer token")

    assert mock.await_count == 1
    assert result.remaining_ai_calls_today == 10


@pytest.mark.asyncio
async def test_second_call_returns_cached_and_decrements():
    mock = AsyncMock(return_value=_result(remaining=10))
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        first = await cached_ai_precheck("sess1", "Bearer t")
        second = await cached_ai_precheck("sess1", "Bearer t")
        third = await cached_ai_precheck("sess1", "Bearer t")

    # Single Java call across three precheck invocations.
    assert mock.await_count == 1
    # Predictive decrement after each cache hit.
    assert first.remaining_ai_calls_today == 10
    assert second.remaining_ai_calls_today == 9
    assert third.remaining_ai_calls_today == 8


@pytest.mark.asyncio
async def test_ttl_expiry_forces_refetch():
    mock = AsyncMock(return_value=_result(remaining=50))
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        await cached_ai_precheck("sess1", "Bearer t")
        # Simulate the cache entry being older than TTL by reaching in.
        entry = precheck._cache["sess1"]
        entry.fetched_at_monotonic = time.monotonic() - (precheck._CACHE_TTL_SECONDS + 1)
        await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 2


@pytest.mark.asyncio
async def test_low_remaining_forces_refetch():
    """When the predicted decrement would cross zero, fall through to
    Java so we never deny based on a possibly-stale local counter."""
    mock = AsyncMock(side_effect=[
        _result(remaining=1),   # one call left per cache
        _result(remaining=0),   # Java says quota exhausted
    ])
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        first = await cached_ai_precheck("sess1", "Bearer t")
        second = await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 2
    assert first.remaining_ai_calls_today == 1
    assert second.remaining_ai_calls_today == 0


@pytest.mark.asyncio
async def test_terminal_session_forces_refetch():
    mock = AsyncMock(side_effect=[
        _result(remaining=10, session_status="PAUSED"),
        _result(remaining=10, session_status="PAUSED"),
    ])
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        await cached_ai_precheck("sess1", "Bearer t")
        await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 2


@pytest.mark.asyncio
async def test_remaining_none_treated_as_unlimited():
    """Sessions on plans without daily caps return ``remaining_ai_calls_today=None``.
    The cache must NOT decrement that to a negative number and must keep
    returning hits within the TTL window."""
    mock = AsyncMock(return_value=_result(remaining=None))
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        first = await cached_ai_precheck("sess1", "Bearer t")
        second = await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 1
    assert first.remaining_ai_calls_today is None
    assert second.remaining_ai_calls_today is None


@pytest.mark.asyncio
async def test_remaining_negative_one_treated_as_unlimited():
    """Java's UserUsage.getRemainingAiRequests() returns -1 for plans where
    aiRequestsLimit < 0 (uncapped). The cache must treat that as unlimited:
    no decrement, always hit, never trigger refetch on "low remaining"."""
    mock = AsyncMock(return_value=_result(remaining=-1))
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        first = await cached_ai_precheck("sess1", "Bearer t")
        second = await cached_ai_precheck("sess1", "Bearer t")
        third = await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 1
    assert first.remaining_ai_calls_today == -1
    assert second.remaining_ai_calls_today == -1
    assert third.remaining_ai_calls_today == -1


@pytest.mark.asyncio
async def test_pending_session_is_cache_eligible():
    """A session that hasn't received its first AI call yet has
    sessionStatus="PENDING" — the precheck endpoint passes both PENDING
    and ACTIVE through, so the cache must accept both."""
    mock = AsyncMock(return_value=_result(remaining=10, session_status="PENDING"))
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        first = await cached_ai_precheck("sess1", "Bearer t")
        second = await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 1
    assert first.remaining_ai_calls_today == 10
    assert second.remaining_ai_calls_today == 9


@pytest.mark.asyncio
async def test_explicit_invalidation_forces_refetch():
    mock = AsyncMock(return_value=_result(remaining=10))
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        await cached_ai_precheck("sess1", "Bearer t")
        invalidate_precheck_cache("sess1")
        await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 2


@pytest.mark.asyncio
async def test_distinct_sessions_have_independent_cache():
    mock = AsyncMock(side_effect=[_result(remaining=10), _result(remaining=20)])
    with patch("hearqa_ai.shared.precheck.ai_precheck", mock):
        r1 = await cached_ai_precheck("sess1", "Bearer t")
        r2 = await cached_ai_precheck("sess2", "Bearer t")
        # Second call to sess1 should hit cache (not the second mock).
        r1b = await cached_ai_precheck("sess1", "Bearer t")

    assert mock.await_count == 2
    assert r1.remaining_ai_calls_today == 10
    assert r2.remaining_ai_calls_today == 20
    assert r1b.remaining_ai_calls_today == 9  # decremented from cached
