"""Repository-layer tests — pinpoint the partial-write contract.

The whole point of the A2 redo was to prove that Python can write a
DDB row that ALSO has Java writers without clobbering the Java-owned
fields (ShareableHash, PngS3Key, PngGeneratedAt, PublicShareEnabled,
ViewCount). These tests assert that property at the only place it
matters — the UpdateExpression sent to DDB.

We mock ``hearqa_ai.shared.dynamodb.update_item`` and inspect the
arguments. That's the smallest hermetic boundary that proves we
emit a partial write, not a full ``put_item``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.summary import repository


@pytest.mark.asyncio
async def test_upsert_summary_emits_partial_update_expression() -> None:
    """The UpdateExpression must SET only the camelCase content fields.
    A full put_item or a SET clause that names a PascalCase share
    field would silently corrupt Java's share lifecycle."""
    captured: dict[str, object] = {}

    async def _spy(pk, sk, *, update_expression, expression_attribute_values, **kwargs):
        captured["pk"] = pk
        captured["sk"] = sk
        captured["expr"] = update_expression
        captured["values"] = expression_attribute_values
        return {}

    with patch("hearqa_ai.summary.repository.update_item", side_effect=_spy):
        await repository.upsert_summary(
            user_id="u1",
            session_id="s1",
            template="interview",
            subject="prep",
            language="en-US",
            summary_json='{"keyPoints":[]}',
            session_duration_minutes=42,
        )

    expr = str(captured["expr"])
    # MUST be a SET, not a PUT.
    assert expr.startswith("SET ")
    # MUST mention the content fields by their camelCase names.
    for field in (
        "sessionId",
        "userId",
        "template",
        "summary",
        "generatedAt",
        "language",
        "subject",
        "sessionDurationMinutes",
    ):
        assert f"{field} = :" in expr, f"missing {field} in UpdateExpression"
    # MUST NOT mention the Java-owned PascalCase share fields.
    for forbidden in (
        "ShareableHash",
        "PngS3Key",
        "PngGeneratedAt",
        "PublicShareEnabled",
        "ViewCount",
    ):
        assert forbidden not in expr, (
            f"UpdateExpression names {forbidden} — would clobber Java's share lifecycle"
        )


@pytest.mark.asyncio
async def test_upsert_summary_pk_sk_match_java_pattern() -> None:
    captured: dict[str, object] = {}

    async def _spy(pk, sk, **kwargs):
        captured["pk"] = pk
        captured["sk"] = sk
        return {}

    with patch("hearqa_ai.summary.repository.update_item", side_effect=_spy):
        await repository.upsert_summary(
            user_id="alice",
            session_id="abc-123",
            template="interview",
            subject=None,
            language="en-US",
            summary_json='{}',
            session_duration_minutes=None,
        )

    assert captured["pk"] == "USER#alice"
    assert captured["sk"] == "SUMMARY#abc-123"


@pytest.mark.asyncio
async def test_upsert_summary_omits_subject_when_none() -> None:
    """Optional fields stay out of the UpdateExpression entirely when
    not provided. SETting a field to None / null in DDB would either
    fail (DynamoDB does not allow null) or overwrite a legacy value."""
    captured: dict[str, object] = {}

    async def _spy(pk, sk, *, update_expression, expression_attribute_values, **kwargs):
        captured["expr"] = update_expression
        captured["values"] = expression_attribute_values
        return {}

    with patch("hearqa_ai.summary.repository.update_item", side_effect=_spy):
        await repository.upsert_summary(
            user_id="u",
            session_id="s",
            template="interview",
            subject=None,
            language="en-US",
            summary_json='{}',
            session_duration_minutes=None,
        )

    expr = str(captured["expr"])
    assert "subject" not in expr
    assert "sessionDurationMinutes" not in expr


@pytest.mark.asyncio
async def test_enforce_user_cap_below_threshold_does_not_delete() -> None:
    with patch(
        "hearqa_ai.summary.repository.query_by_pk_with_sk_prefix",
        new=AsyncMock(return_value=[{"SK": "SUMMARY#a", "generatedAt": 1}]),
    ), patch(
        "hearqa_ai.summary.repository.delete_item",
        new=AsyncMock(),
    ) as mock_delete:
        await repository.enforce_user_cap("u1")
    mock_delete.assert_not_awaited()


@pytest.mark.asyncio
async def test_enforce_user_cap_above_threshold_deletes_oldest() -> None:
    """When count >= 500, the oldest row (lowest generatedAt) is
    deleted. Matches the Java path which deleted exactly one row per
    over-cap write."""
    rows = [
        {"SK": f"SUMMARY#sess-{i}", "generatedAt": 1_000_000 + i}
        for i in range(repository.SUMMARY_USER_CAP)
    ]
    # Inject a legacy row with no generatedAt → sorts to oldest.
    rows.insert(0, {"SK": "SUMMARY#legacy", "generatedAt": None})

    captured_delete: dict[str, str] = {}

    async def _spy(pk: str, sk: str) -> None:
        captured_delete["pk"] = pk
        captured_delete["sk"] = sk

    with patch(
        "hearqa_ai.summary.repository.query_by_pk_with_sk_prefix",
        new=AsyncMock(return_value=rows),
    ), patch(
        "hearqa_ai.summary.repository.delete_item",
        side_effect=_spy,
    ):
        await repository.enforce_user_cap("u1")

    assert captured_delete["pk"] == "USER#u1"
    assert captured_delete["sk"] == "SUMMARY#legacy"
