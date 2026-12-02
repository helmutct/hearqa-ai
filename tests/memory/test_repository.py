"""D5 repository tests.

Asserts the load/upsert contract + the partial-write discipline
(no PutItem; only the conversation-summary attributes named in
UpdateExpression).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.memory.repository import (
    get_conversation_summary,
    upsert_conversation_summary,
)

# ---- Reads -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_summary_returns_none_when_row_missing() -> None:
    with patch(
        "hearqa_ai.memory.repository.get_item",
        new=AsyncMock(return_value=None),
    ):
        out = await get_conversation_summary("u1", "s1")
    assert out is None


@pytest.mark.asyncio
async def test_get_summary_returns_none_when_row_has_empty_summary_text() -> None:
    """Defensive: a row with no summaryText shouldn't exist, but if
    a manual edit creates one, the loader treats it as no-summary
    rather than crashing on schema validation."""
    with patch(
        "hearqa_ai.memory.repository.get_item",
        new=AsyncMock(return_value={"summaryText": ""}),
    ):
        out = await get_conversation_summary("u1", "s1")
    assert out is None


@pytest.mark.asyncio
async def test_get_summary_hydrates_full_row() -> None:
    row = {
        "summaryText": "user is studying for the AWS Solutions Architect cert.",
        "coveredThroughTimestamp": 1735000000000,
        "coveredTurnCount": 20,
        "targetTokens": 500,
        "actualTokenCount": 423,
        "summarisedAt": 1735000001000,
        "version": 2,
        "modelId": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    }
    with patch(
        "hearqa_ai.memory.repository.get_item",
        new=AsyncMock(return_value=row),
    ):
        out = await get_conversation_summary("u1", "s1")
    assert out is not None
    assert out.summary_text.startswith("user is studying")
    assert out.covered_through_timestamp == 1735000000000
    assert out.covered_turn_count == 20
    assert out.version == 2


# ---- Writes — pin the partial-write contract ------------------------------


@pytest.mark.asyncio
async def test_upsert_uses_partial_update_expression() -> None:
    """The repository must emit a SET UpdateExpression naming only the
    conversation-summary attributes. PutItem semantics would clobber
    any future cross-language writers; we don't expect any today but
    follow the discipline from A2 to keep that option open."""
    captured: dict[str, Any] = {}

    async def _spy(pk, sk, *, update_expression, expression_attribute_values, **kw):
        captured["pk"] = pk
        captured["sk"] = sk
        captured["expr"] = update_expression
        captured["values"] = expression_attribute_values
        return {}

    with patch("hearqa_ai.memory.repository.update_item", side_effect=_spy):
        v = await upsert_conversation_summary(
            user_id="u1",
            session_id="s1",
            summary_text="some summary",
            covered_through_timestamp=1735000000000,
            covered_turn_count=20,
            target_tokens=500,
            actual_token_count=480,
            model_id="us.anthropic.claude-haiku-4-5-20251001-v1:0",
            expected_prior_version=1,
        )
    assert v == 2
    assert captured["pk"] == "USER#u1"
    assert captured["sk"] == "CONV_SUMMARY#s1"
    expr = str(captured["expr"])
    assert expr.startswith("SET ")
    for field in (
        "userId",
        "sessionId",
        "summaryText",
        "coveredThroughTimestamp",
        "coveredTurnCount",
        "targetTokens",
        "actualTokenCount",
        "summarisedAt",
        "version",
        "modelId",
    ):
        assert f"{field} = :" in expr


@pytest.mark.asyncio
async def test_upsert_increments_version_monotonically() -> None:
    """expected_prior_version=N → new version=N+1. Pin so a future
    refactor doesn't break the monotonic invariant."""

    async def _ok(*_a, **_kw):
        return {}

    with patch("hearqa_ai.memory.repository.update_item", side_effect=_ok):
        v1 = await upsert_conversation_summary(
            user_id="u",
            session_id="s",
            summary_text="x",
            covered_through_timestamp=1,
            covered_turn_count=1,
            target_tokens=100,
            actual_token_count=80,
            model_id="m",
            expected_prior_version=0,
        )
        v2 = await upsert_conversation_summary(
            user_id="u",
            session_id="s",
            summary_text="x",
            covered_through_timestamp=1,
            covered_turn_count=1,
            target_tokens=100,
            actual_token_count=80,
            model_id="m",
            expected_prior_version=v1,
        )
    assert v1 == 1
    assert v2 == 2
