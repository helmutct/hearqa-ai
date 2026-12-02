"""D5 service-layer orchestration tests.

The summariser + repository are mocked; we assert:

  - Below threshold (≤20 turns) → no DDB read, no task fired.
  - At threshold with no prior summary → fires task absorbing
    (history − last 10) turns.
  - With prior summary covering some turns → fires task absorbing
    only the NEWLY un-covered turns.
  - With prior summary covering up to the last-10 line → no work.
  - Concurrent calls for same session → only one task fires.
  - Load-path returns None on DDB error (doesn't crash the live-AI
    fire).
  - Trigger-path swallows summariser errors (logs + skips, next
    call retries).
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.live_ai.schemas import ContextualMessage
from hearqa_ai.memory.schemas import (
    RECENT_TURNS_TO_KEEP_RAW,
    StoredConversationSummary,
)
from hearqa_ai.memory.service import (
    _INFLIGHT,
    load_summary_for_prompt,
    maybe_trigger_summary_update,
)


def setup_function() -> None:
    """Each test starts with a clean in-flight registry."""
    _INFLIGHT.clear()


def _hist(n: int, base_ts: int = 1_000_000) -> list[ContextualMessage]:
    """Build n turns with monotonic timestamps. Alternates user / assistant."""
    return [
        ContextualMessage(
            role="user" if i % 2 == 0 else "assistant",
            content=f"turn {i} content goes here",
            timestamp_ms=base_ts + i * 1000,
            importance=5,
        )
        for i in range(n)
    ]


# ---- Load path -------------------------------------------------------------


@pytest.mark.asyncio
async def test_load_returns_none_on_ddb_error() -> None:
    """Best-effort load — the live-AI fire is more valuable than the
    summary, so a DDB blip means 'no summary this turn'."""
    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(side_effect=RuntimeError("ddb down")),
    ):
        out = await load_summary_for_prompt("u1", "s1")
    assert out is None


@pytest.mark.asyncio
async def test_load_returns_summary_when_present() -> None:
    canned = StoredConversationSummary(
        user_id="u",
        session_id="s",
        summary_text="some summary",
        covered_through_timestamp=1000,
        covered_turn_count=10,
        target_tokens=300,
        actual_token_count=290,
        summarised_at=2000,
        version=1,
        model_id="m",
    )
    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(return_value=canned),
    ):
        out = await load_summary_for_prompt("u1", "s1")
    assert out is canned


# ---- Threshold ------------------------------------------------------------


@pytest.mark.asyncio
async def test_below_threshold_no_ddb_no_task() -> None:
    """≤20 turns: short-circuit before any DDB read OR task fire."""
    history = _hist(15)
    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(),
    ) as mock_get, patch(
        "hearqa_ai.memory.service.summarise", new=AsyncMock(),
    ) as mock_summ:
        triggered = await maybe_trigger_summary_update(
            history=history, user_id="u1", session_id="s1",
        )
    assert triggered is False
    mock_get.assert_not_awaited()
    mock_summ.assert_not_awaited()


@pytest.mark.asyncio
async def test_at_threshold_no_prior_summary_fires_task() -> None:
    """22 turns, no prior summary: should absorb 22-10=12 turns.

    We patch the summariser to track invocation; we don't wait on
    the task itself (fire-and-forget contract). Instead we let the
    task run to completion by yielding control once."""
    history = _hist(22)

    summarise_call_args: list[Any] = []

    async def _capture(*, prior_summary, new_turns, target_tokens):
        summarise_call_args.append({
            "prior": prior_summary,
            "new_turn_count": len(new_turns),
            "target": target_tokens,
        })
        return "summary text", [], 250

    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.memory.service.summarise", side_effect=_capture,
    ), patch(
        "hearqa_ai.memory.service.upsert_conversation_summary",
        new=AsyncMock(return_value=1),
    ):
        triggered = await maybe_trigger_summary_update(
            history=history, user_id="u1", session_id="s1",
        )
        # Yield to the event loop so the background task can finish.
        await asyncio.sleep(0)
        # Also explicitly wait for the spawned task if it's still running.
        for task in list(_INFLIGHT.values()):
            await task

    assert triggered is True
    assert len(summarise_call_args) == 1
    assert summarise_call_args[0]["prior"] is None
    # 22 - 10 (keep raw) = 12 turns absorbed.
    assert summarise_call_args[0]["new_turn_count"] == 22 - RECENT_TURNS_TO_KEEP_RAW


@pytest.mark.asyncio
async def test_with_prior_summary_absorbs_only_new_turns() -> None:
    """Prior summary covers turns 1-10. Now we have 25 turns total
    (so 15 'should be covered' = 25 - 10). Already-covered: 10.
    New to absorb: 5."""
    history = _hist(25)
    prior = StoredConversationSummary(
        user_id="u",
        session_id="s",
        summary_text="earlier turns",
        covered_through_timestamp=history[9].timestamp_ms,  # type: ignore[arg-type]
        covered_turn_count=10,
        target_tokens=300,
        actual_token_count=290,
        summarised_at=1000,
        version=1,
        model_id="m",
    )

    absorbed_counts: list[int] = []

    async def _capture(*, prior_summary, new_turns, target_tokens):
        absorbed_counts.append(len(new_turns))
        return "rolled-forward summary", [], 400

    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(return_value=prior),
    ), patch(
        "hearqa_ai.memory.service.summarise", side_effect=_capture,
    ), patch(
        "hearqa_ai.memory.service.upsert_conversation_summary",
        new=AsyncMock(return_value=2),
    ):
        triggered = await maybe_trigger_summary_update(
            history=history, user_id="u1", session_id="s1",
        )
        await asyncio.sleep(0)
        for task in list(_INFLIGHT.values()):
            await task

    assert triggered is True
    assert absorbed_counts == [5]


@pytest.mark.asyncio
async def test_prior_summary_already_covers_eligible_window_no_op() -> None:
    """Prior summary already covers up to history.length - 10. No
    work to do; trigger returns False without firing summariser."""
    history = _hist(22)
    # Prior already covers turns 0..11 (so 12 turns; 22 - 10 = 12 head).
    prior = StoredConversationSummary(
        user_id="u",
        session_id="s",
        summary_text="covers everything older than last 10",
        covered_through_timestamp=history[11].timestamp_ms,  # type: ignore[arg-type]
        covered_turn_count=12,
        target_tokens=400,
        actual_token_count=380,
        summarised_at=1000,
        version=2,
        model_id="m",
    )

    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(return_value=prior),
    ), patch(
        "hearqa_ai.memory.service.summarise", new=AsyncMock(),
    ) as mock_summ:
        triggered = await maybe_trigger_summary_update(
            history=history, user_id="u1", session_id="s1",
        )

    assert triggered is False
    mock_summ.assert_not_awaited()


# ---- In-flight deduplication ----------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_calls_for_same_session_dedup() -> None:
    """Two near-simultaneous live-AI calls for the same session
    shouldn't BOTH fire the summariser. The in-flight registry
    catches the second one."""
    history = _hist(22)

    summ_started = asyncio.Event()
    summ_should_finish = asyncio.Event()
    summ_calls = 0

    async def _slow(*, prior_summary, new_turns, target_tokens):
        nonlocal summ_calls
        summ_calls += 1
        summ_started.set()
        await summ_should_finish.wait()
        return "x", [], 100

    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.memory.service.summarise", side_effect=_slow,
    ), patch(
        "hearqa_ai.memory.service.upsert_conversation_summary",
        new=AsyncMock(return_value=1),
    ):
        # Call 1: fires task.
        t1 = await maybe_trigger_summary_update(
            history=history, user_id="u1", session_id="s1",
        )
        await summ_started.wait()

        # Call 2 (concurrent): should NOT fire — sees in-flight task.
        t2 = await maybe_trigger_summary_update(
            history=history, user_id="u1", session_id="s1",
        )

        # Let task complete.
        summ_should_finish.set()
        for task in list(_INFLIGHT.values()):
            await task

    assert t1 is True
    assert t2 is False
    assert summ_calls == 1


# ---- Summariser failure handling ------------------------------------------


@pytest.mark.asyncio
async def test_summariser_failure_logs_and_continues_no_write() -> None:
    """A Haiku outage during summary computation must not 5xx the
    live-AI fire. The task swallows the exception, no row gets
    written, the next trigger will retry."""
    history = _hist(22)

    with patch(
        "hearqa_ai.memory.service.get_conversation_summary",
        new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.memory.service.summarise",
        new=AsyncMock(side_effect=RuntimeError("haiku down")),
    ), patch(
        "hearqa_ai.memory.service.upsert_conversation_summary",
        new=AsyncMock(),
    ) as mock_write:
        triggered = await maybe_trigger_summary_update(
            history=history, user_id="u1", session_id="s1",
        )
        await asyncio.sleep(0)
        for task in list(_INFLIGHT.values()):
            await task

    # Trigger fired (returned True), but the write never happened
    # because summarise raised.
    assert triggered is True
    mock_write.assert_not_awaited()
