"""D1 — multi-sample self-consistency unit tests.

Covers:
  * Routing decision (``should_use_multi_sample``).
  * Centroid-pick algorithm (deterministic given embeddings).
  * Pairwise confidence calculation.
  * Run-multi-sample happy path: 3 samples → embed → pick → confidence.
  * Partial failure: 1/3 fails → continue with survivors.
  * Total failure: all 3 fail → raise UpstreamUnavailable.
  * Embed failure: fall back to longest response + confidence=None.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.live_ai.multi_sample import (
    MULTI_SAMPLE_COUNT,
    MultiSampleResult,
    _mean_pairwise_cosine,
    _pick_centroid_response,
    run_multi_sample,
    should_use_multi_sample,
)
from hearqa_ai.live_ai.schemas import (
    LiveAiRequest,
    PracticeMode,
    PracticeSubType,
    TemplateType,
)
from hearqa_ai.shared.errors import UpstreamUnavailable


def _req(
    *,
    template: TemplateType | None = None,
    mode: PracticeMode | None = None,
    sub_type: PracticeSubType | None = None,
) -> LiveAiRequest:
    return LiveAiRequest(
        question="What is the correct answer?",
        locale="en-US",
        in_topic=False,
        conversation_history=[],
        template=template,
        mode=mode,
        practice_sub_type=sub_type,
    )


# ---- Routing decision ---------------------------------------------------


def test_certification_fires_multi_sample() -> None:
    assert should_use_multi_sample(_req(template=TemplateType.CERTIFICATION)) is True


def test_exam_fires_multi_sample() -> None:
    assert should_use_multi_sample(_req(template=TemplateType.EXAM)) is True


def test_practice_coding_fires_multi_sample() -> None:
    assert (
        should_use_multi_sample(
            _req(
                template=TemplateType.PRACTICE,
                mode=PracticeMode.EVALUATE_RESPONSE,
                sub_type=PracticeSubType.CODING,
            )
        )
        is True
    )


def test_practice_exam_fires_multi_sample() -> None:
    assert (
        should_use_multi_sample(
            _req(
                template=TemplateType.PRACTICE,
                mode=PracticeMode.EVALUATE_RESPONSE,
                sub_type=PracticeSubType.EXAM,
            )
        )
        is True
    )


def test_practice_mock_interview_does_not_fire() -> None:
    """Mock interview isn't accuracy-sensitive in the same way —
    it's a conversational simulation. Streaming UX wins."""
    assert (
        should_use_multi_sample(
            _req(
                template=TemplateType.PRACTICE,
                mode=PracticeMode.GENERATE_CHALLENGE,
                sub_type=PracticeSubType.MOCK_INTERVIEW,
            )
        )
        is False
    )


def test_practice_free_study_does_not_fire() -> None:
    assert (
        should_use_multi_sample(
            _req(
                template=TemplateType.PRACTICE,
                mode=PracticeMode.GENERATE_CHALLENGE,
                sub_type=PracticeSubType.FREE_STUDY,
            )
        )
        is False
    )


def test_interview_does_not_fire() -> None:
    assert should_use_multi_sample(_req(template=TemplateType.INTERVIEW)) is False


def test_conversation_does_not_fire() -> None:
    assert should_use_multi_sample(_req(template=TemplateType.CONVERSATION)) is False


def test_no_template_does_not_fire() -> None:
    assert should_use_multi_sample(_req()) is False


# ---- Centroid pick algorithm --------------------------------------------


def test_centroid_picks_response_closest_to_mean_vector() -> None:
    # Three vectors: two near each other, one outlier. Centroid leans
    # toward the cluster; the outlier is furthest from centroid.
    cluster_a = [1.0, 0.0, 0.0]
    cluster_b = [0.95, 0.05, 0.0]
    outlier = [0.0, 1.0, 0.0]
    chosen = _pick_centroid_response(
        [cluster_a, cluster_b, outlier], ["a", "b", "c"]
    )
    # The chosen is one of the two cluster vectors, NOT the outlier.
    assert chosen in (0, 1)


def test_centroid_with_one_response_returns_zero() -> None:
    """Edge: only one sample succeeded. Returns index 0 by
    contract."""
    assert _pick_centroid_response([[1.0, 0.0]], ["a"]) == 0


def test_pairwise_cosine_perfect_agreement_returns_1() -> None:
    v = [1.0, 0.0, 0.0]
    assert _mean_pairwise_cosine([v, v, v]) == pytest.approx(1.0)


def test_pairwise_cosine_orthogonal_returns_0() -> None:
    a = [1.0, 0.0, 0.0]
    b = [0.0, 1.0, 0.0]
    c = [0.0, 0.0, 1.0]
    # All 3 pairs orthogonal → similarity 0.
    assert _mean_pairwise_cosine([a, b, c]) == pytest.approx(0.0)


def test_pairwise_cosine_two_close_one_far_returns_mid_range() -> None:
    """Plausible D1 scenario: 2 samples agree, 1 dissents. Confidence
    is between 0 and 1, leaning towards the agreement of the two."""
    same = [1.0, 0.0, 0.0]
    near_same = [0.99, 0.0, 0.0]  # sim ~1
    outlier = [0.0, 1.0, 0.0]    # sim ~0 with both
    score = _mean_pairwise_cosine([same, near_same, outlier])
    # 3 pairs: (same, near_same)=~1, (same, outlier)=0, (near_same, outlier)=0
    # Mean = ~0.33. NOT 1.0 (perfect agreement) and NOT 0 (total
    # disagreement).
    assert 0.2 < score < 0.45


