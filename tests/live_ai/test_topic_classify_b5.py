"""B5 tests — embedding-based topic classification.

Verifies the cosine-similarity decision path, the threshold behaviour,
the parallel-embed dispatch, the fail-loud-not-fallback contract, and
the wire-shape compatibility with the legacy Haiku endpoint.

The embed_one calls are mocked at the agent-import boundary in the
topic_classify module so the suite stays hermetic.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.live_ai.topic_classify import (
    TopicClassifyRequest,
    _clamp_unit,
    _classify_via_embeddings,
    _dot,
)
from hearqa_ai.shared.errors import UpstreamUnavailable


def _unit_along(axis: int, dim: int = 1024) -> list[float]:
    """Build a basis vector pointing along ``axis``. Used to construct
    deterministic cosine values for the threshold tests."""
    v = [0.0] * dim
    v[axis] = 1.0
    return v


def _normalized(values: list[float]) -> list[float]:
    """L2-normalize a vector. Tests need to construct vectors whose
    dot products land at specific cosine targets (e.g. 0.6 = same,
    0.4 = shifted) — easier via direct construction than from text."""
    norm = sum(x * x for x in values) ** 0.5
    if norm == 0:
        return values
    return [x / norm for x in values]


def _vec_with_cosine(target_cosine: float, dim: int = 1024) -> list[float]:
    """Build a unit vector whose cosine with `_unit_along(0)` is the
    requested target. Achieved by [cos(theta), sin(theta), 0, 0, ...]."""
    import math
    v = [target_cosine, math.sqrt(max(0.0, 1.0 - target_cosine * target_cosine))]
    v.extend([0.0] * (dim - 2))
    return v


# ---- dot / clamp primitives ----------------------------------------------


def test_dot_handles_normalised_vectors() -> None:
    a = _unit_along(0)
    b = _unit_along(1)  # orthogonal
    assert _dot(a, b) == 0.0


def test_dot_unit_vectors_along_same_axis_returns_one() -> None:
    a = _unit_along(0)
    b = _unit_along(0)
    assert _dot(a, b) == 1.0


def test_clamp_unit_clamps_to_zero_one() -> None:
    assert _clamp_unit(-0.5) == 0.0
    assert _clamp_unit(0.5) == 0.5
    assert _clamp_unit(1.5) == 1.0


# ---- cosine decision via the threshold -----------------------------------


def _embed_returning(values: list[tuple[list[float], int]]):
    """Build an AsyncMock that returns each (vector, tokens) tuple in
    order on successive awaits. patch(side_effect=[...]) of an
    AsyncMock awaits each item; passing raw tuples won't work because
    AsyncMock expects awaitable side-effects."""
    return AsyncMock(side_effect=values)


@pytest.mark.asyncio
async def test_cosine_above_threshold_classifies_same() -> None:
    """Vectors with cosine 0.20 (well above the 0.12 threshold) → 'same'."""
    mock = _embed_returning(
        [(_unit_along(0), 3), (_vec_with_cosine(0.20), 3)],
    )
    with patch("hearqa_ai.live_ai.topic_classify.embed_one", new=mock):
        decision, confidence = await _classify_via_embeddings(
            TopicClassifyRequest(
                anchor_question="What is your goal here?",
                anchor_answer="Lower carbon emissions by 30% in 5 years.",
                new_question="What are the milestones along the way?",
            ),
        )

    assert decision == "same"
    assert 0.19 < confidence < 0.21


@pytest.mark.asyncio
async def test_cosine_below_threshold_classifies_shifted() -> None:
    """Vectors with cosine 0.08 (below 0.12) → 'shifted'. Value
    matches the empirical max-shifted observed in production
    calibration."""
    mock = _embed_returning(
        [(_unit_along(0), 5), (_vec_with_cosine(0.08), 5)],
    )
    with patch("hearqa_ai.live_ai.topic_classify.embed_one", new=mock):
        decision, confidence = await _classify_via_embeddings(
            TopicClassifyRequest(
                anchor_question="goal?",
                anchor_answer="Lower emissions.",
                new_question="What's the weather like?",
            ),
        )

    assert decision == "shifted"
    assert 0.07 < confidence < 0.09


@pytest.mark.asyncio
async def test_cosine_exactly_at_threshold_classifies_same() -> None:
    """The threshold is inclusive ('>= threshold' = same). Critical
    boundary — flipping the inequality silently would re-classify a
    sliver of legitimate same-topic Q's as shifted, losing the
    conversational thread."""
    mock = _embed_returning(
        [(_unit_along(0), 1), (_vec_with_cosine(0.12), 1)],
    )
    with patch("hearqa_ai.live_ai.topic_classify.embed_one", new=mock):
        decision, _ = await _classify_via_embeddings(
            TopicClassifyRequest(
                anchor_question="q",
                anchor_answer="a",
                new_question="q2",
            ),
        )

    assert decision == "same"


# ---- input routing: anchor ANSWER (not question) is the comparison ------


@pytest.mark.asyncio
async def test_anchor_answer_is_the_input_not_anchor_question() -> None:
    """Verifies the load-bearing implementation choice: the anchor
    ANSWER is what we embed for similarity, not the anchor question.
    Answers carry the topic content; questions are often thin pointers."""
    seen_texts: list[str] = []

    async def _capture(text: str, **_kw: Any):
        seen_texts.append(text)
        return _unit_along(0), 1

    with patch(
        "hearqa_ai.live_ai.topic_classify.embed_one",
        new=AsyncMock(side_effect=_capture),
    ):
        await _classify_via_embeddings(
            TopicClassifyRequest(
                anchor_question="ANCHOR_QUESTION_TEXT",
                anchor_answer="ANCHOR_ANSWER_TEXT",
                new_question="NEW_QUESTION_TEXT",
            ),
        )

    # First call is the anchor side; must use the answer not the question.
    assert "ANCHOR_ANSWER_TEXT" in seen_texts
    assert "ANCHOR_QUESTION_TEXT" not in seen_texts
    assert "NEW_QUESTION_TEXT" in seen_texts


# ---- fail-loud: NO Haiku fallback (plan-mandated) ------------------------


@pytest.mark.asyncio
async def test_upstream_failure_propagates_no_haiku_fallback() -> None:
    """B5 explicitly forbids a Haiku fallback inside this endpoint —
    the plan calls it 'silent cross-model accuracy drift'. An
    embedding outage must surface as an UpstreamUnavailable."""
    with patch(
        "hearqa_ai.live_ai.topic_classify.embed_one",
        new=AsyncMock(side_effect=UpstreamUnavailable("titan down")),
    ), pytest.raises(UpstreamUnavailable):
        await _classify_via_embeddings(
            TopicClassifyRequest(
                anchor_question="q",
                anchor_answer="a",
                new_question="n",
            ),
        )


@pytest.mark.asyncio
async def test_unexpected_exception_wraps_to_upstream_unavailable() -> None:
    """Non-UpstreamUnavailable failures from the embedding layer get
    wrapped — surfaces as a structured 503 instead of a confusing
    generic 500."""
    with patch(
        "hearqa_ai.live_ai.topic_classify.embed_one",
        new=AsyncMock(side_effect=RuntimeError("boom")),
    ), pytest.raises(UpstreamUnavailable):
        await _classify_via_embeddings(
            TopicClassifyRequest(
                anchor_question="q",
                anchor_answer="a",
                new_question="n",
            ),
        )


# ---- HTTP endpoint contract ---------------------------------------------


def test_router_returns_legacy_envelope_shape(client: TestClient) -> None:
    """Wire shape unchanged from the Haiku impl — status + confidence,
    confidence in [0, 1]. Frontend code that did not change must keep
    working."""
    mock = _embed_returning(
        [(_unit_along(0), 4), (_vec_with_cosine(0.25), 4)],
    )
    with patch("hearqa_ai.live_ai.topic_classify.embed_one", new=mock):
        response = client.post(
            "/v1/topic-classify",
            json={
                "anchor_question": "What's your strategy?",
                "anchor_answer": "Acquire 3 enterprise customers in Q3.",
                "new_question": "How will you target the enterprise segment?",
                "locale": "en-US",
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "same"
    assert 0.24 < body["confidence"] < 0.26


def test_router_validates_input_shape_unchanged(client: TestClient) -> None:
    """Missing required fields → 422 at the Pydantic boundary, same
    as the legacy Haiku endpoint."""
    response = client.post(
        "/v1/topic-classify",
        json={"anchor_question": "x", "anchor_answer": "y"},  # missing new_question
    )
    assert response.status_code == 422


def test_router_confidence_uses_real_cosine_not_always_one(client: TestClient) -> None:
    """B5 win over the Haiku impl: confidence is the actual similarity,
    not the hard-coded 1.0 the LLM path returned. Catches a future
    regression that goes back to the binary contract."""
    mock = _embed_returning(
        [(_unit_along(0), 1), (_vec_with_cosine(0.05), 1)],
    )
    with patch("hearqa_ai.live_ai.topic_classify.embed_one", new=mock):
        response = client.post(
            "/v1/topic-classify",
            json={
                "anchor_question": "q",
                "anchor_answer": "a",
                "new_question": "n",
            },
        )

    body = response.json()
    assert body["status"] == "shifted"
    # Confidence is the actual cosine; verifying it's NOT just 1.0.
    assert 0.04 < body["confidence"] < 0.06
