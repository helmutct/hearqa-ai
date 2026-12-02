"""POST /v1/intent-classify — high-intent post classifier.

Replaces ``HighIntentPoller.classifyOrFallback`` on the Java side.
The poller calls this endpoint via HearqaAiClient; Python owns
the model call + the schema enforcement; Java owns the polling
loop, the candidate dedup, and the digest pipeline.
"""

from __future__ import annotations

from fastapi import Depends, APIRouter, Request, status

from hearqa_ai.shared.service_auth import require_service_token

from hearqa_ai.config import get_settings
from hearqa_ai.intent_classify.agent import classify_intent
from hearqa_ai.intent_classify.schemas import (
    IntentClassifyRequest,
    IntentClassifyResponse,
)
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
router = APIRouter(prefix="/v1", tags=["intent-classify"], dependencies=[Depends(require_service_token)])


@router.post(
    "/intent-classify",
    status_code=status.HTTP_200_OK,
    response_model=IntentClassifyResponse,
)
async def intent_classify_endpoint(
    req: IntentClassifyRequest,
    request: Request,
) -> IntentClassifyResponse:
    """Classify one post against HearQA's scenarios + urgency
    tiers."""
    async with AICallTelemetry(
        endpoint="/v1/intent-classify",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.model_id = get_settings().bedrock_primary_model_id
        t.custom["title_chars"] = len(req.title)
        t.custom["snippet_chars"] = len(req.snippet)
        t.custom["source"] = req.source or "unknown"
        try:
            result = await classify_intent(
                title=req.title,
                snippet=req.snippet,
                source=req.source,
            )
        except Exception as exc:
            t.error_code = "UPSTREAM_UNAVAILABLE"
            log.exception("intent_classify_failed")
            raise UpstreamUnavailable(
                f"Intent classify failed: {type(exc).__name__}",
            ) from exc
        t.custom["urgency_tier"] = result.urgency_tier
        t.custom["topic_match"] = result.topic_match
        t.custom["tool_recommendation_signal"] = result.tool_recommendation_signal
        return result


__all__ = ["router"]
