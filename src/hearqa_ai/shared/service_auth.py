"""Authenticating a CALLER, not a network path.

THE GAP THIS CLOSES
===================
Nine Bedrock/Titan endpoints (`/v1/embed`, `/v1/extract-text`,
`/v1/multi-image/*`, `/v1/dialogue/generate`, `/v1/session-summary`,
`/v1/intent-classify`, `/v1/topic-classify`, `/v1/rag/*`) were written as
server-to-server routes and carried NO auth dependency at all — no JWT, no
rate limit, no budget check. Their stated perimeter was the `X-Origin-Verify`
shared secret.

That secret cannot do the job, and its own module never claimed it could. It
is a CloudFront **origin custom header** (`ai-service/main.tf:1637`) attached
by CloudFront to every origin request, and the distribution has exactly one
catch-all `default_cache_behavior` with no path patterns (`:1643`). So
CloudFront adds it for *anyone* who reaches `ai.hearqa.com`. It proves "this
request came through our CDN" — which is a real and useful property, since it
stops someone who discovers the raw Function URL — but it says nothing about
WHO is calling. `origin_verify.py` cannot distinguish a browser from the Java
Lambda, and was never designed to.

The practical consequence: anyone could POST to `/v1/extract-text` or
`/v1/multi-image/analyze` and spend Bedrock vision inference, with no account,
no per-user budget (`cached_budget_precheck` is per-user and needs auth, so it
cannot apply), and nothing between them and the model but a WAF rule at 100
requests / 5 min / IP.

WHAT THIS ADDS
==============
A shared secret that identifies the CALLER, carried in `X-Service-Token` and
sent only by our own backends. Same shape as the `iptv_internal_token` guard
that already protects `/v1/iptv/internal/refresh-due` — this generalises that
one-off into a dependency so it stops being copy-pasted per route.

DEFENCE IN DEPTH, NOT A REPLACEMENT. `X-Origin-Verify` keeps doing its job
(blocking the raw Function URL); this answers the separate question of whether
the caller is entitled to spend money. Both are required in production.

FAIL-CLOSED IN PRODUCTION, fail-open only where the secret is unset — matching
`origin_verify.py`'s documented behaviour so local dev and the test suite run
without faking infrastructure. `service_environment == "prod"` additionally
refuses to start without the secret rather than silently serving an open
endpoint, because "the guard quietly disabled itself" is precisely how this
class of gap appears in the first place.
"""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


def _expected() -> str:
    return (get_settings().service_token or "").strip()


def require_service_token(
    x_service_token: str | None = Header(default=None),
) -> None:
    """FastAPI dependency: only our own backends may call this route.

    Use on any route that spends money and has no per-user budget behind it.

    Raises 403 rather than 401: 401 invites a client to retry with
    credentials, and no browser client should ever hold this secret.
    """
    expected = _expected()

    if not expected:
        # Unset: local dev and tests. In prod this is unreachable because
        # `assert_service_auth_configured()` fails startup instead — a
        # silently disabled guard is the failure mode being fixed here.
        if get_settings().service_environment == "prod":
            log.error("service_token_missing_in_prod")
            raise HTTPException(status_code=503, detail="Service auth misconfigured")
        return

    # `compare_digest`, not `==`. These are secrets compared on every request
    # to an endpoint an attacker can call at will, which is the exact setting
    # where a timing side-channel is worth denying.
    if not x_service_token or not hmac.compare_digest(x_service_token, expected):
        # Deliberately no detail about WHY. A response that distinguishes
        # "missing" from "wrong" confirms the header name to a prober.
        log.warning("service_token_rejected", provided=bool(x_service_token))
        raise HTTPException(status_code=403, detail="forbidden")


def assert_service_auth_configured() -> None:
    """Fail startup in prod if the secret is absent.

    Called from the app factory. The alternative — booting and serving these
    routes wide open — is how nine money-spending endpoints came to be
    reachable by anyone in the first place.
    """
    settings = get_settings()
    if settings.service_environment == "prod" and not _expected():
        raise RuntimeError(
            "SERVICE_TOKEN is required in production: it guards the Bedrock "
            "endpoints that have no per-user budget behind them."
        )
