"""POST /v1/extract-text — structured OCR via PydanticAI tool_use.

Single non-streaming Bedrock vision call. The agent enforces
``OcrResponse`` shape via tool_use; nothing in the response shape can
arrive unparseable.

Auth + quota: this endpoint is consumer-agnostic. The Java
``CameraController`` calls it after running its own photo-quota
pre-check (monthly cap + per-session cap from PlanConfiguration), then
applies post-success accounting + S3 persistence + DDB library writes
itself. Python owns ONLY the model call.
"""

from __future__ import annotations

from fastapi import Depends, APIRouter, Request, status

from hearqa_ai.shared.service_auth import require_service_token

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.ocr.agent import extract_text
from hearqa_ai.ocr.schemas import ExtractTextRequest, OcrResponse
from hearqa_ai.shared.correlation import get_correlation_id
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
router = APIRouter(prefix="/v1", tags=["ocr"], dependencies=[Depends(require_service_token)])


@router.post(
    "/extract-text",
    status_code=status.HTTP_200_OK,
    response_model=OcrResponse,
)
async def extract_text_endpoint(
    req: ExtractTextRequest,
    request: Request,
) -> OcrResponse:
    """Run structured OCR on a base64-encoded image."""
    async with AICallTelemetry(
        endpoint="/v1/extract-text",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.model_id = get_settings().bedrock_primary_model_id
        t.custom["media_type"] = req.media_type
        t.custom["image_base64_chars"] = len(req.image_base64 or "")
        result = await extract_text(req.image_base64, req.media_type)
        t.custom["extracted_text_chars"] = len(result.extracted_text or "")
        t.custom["content_type"] = result.content_type.value
        t.custom["language"] = result.language
        t.custom["success"] = result.success
        t.custom["model_confidence"] = round(result.confidence, 3)
        if not result.success:
            t.error_code = "OCR_EMPTY_EXTRACTION"
        return result
