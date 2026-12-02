"""Common error types + FastAPI exception handlers.

O envelope de erro estruturado que o `ApiError` do site espera: `errorCode`,
`message`, `correlationId` e `retryable`. O formato nasceu no backend Java
(apagado em 2026-12) e ficou porque o cliente o lê — ver
`hearqa-website/src/lib/api/client.ts`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


class HearqaAiError(Exception):
    """Base class for service errors that map to a structured JSON response.

    O `error_code` segue a taxonomia que o interceptador do site já conhece.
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
        return _api_error_response(
            request,
            error_code="INT_001",
            http_status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            message="Internal server error",
        )


# Type alias for FastAPI middleware signatures.
NextCall = Callable[[Request], Awaitable[JSONResponse]]
