"""POST /v1/topic-classify — cosine-similarity topic-shift detection.

B5 in the plan. Replaces the prior Haiku-call implementation with a
Titan Embed v2 + cosine-similarity decision. Wire shape unchanged so
the frontend's existing pre-fire integration keeps working.

Why the swap (Haiku → embeddings)
=================================

The Haiku path worked but had three drawbacks the plan calls out:

  - **Stochasticity** — single-token "same"/"shifted" output is
    mostly stable, but corner cases (multilingual prompts, terse
    follow-ups) produced inconsistent decisions on repeat invocations
    with no obvious tuning lever.
  - **Cross-lingual brittleness** — Haiku's topic-continuity
    judgement degrades on non-English locales; HearQA serves 8.
  - **Cost** — every pre-fire call invoked a generation model. Titan
    Embed v2 is ~10× cheaper per token and the comparison is a
    deterministic dot product after the embeddings come back.

Embedding choice: we compare the NEW question's embedding against
the anchor ANSWER's embedding (not against the anchor question).
Answers carry more topical content — a question is often a thin
pointer ("what about X?") while the answer is where the topic
material actually lives.

Latency
=======

Two parallel Titan embed calls via ``asyncio.gather``. p50 ≈
60-80 ms on a warm container — same order as the prior Haiku call
but with a deterministic confidence score in the response.

Failure surface
===============

Plan-mandated: "**no Haiku fallback** — if Titan fails, the request
fails". An embedding-service outage surfaces as a clean 503; the
frontend already handles topic-classify errors by treating the call
as "same topic" (fail-open on the topic-continuity decision is the
existing fallback behaviour and stays unchanged). Falling back to
Haiku inside this endpoint would mask the outage and create a
silent cross-model accuracy drift.
"""

from __future__ import annotations

import asyncio

from fastapi import Depends, APIRouter, Request, status

from hearqa_ai.shared.service_auth import require_service_token
from pydantic import BaseModel, Field

from hearqa_ai.config import get_settings
from hearqa_ai.embed.agent import embed_one
from hearqa_ai.embed.schemas import DEFAULT_DIMENSIONS
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.shared.telemetry import AICallTelemetry

log = get_logger(__name__)

# SERVICE-TO-SERVICE ONLY.
#
# These routes spend Bedrock/Titan inference and have NO per-user budget behind
# them (`cached_budget_precheck` is per-user and needs auth, so it cannot
# apply). They were written as internal calls and carried no auth dependency at
# all, on the assumption that `X-Origin-Verify` was the perimeter — but that is
# a CloudFront ORIGIN custom header, added by the CDN to every request from
# anyone, so it proves the request came via our CDN and says nothing about who
# sent it. Anyone could POST here and spend inference.
#
# The dependency is declared on the ROUTER, not per route: a route added to
# this file later inherits the guard instead of silently shipping open.
router = APIRouter(prefix="/v1", tags=["topic-classify"], dependencies=[Depends(require_service_token)])


class TopicClassifyRequest(BaseModel):
    """Inbound payload. Shape is verbatim from the legacy Haiku
    endpoint so existing frontend code paths keep working without
    change."""

    anchor_question: str = Field(min_length=1, max_length=2000)
    anchor_answer: str = Field(min_length=1, max_length=4000)
    new_question: str = Field(min_length=1, max_length=2000)
    locale: str = Field(default="en-US", max_length=12)


class TopicClassifyResponse(BaseModel):
    status: str = Field(
        description=(
            "Either 'same' (new_question continues the anchor topic) "
            "or 'shifted' (new_question is on a different topic and "
            "the AI should be invoked with a fresh anchor)."
        ),
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description=(
            "B5: the actual cosine similarity in [0, 1] (clamped from "
            "the raw cosine, which is theoretically in [-1, 1] but for "
            "semantically meaningful text usually lands in [0, 1]). "
            "The legacy Haiku impl always returned 1.0; the embedding "
            "impl returns a real probability-like score so the "
            "frontend can render uncertainty if it wants to."
        ),
    )


def _dot(a: list[float], b: list[float]) -> float:
    """Plain dot product. With Titan v2 normalize=True the vectors are
    L2-unit, so the dot product IS the cosine similarity — saving an
    explicit norm step on every call."""
    n = min(len(a), len(b))
    s = 0.0
    for i in range(n):
        s += a[i] * b[i]
    return s


def _clamp_unit(x: float) -> float:
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return x


async def _classify_via_embeddings(req: TopicClassifyRequest) -> tuple[str, float]:
    """Embed (anchor_answer, new_question) in parallel and threshold.

    Returns (status, clamped_cosine) where ``status`` is "same" or
    "shifted" and ``clamped_cosine`` is the raw similarity score
    mapped to [0, 1] for the response envelope.
    """
    settings = get_settings()
    threshold = settings.topic_classify_threshold

    try:
        (anchor_vec, _), (new_vec, _) = await asyncio.gather(
            embed_one(
                req.anchor_answer,
                dimensions=DEFAULT_DIMENSIONS,
                normalize=True,
            ),
            embed_one(
                req.new_question,
                dimensions=DEFAULT_DIMENSIONS,
                normalize=True,
            ),
        )
    except UpstreamUnavailable:
        # Plan: no Haiku fallback. Propagate the upstream error so
        # the global handler surfaces a structured 503; frontend
        # already treats topic-classify errors as fail-open.
        raise
    except Exception as exc:
        log.exception("topic_classify_embed_failed")
        raise UpstreamUnavailable(
            f"Topic classifier embedding failed: {type(exc).__name__}",
        ) from exc

    similarity = _dot(anchor_vec, new_vec)
    confidence = _clamp_unit(similarity)
    decision = "same" if similarity >= threshold else "shifted"

    log.info(
        "topic_classify_cosine_decision",
        decision=decision,
        similarity=round(similarity, 4),
        threshold=threshold,
        locale=req.locale,
    )
    return decision, confidence


@router.post(
    "/topic-classify",
    status_code=status.HTTP_200_OK,
    response_model=TopicClassifyResponse,
)
async def topic_classify(
    req: TopicClassifyRequest,
    request: Request,
) -> TopicClassifyResponse:
    """Classify whether ``new_question`` continues the anchor topic.

    Called by the frontend BEFORE ``/v1/live-ai/stream`` when
    ``in_topic=true``. Saves wasted Bedrock generation when the user
    pivots topics by letting the frontend reset the topic context
    upstream of the live-AI fire.
    """
    async with AICallTelemetry(
        endpoint="/v1/topic-classify",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.model_id = get_settings().bedrock_embed_model_id
        t.locale = req.locale
        t.in_topic = True  # this endpoint only fires when in_topic
        t.custom["anchor_question_chars"] = len(req.anchor_question)
        t.custom["anchor_answer_chars"] = len(req.anchor_answer)
        t.custom["new_question_chars"] = len(req.new_question)
        decision, confidence = await _classify_via_embeddings(req)
        t.custom["decision"] = decision
        t.custom["similarity"] = round(confidence, 4)
        return TopicClassifyResponse(status=decision, confidence=confidence)
