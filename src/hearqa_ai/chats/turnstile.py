"""Cloudflare Turnstile verification for anonymous Adi.

We require a Turnstile token from message 3 onward on /v1/chats/anon
so casual bot abuse hits a wall before our IP cap. Operator action:
create site + secret keys in the Cloudflare dashboard and set
`TURNSTILE_SECRET_KEY` via Secrets Manager.
"""

from __future__ import annotations

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


async def verify_turnstile_token(token: str | None, remote_ip: str | None) -> bool:
    """Returns True when the token validates. Returns True (fail-open)
    when no secret is configured — supports local dev + tests without
    Turnstile infrastructure. Returns False on any explicit
    challenges.cloudflare.com rejection.

    Empty token → False (caller should require one once the threshold
    fires; this helper only validates, doesn't decide policy).
    """
    settings = get_settings()
    if not settings.turnstile_secret_key:
        return True  # local / test env without Turnstile

    if not token:
        return False

    payload = {"secret": settings.turnstile_secret_key, "response": token}
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(VERIFY_URL, data=payload)
    except Exception:
        log.warning("turnstile_verify_network_error", exc_info=True)
        return False

    try:
        body = response.json()
    except Exception:
        log.warning("turnstile_verify_bad_response", status=response.status_code)
        return False

    ok = bool(body.get("success"))
    if not ok:
        log.info(
            "turnstile_verify_rejected",
            error_codes=body.get("error-codes"),
            hostname=body.get("hostname"),
        )
    return ok
