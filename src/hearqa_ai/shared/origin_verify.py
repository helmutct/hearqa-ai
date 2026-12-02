"""CloudFront origin verification middleware (C3).

The Function URL fronting this Lambda is configured with
``auth_type=NONE`` because the AWS_IAM + OAC sigv4-body-hash issue is
still unresolved for POST bodies as of May 2026. Without further
guards, an attacker who learned the raw Function URL UUID could call
the Lambda directly, bypassing the CloudFront WAF + the standard
``ai.hearqa.com`` edge entirely.

This middleware closes that gap with a CloudFront → Lambda shared
secret. Terraform's ``aws_cloudfront_distribution.ai`` origin block
carries a ``custom_header { name = "X-Origin-Verify", value = ... }``
that CloudFront adds on every origin request. Lambda receives the
secret in the ``CLOUDFRONT_ORIGIN_SECRET`` env var and rejects any
request whose header does not match.

Behaviour matrix:

  +-----------------+-----------------+--------------------------+
  | Env var value   | Header value    | Outcome                  |
  +-----------------+-----------------+--------------------------+
  | "" (empty)      | any             | Allow (check disabled)   |
  | <secret>        | <same secret>   | Allow                    |
  | <secret>        | different       | 403                      |
  | <secret>        | missing         | 403                      |
  +-----------------+-----------------+--------------------------+

The empty-env-var short-circuit keeps local dev + the test suite
running without needing to fake CloudFront. In prod the env var is
always set by Terraform.

The middleware runs BEFORE the JWT validation step so a bypass
attempt cannot exhaust the JWT verifier's CPU on a flood of bogus
tokens.

Health checks are exempted: AWS infrastructure (Function URL warmup,
Lambda lifecycle probes) and our internal warmup poll hit
``/v1/health`` and ``/v1/warmup`` without going through CloudFront.
Failing those would surface as misleading health alarms.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


_HEADER_NAME = "x-origin-verify"

# Paths that infrastructure hits directly (Lambda lifecycle probes,
# Function URL warmup, our own pre-warm poll). These bypass CloudFront
# by design; locking them behind the secret would create false health
# alarms when AWS calls them without the header.
_EXEMPT_PATHS: frozenset[str] = frozenset({
    "/v1/health",
    "/v1/warmup",
    # The stream proxy is fetched DIRECTLY by the browser's <video>/hls.js
    # for each manifest + segment — those requests can't carry the
    # CloudFront secret header. It's guarded by its own per-URL HMAC
    # signature instead (see home/stream_proxy.py), so it's safe to exempt.
    "/v1/home/stream",
})


async def cloudfront_origin_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[JSONResponse]],
) -> JSONResponse:
    """FastAPI middleware enforcing the CloudFront origin secret."""
    expected = get_settings().cloudfront_origin_secret
    if not expected:
        # Check disabled (local dev / tests). Short-circuit to allow.
        return await call_next(request)

    if request.url.path in _EXEMPT_PATHS:
        return await call_next(request)

    provided = request.headers.get(_HEADER_NAME, "")
    if provided != expected:
        # Don't log the expected secret. Logging the provided value
        # would let an attacker confirm the header name via 4xx
        # response patterns; we already 403, that's the signal.
        log.warning(
            "cloudfront_origin_check_failed",
            path=request.url.path,
            method=request.method,
            header_present=bool(provided),
        )
        return JSONResponse(
            status_code=403,
            content={
                "error_code": "FORBIDDEN_ORIGIN",
                "message": "This endpoint must be reached via the CloudFront edge.",
            },
        )

    return await call_next(request)


__all__ = ["cloudfront_origin_middleware"]
