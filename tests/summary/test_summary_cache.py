"""Tests for the in-process conversation summary cache (Phase 3).

Locks the behaviour:
- First ``load_summary_for_prompt`` call per session fetches from DDB.
- Subsequent calls within the TTL return cached value without DDB I/O.
- ``invalidate_summary_cache`` drops the entry so the next call re-reads.
- Both ``None`` (no summary yet) and ``Some(summary)`` are cached — a
  cached miss prevents repeat DDB calls when sessions don't yet have a
  summary.
- TTL expiry forces a re-read.
- Distinct sessions have independent cache entries.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.memory import service as service_module
from hearqa_ai.memory.schemas import StoredConversationSummary
from hearqa_ai.memory.service import (
    clear_summary_cache,
    invalidate_summary_cache,
    load_summary_for_prompt,
)


def _summary(text: str = "rolled-up so far") -> StoredConversationSummary:
    return StoredConversationSummary(
        user_id="u1",
        session_id="s1",
        summary_text=text,
        covered_through_timestamp=1_000_000,
        covered_turn_count=10,
        target_tokens=400,
        actual_token_count=380,
        model_id="us.anthropic.claude-haiku-4-5-20251001-v1:0",
        version=1,
        summarised_at=1_000_000,
    )


@pytest.fixture(autouse=True)
def _reset_cache():
    clear_summary_cache()
    yield
    clear_summary_cache()


@pytest.mark.asyncio
async def test_first_call_fetches_from_ddb():
    mock = AsyncMock(return_value=_summary())
    with patch.object(service_module, "get_conversation_summary", mock):
        result = await load_summary_for_prompt("u1", "s1")

    assert mock.await_count == 1
    assert result is not None
    assert result.summary_text == "rolled-up so far"


@pytest.mark.asyncio
async def test_second_call_returns_cached():
    mock = AsyncMock(return_value=_summary())
    with patch.object(service_module, "get_conversation_summary", mock):
        first = await load_summary_for_prompt("u1", "s1")
        second = await load_summary_for_prompt("u1", "s1")
        third = await load_summary_for_prompt("u1", "s1")

    assert mock.await_count == 1
    assert first is second is third


@pytest.mark.asyncio
async def test_cached_miss_avoids_repeat_ddb_calls():
    """A session with no summary yet should still be cached as None so
    we don't pound DDB on every turn."""
    mock = AsyncMock(return_value=None)
    with patch.object(service_module, "get_conversation_summary", mock):
        first = await load_summary_for_prompt("u1", "s1")
        second = await load_summary_for_prompt("u1", "s1")

    assert mock.await_count == 1
    assert first is None
    assert second is None


@pytest.mark.asyncio
async def test_invalidation_forces_refetch():
    mock = AsyncMock(side_effect=[
        _summary("v1"),
        _summary("v2"),
    ])
    with patch.object(service_module, "get_conversation_summary", mock):
        first = await load_summary_for_prompt("u1", "s1")
        invalidate_summary_cache("u1", "s1")
        second = await load_summary_for_prompt("u1", "s1")

    assert mock.await_count == 2
    assert first is not None and first.summary_text == "v1"
    assert second is not None and second.summary_text == "v2"


@pytest.mark.asyncio
async def test_ttl_expiry_forces_refetch():
    mock = AsyncMock(side_effect=[_summary("v1"), _summary("v2")])
    with patch.object(service_module, "get_conversation_summary", mock):
        await load_summary_for_prompt("u1", "s1")
        # Reach into the cache and age the entry past TTL.
        entry = service_module._SUMMARY_CACHE[("u1", "s1")]
        entry.fetched_at_monotonic = (
            time.monotonic() - (service_module._CONV_SUMMARY_CACHE_TTL_SECONDS + 1)
        )
        second = await load_summary_for_prompt("u1", "s1")

    assert mock.await_count == 2
    assert second is not None and second.summary_text == "v2"


@pytest.mark.asyncio
async def test_distinct_sessions_have_independent_entries():
    mock = AsyncMock(side_effect=[_summary("s1"), _summary("s2")])
    with patch.object(service_module, "get_conversation_summary", mock):
        r1 = await load_summary_for_prompt("u1", "s1")
        r2 = await load_summary_for_prompt("u1", "s2")
        # Second call to s1 should hit cache (not the second mock).
        r1b = await load_summary_for_prompt("u1", "s1")

    assert mock.await_count == 2
    assert r1 is not None and r1.summary_text == "s1"
    assert r2 is not None and r2.summary_text == "s2"
    assert r1 is r1b


@pytest.mark.asyncio
async def test_load_failure_does_not_poison_cache():
    """If DDB raises, return None but do NOT cache the failure — the
    next call should retry (transient error scenario)."""
    mock = AsyncMock(side_effect=[RuntimeError("ddb hiccup"), _summary()])
    with patch.object(service_module, "get_conversation_summary", mock):
        first = await load_summary_for_prompt("u1", "s1")
        second = await load_summary_for_prompt("u1", "s1")

    assert first is None
    assert second is not None
    # Both calls reached DDB — the error was not cached.
    assert mock.await_count == 2