def test_pairwise_cosine_single_sample_returns_0() -> None:
    """Edge: only one sample → no pairs → confidence is 0 (caller
    interprets 0/None according to context)."""
    assert _mean_pairwise_cosine([[1.0, 0.0]]) == 0.0


# ---- Orchestrator — happy path ------------------------------------------


@pytest.mark.asyncio
async def test_run_multi_sample_happy_path() -> None:
    """3 samples succeed → embed batch → centroid pick → confidence
    is mean pairwise sim. All three return identical text so
    centroid = any of them and confidence = 1.0."""

    async def _sample(**_kwargs: Any):
        # Mimics the stream events shape — yield text then stop.
        for chunk in ["answer is", " B."]:
            yield {"kind": "text", "text": chunk}
        yield {
            "kind": "stop",
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "stop_reason": "end_turn",
        }

    async def _embed(
        texts: list[str], **_kw: Any,
    ) -> tuple[list[list[float]], int]:
        # All 3 texts get the same vector → perfect agreement.
        return ([[1.0, 0.0, 0.0]] * len(texts), 9)

    with patch(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", new=_sample,
    ), patch(
        "hearqa_ai.live_ai.multi_sample.embed_batch",
        new=AsyncMock(side_effect=_embed),
    ):
        result = await run_multi_sample(
            system_prompt="sys",
            messages=[{"role": "user", "content": "q"}],
            model_id="claude-haiku-4-5",
        )

    assert isinstance(result, MultiSampleResult)
    assert result.sample_count_succeeded == MULTI_SAMPLE_COUNT
    assert result.sample_count_attempted == MULTI_SAMPLE_COUNT
    assert result.chosen_text == "answer is B."
    assert result.confidence == pytest.approx(1.0)
    # Tokens sum across the 3 successful samples.
    assert result.input_tokens == 300  # 100 × 3
    assert result.output_tokens == 60  # 20 × 3
    assert result.stop_reason == "end_turn"


# ---- Orchestrator — partial failure ------------------------------------


@pytest.mark.asyncio
async def test_run_multi_sample_proceeds_with_survivors_when_one_fails() -> None:
    """1/3 raises mid-stream. The other 2 succeed. Confidence is
    computed on the 2 surviving samples (1 pair)."""
    call_counter = {"n": 0}

    async def _sample(**_kwargs: Any):
        call_counter["n"] += 1
        if call_counter["n"] == 2:
            raise UpstreamUnavailable("flaky sample 2")
        yield {"kind": "text", "text": "x"}
        yield {
            "kind": "stop",
            "input_tokens": 50,
            "output_tokens": 10,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "stop_reason": "end_turn",
        }

    async def _embed(
        texts: list[str], **_kw: Any,
    ) -> tuple[list[list[float]], int]:
        return ([[1.0, 0.0]] * len(texts), 6)

    with patch(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", new=_sample,
    ), patch(
        "hearqa_ai.live_ai.multi_sample.embed_batch",
        new=AsyncMock(side_effect=_embed),
    ):
        result = await run_multi_sample(
            system_prompt="sys",
            messages=[{"role": "user", "content": "q"}],
            model_id="claude-haiku-4-5",
        )

    assert result.sample_count_succeeded == 2
    assert result.sample_count_attempted == MULTI_SAMPLE_COUNT
    # 2 successful samples → 1 pair → confidence is the cosine sim.
    assert result.confidence == pytest.approx(1.0)
    assert result.input_tokens == 100  # 50 × 2
    assert result.output_tokens == 20  # 10 × 2


# ---- Orchestrator — total failure --------------------------------------


@pytest.mark.asyncio
async def test_run_multi_sample_raises_when_all_samples_fail() -> None:
    """All 3 raise → no survivors → UpstreamUnavailable propagates."""

    async def _sample(**_kwargs: Any):
        raise UpstreamUnavailable("all failing")
        yield  # pragma: no cover — unreachable; satisfies the generator contract

    with patch(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", new=_sample,
    ), pytest.raises(UpstreamUnavailable):
        await run_multi_sample(
            system_prompt="sys",
            messages=[{"role": "user", "content": "q"}],
            model_id="claude-haiku-4-5",
        )


# ---- Orchestrator — embed failure → degraded path -----------------------


@pytest.mark.asyncio
async def test_run_multi_sample_falls_back_to_longest_when_embed_fails() -> None:
    """Embed call raises (Titan down). Pick the longest text and
    emit confidence=None so the consumer knows the pick was
    degraded."""
    texts_to_yield = ["short.", "this is the longest response.", "mid one"]
    idx = {"n": 0}

    async def _sample(**_kwargs: Any):
        i = idx["n"]
        idx["n"] += 1
        yield {"kind": "text", "text": texts_to_yield[i]}
        yield {
            "kind": "stop",
            "input_tokens": 50,
            "output_tokens": 10,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "stop_reason": "end_turn",
        }

    async def _embed_broken(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("titan unavailable")

    with patch(
        "hearqa_ai.live_ai.multi_sample.stream_claude_response", new=_sample,
    ), patch(
        "hearqa_ai.live_ai.multi_sample.embed_batch",
        new=AsyncMock(side_effect=_embed_broken),
    ):
        result = await run_multi_sample(
            system_prompt="sys",
            messages=[{"role": "user", "content": "q"}],
            model_id="claude-haiku-4-5",
        )

    # Picked the longest of the 3 texts.
    assert result.chosen_text == "this is the longest response."
    # Confidence is None because we couldn't compute pairwise sim.
    assert result.confidence is None
    assert result.sample_count_succeeded == 3
