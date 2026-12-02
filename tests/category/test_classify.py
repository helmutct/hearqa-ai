"""Tests for hearqa_ai.category.

The Bedrock call itself is mocked at the PydanticAI agent boundary so
the test suite stays hermetic. We assert:

1. Blank/whitespace subjects short-circuit to UNCATEGORIZED with no
   Bedrock call (correctness + cost guard).
2. The router returns the structured response shape verbatim
   (the schema contract Java + frontend will read).
3. PydanticAI surfaces a typed CategoryClassifyResponse to the caller
   (no JSON-from-prose parsing path).

The HTTP router tests were removed with `category/router.py` itself, which
was deleted as dead code (commit a0b1e8b3) — nothing mounted it and no
caller reached it. `classify_subject` is still live and still covered here;
only the endpoint that wrapped it is gone.
"""

from __future__ import annotations

import pytest
from pydantic_ai.models.test import TestModel

from hearqa_ai.category.agent import _build_agent, classify_subject
from hearqa_ai.category.schemas import (
    CategoryClassifyResponse,
    SessionCategory,
)


def setup_function() -> None:
    """Clear the lru_cache on the agent factory between tests so each
    test gets a fresh agent (preventing state bleed when one test
    swaps the underlying model for a TestModel)."""
    _build_agent.cache_clear()


@pytest.mark.asyncio
async def test_blank_subject_short_circuits_to_uncategorized() -> None:
    """Empty subject must return UNCATEGORIZED without invoking Bedrock."""
    result = await classify_subject("")
    assert result.category is SessionCategory.UNCATEGORIZED
    assert result.confidence == 1.0
    assert "empty" in result.reasoning.lower()


@pytest.mark.asyncio
async def test_whitespace_subject_short_circuits() -> None:
    """Whitespace-only subjects are equivalent to blank — no Bedrock call."""
    result = await classify_subject("   \n\t  ")
    assert result.category is SessionCategory.UNCATEGORIZED
    assert result.confidence == 1.0


@pytest.mark.asyncio
async def test_classifier_returns_typed_response_via_pydantic_ai() -> None:
    """Use PydanticAI's TestModel to assert structured output shape."""
    expected_output = CategoryClassifyResponse(
        category=SessionCategory.TECHNICAL_INTERVIEW,
        confidence=0.92,
        reasoning="Subject mentions a software engineering interview.",
    )

    fake_agent = _build_agent().override(
        model=TestModel(custom_output_args=expected_output.model_dump()),
    )

    with fake_agent:
        result = await classify_subject(
            "System design interview prep for senior backend engineer",
        )

    assert isinstance(result, CategoryClassifyResponse)
    assert result.category is SessionCategory.TECHNICAL_INTERVIEW
    assert 0 <= result.confidence <= 1


def test_all_session_categories_are_distinct() -> None:
    """The classifier output schema must keep every enum value addressable."""
    values = {c.value for c in SessionCategory}
    assert len(values) == len(SessionCategory)
    assert "UNCATEGORIZED" in values
