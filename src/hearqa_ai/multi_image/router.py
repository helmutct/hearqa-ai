"""POST /v1/multi-image/* — multi-image preprocess + analyze.

Replaces the legacy Java endpoints
``/camera/preprocess-multi-text``, ``/camera/analyze-multi-images``,
and ``/camera/analyze-multi-images-batch``. The frontend's
``useMultiImagePipeline.ts`` is the primary consumer.

Wire-compatibility: response shapes mirror the legacy Java envelope
(``success`` flag, ``generation`` / ``cleanedText`` field,
``timestamp`` ms). The schemas use ``populate_by_name=True`` +
camelCase aliases so the existing frontend parsers keep working
without coordinated change.

Auth / quota
============

Same posture as ``/v1/extract-text``: trusted server-to-server from
the Python AI Lambda inside the CloudFront WAF. The CloudFront
``X-Origin-Verify`` shared secret (C3) is the perimeter check; the
caller (the website's user portal) carries Cognito JWT for
hearqa-api's per-user quota deduction post-success — but the AI
call itself doesn't gate on JWT. Plan-mandated: Python owns the
model call; Java owns the quota.
"""

from __future__ import annotations

import time

from fastapi import Depends, APIRouter, Request, status

from hearqa_ai.shared.service_auth import require_service_token

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.multi_image.agent import (
    analyze_multi_image,
    preprocess_multi_text,
)
from hearqa_ai.multi_image.schemas import (
    MAX_IMAGE_BASE64_LEN,
    MultiImageAnalyzeRequest,
    MultiImageAnalyzeResponse,
    PreprocessMultiTextRequest,
    PreprocessMultiTextResponse,
)
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.errors import UpstreamUnavailable, ValidationError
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
router = APIRouter(prefix="/v1/multi-image", tags=["multi-image"], dependencies=[Depends(require_service_token)])


# ---------- Preprocess --------------------------------------------------


@router.post(
    "/preprocess",
    status_code=status.HTTP_200_OK,
    response_model=PreprocessMultiTextResponse,
    response_model_by_alias=True,
)
async def preprocess_endpoint(
    req: PreprocessMultiTextRequest,
    request: Request,
) -> PreprocessMultiTextResponse:
    """Clean + organize per-photo OCR texts into one block."""
    valid_texts = [t for t in req.raw_texts if t and t.strip()]
    if not valid_texts:
        raise ValidationError("No valid text content found")

    async with AICallTelemetry(
        endpoint="/v1/multi-image/preprocess",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.model_id = get_settings().bedrock_primary_model_id
        t.custom["raw_text_count"] = len(valid_texts)
        original_length = sum(len(s) for s in valid_texts)
        t.custom["original_length"] = original_length
        try:
            cleaned = await preprocess_multi_text(valid_texts)
        except Exception:
            t.error_code = "PREPROCESS_FAILED"
            log.exception("multi_image_preprocess_failed")
            # Best-effort fallback: concatenate. Mirrors the Java
            # fallback path. Returns success=False so the frontend
            # knows it's a degraded result.
            cleaned = "\n\n".join(valid_texts)
            return PreprocessMultiTextResponse(
                success=False,
                cleaned_text=cleaned,
                original_text_count=len(valid_texts),
                original_length=original_length,
                cleaned_length=len(cleaned),
                timestamp=int(time.time() * 1000),
            )
        t.custom["cleaned_length"] = len(cleaned)
        return PreprocessMultiTextResponse(
            success=True,
            cleaned_text=cleaned,
            original_text_count=len(valid_texts),
            original_length=original_length,
            cleaned_length=len(cleaned),
            timestamp=int(time.time() * 1000),
        )


# ---------- Analyze -----------------------------------------------------


def _validate_images(images: list[str]) -> None:
    """Cap-check each image's base64 size + non-empty. Matches the
    Java ``validationService.validateBase64Image`` cap."""
    for i, img in enumerate(images):
        if not img or not img.strip():
            raise ValidationError(f"Image {i + 1} is empty or null")
        if len(img) > MAX_IMAGE_BASE64_LEN:
            raise ValidationError(
                f"Image {i + 1} exceeds maximum size",
            )


@router.post(
    "/analyze",
    status_code=status.HTTP_200_OK,
    response_model=MultiImageAnalyzeResponse,
    response_model_by_alias=True,
)
async def analyze_endpoint(
    req: MultiImageAnalyzeRequest,
    request: Request,
) -> MultiImageAnalyzeResponse:
    """Analyze N images + cleaned text + user question. Returns the
    AI answer in the same envelope shape the legacy Java endpoint
    produced."""
    _validate_images(req.images)

    async with AICallTelemetry(
        endpoint="/v1/multi-image/analyze",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.model_id = get_settings().bedrock_primary_model_id
        if req.template is not None:
            t.template = req.template
        t.locale = req.language
        t.custom["image_count"] = len(req.images)
        t.custom["combined_text_chars"] = len(req.combined_text)
        t.custom["user_question_chars"] = len(req.user_question)
        t.custom["has_user_question"] = bool(req.user_question.strip())

        try:
            generation, batch_count = await analyze_multi_image(
                images=req.images,
                combined_text=req.combined_text,
                user_question=req.user_question,
                template=req.template,
                subject=req.subject,
                language=req.language,
            )
        except UpstreamUnavailable:
            t.error_code = "UPSTREAM_UNAVAILABLE"
            raise
        except Exception as exc:
            t.error_code = "ANALYZE_FAILED"
            log.exception("multi_image_analyze_failed")
            raise UpstreamUnavailable(
                f"Multi-image analyze failed: {type(exc).__name__}",
            ) from exc

        t.custom["batch_count"] = batch_count
        t.custom["generation_chars"] = len(generation)
        return MultiImageAnalyzeResponse(
            success=True,
            generation=generation,
            image_count=len(req.images),
            batch_count=batch_count,
            timestamp=int(time.time() * 1000),
        )


__all__ = ["router"]
