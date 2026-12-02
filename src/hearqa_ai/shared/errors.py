"""Common error types + FastAPI exception handlers.

Mirrors the structured-error envelope used by hearqa-api so the frontend's
`ApiError` parser keeps working across both services.

The unhandled-exception handler ALSO publishes a structured event to the
autoheal SNS topic on 500-class errors, so the autoheal daemon picks up
Python runtime errors via the same pipeline hearqa-api uses.
"""

from __future__ import annotations

import asyncio
import json
import os
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import aioboto3
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# How long an autoheal publish may delay an error response. SNS is a single
# fast call; anything slower is a degraded SNS, and a user waiting on a 500
# should not also wait on our telemetry.
_PUBLISH_TIMEOUT_SECONDS = 2.0


async def _track_publish_task(coro) -> None:
    """Publish an autoheal event, AWAITED, before the error response returns.

    This was fire-and-forget via `asyncio.create_task`, which does not work
    here. The service runs behind the AWS Lambda Web Adapter, so the execution
    environment freezes the instant the HTTP response completes — and both
    call sites schedule this and then IMMEDIATELY return the error response.
    Measured directly: the publish had not completed at that point, so on every
    5xx the autoheal event was simply lost.

    That is the worst possible thing to lose silently: this is the pipeline
    that reports our own failures, so the bugs it exists to surface were being
    dropped by the same runtime behaviour.

    Bounded and swallowed: a slow or broken SNS must never turn one failure
    into a hang, and a telemetry error must never replace the real error the
    user is being told about.
    """
    try:
        await asyncio.wait_for(coro, timeout=_PUBLISH_TIMEOUT_SECONDS)
    except Exception as exc:  # incl. TimeoutError — telemetry is never fatal
        log.warning("autoheal_publish_failed", error=str(exc), error_type=type(exc).__name__)


# Module-level aioboto3 session for SNS publishing. Lazily created on first
# use and reused across warm-Lambda invocations.
_sns_session: aioboto3.Session | None = None


def _get_sns_session() -> aioboto3.Session:
    global _sns_session
    if _sns_session is None:
        _sns_session = aioboto3.Session()
    return _sns_session


async def _publish_autoheal_event(
    *,
    request: Request,
    exc: Exception,
    error_code: str,
) -> None:
    """Publish a structured error event to the autoheal SNS topic.

    Failures here must NEVER block the error response — the caller bounds and
    swallows this. The autoheal daemon classifies the event and may file an
    auto-fix PR.
    Schema matches what `hearqa-api` publishes (so the daemon's classifier
    doesn't need a separate branch per service).
    """
    topic_arn = os.environ.get("AUTOHEAL_SNS_TOPIC_ARN", "")
    if not topic_arn:
        return  # No topic configured (local dev / disabled)

    payload = {
        "source": "hearqa-ai",
        "timestamp": datetime.now(UTC).isoformat(),
        "errorCode": error_code,
        "exceptionType": type(exc).__name__,
        "exceptionMessage": str(exc)[:2000],
        "stackTrace": "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )[:8000],
        "path": str(request.url.path),
        "method": request.method,
        # Prefer the middleware-set correlation_id (uniform across the
        # ai_call_complete telemetry event + this autoheal SNS event)
        # and fall back to the header in case the middleware isn't on
        # the path (only happens in unit tests of bare handlers).
        "correlationId": (
            getattr(request.state, "correlation_id", None)
            or request.headers.get("x-correlation-id", "")
        ),
        "userAgent": request.headers.get("user-agent", "")[:200],
    }

    try:
        session = _get_sns_session()
        # aioboto3.Session.client returns an async context manager — pyright
        # doesn't ship stubs for it.
        async with session.client("sns") as sns:  # type: ignore[reportGeneralTypeIssues]
            await sns.publish(
                TopicArn=topic_arn,
                Subject=f"[hearqa-ai] {error_code} {type(exc).__name__}"[:99],
                Message=json.dumps(payload),
                MessageAttributes={
                    "source": {"DataType": "String", "StringValue": "hearqa-ai"},
                    "errorCode": {"DataType": "String", "StringValue": error_code},
                },
            )
    except Exception as publish_err:
        # Telemetry must never break the response path.
        log.warning(
            "autoheal_publish_failed",
            reason=str(publish_err),
            topic_arn=topic_arn,
        )


class HearqaAiError(Exception):
    """Base class for service errors that map to a structured JSON response.

    The error_code mirrors hearqa-api's ErrorCode taxonomy so the frontend's
    interceptor doesn't need a separate branch per service.
    """

    error_code: str = "INT_001"
    http_status: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    user_message: str = "Internal server error"

    def __init__(self, message: str | None = None, **metadata: object) -> None:
        super().__init__(message or self.user_message)
        self.metadata = metadata


class ValidationError(HearqaAiError):
    error_code = "VAL_001"
    http_status = status.HTTP_400_BAD_REQUEST
    user_message = "Validation failed"


class UpstreamUnavailable(HearqaAiError):
    """Bedrock / Whisper / external model service returned 5xx or timed out."""

    error_code = "AI_001"
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE
    user_message = "AI service temporarily unavailable"


def _api_error_response(
    request: Request,
    *,
    error_code: str,
    http_status: int,
    message: str,
    metadata: dict[str, object] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=http_status,
        content={
            "errorCode": error_code,
            "message": message,
            "details": None,
            "timestamp": datetime.now(UTC).isoformat(),
            "path": request.url.path,
            "correlationId": (
                getattr(request.state, "correlation_id", None)
                or request.headers.get("x-correlation-id", "")
            ),
            "retryable": http_status in {502, 503, 504},
            "metadata": metadata or {},
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Wire every HearqaAiError subclass to the structured JSON response."""

    @app.exception_handler(HearqaAiError)
    async def _hearqa_ai_error(
        request: Request, exc: HearqaAiError
    ) -> JSONResponse:
        log.warning(
            "client_error" if exc.http_status < 500 else "server_error",
            error_code=exc.error_code,
            path=request.url.path,
            method=request.method,
            message=str(exc),
        )
        # Publish 5xx HearqaAiError instances (e.g. UpstreamUnavailable) to
        # autoheal. 4xx ones (validation, auth) are user errors and don't
        # need an auto-fix pipeline.
        if exc.http_status >= 500:
            # Awaited (bounded, 2s): a detached task is lost when Lambda
            # freezes on response completion — see `_track_publish_task`.
            await _track_publish_task(
                _publish_autoheal_event(
                    request=request,
                    exc=exc,
                    error_code=exc.error_code,
                )
            )
        return _api_error_response(
            request,
            error_code=exc.error_code,
            http_status=exc.http_status,
            message=str(exc),
            metadata=exc.metadata if isinstance(exc.metadata, dict) else None,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception(
            "unhandled_exception",
            path=request.url.path,
            method=request.method,
            exc_type=type(exc).__name__,
        )
        # Publish to autoheal — true unhandled exceptions are exactly what
        # the autoheal daemon was built to catch and propose fixes for.
        await _track_publish_task(
            _publish_autoheal_event(
                request=request,
                exc=exc,
                error_code="INT_001",
            )
        )
        return _api_error_response(
            request,
            error_code="INT_001",
            http_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            message="Internal server error",
        )


# Type alias for FastAPI middleware signatures.
NextCall = Callable[[Request], Awaitable[JSONResponse]]
