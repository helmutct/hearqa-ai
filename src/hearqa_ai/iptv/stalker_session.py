"""Play-time Stalker session cache + cmd resolver.

A Stalker channel's stored url is a raw ``cmd``; the real, short-lived stream URL is
minted by ``create_link`` AT PLAY TIME. We cache the authenticated portal SESSION
(handshake token) per source for a few minutes so a tap — plus its alt-cmd
fallbacks — doesn't re-handshake every time (mirrors ``xtream._vod_cache``). Shared
by the router's ``resolve-live`` endpoint and ``tune.py``'s Adi "play X" winner
resolution so both behave identically. In-memory per Lambda container; the cache is
wiped on cold start, so it only bounds re-handshakes WITHIN a container's life.
"""

from __future__ import annotations

import time

from hearqa_ai.iptv.creds_store import get_stalker_creds
from hearqa_ai.iptv.stalker import StalkerError, open_session, resolve_link
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_SESSIONS: dict[str, tuple[object, float]] = {}
_SESSION_TTL = 180.0  # seconds — portal tokens expire, so keep it short


async def _session(user_sub: str, source_id: str, country: str | None):
    cached = _SESSIONS.get(source_id)
    if cached and (time.monotonic() - cached[1]) < _SESSION_TTL:
        return cached[0]
    creds = await get_stalker_creds(user_sub, source_id)
    if not creds:
        return None
    session = await open_session(creds, country=country)
    _SESSIONS[source_id] = (session, time.monotonic())
    return session


async def resolve_cmd(
    user_sub: str, source_id: str, cmd: str, *, country: str | None = None,
) -> str | None:
    """Resolve a stalker ``cmd`` → a real, short-lived stream URL, with ONE
    re-handshake retry on token expiry.

    Returns the URL on success; returns ``None`` when the portal creds are missing
    (caller should tell the user to reconnect). Raises ``StalkerError`` when the
    portal is reachable but won't mint a link for this channel (caller → 502)."""
    session = await _session(user_sub, source_id, country)
    if session is None:
        return None
    try:
        return await resolve_link(session, cmd)
    except StalkerError:
        # Token may have expired mid-life → drop the cache, re-open once, retry.
        _SESSIONS.pop(source_id, None)
        session = await _session(user_sub, source_id, country)
        if session is None:
            return None
        return await resolve_link(session, cmd)  # may raise StalkerError → caller 502


__all__ = ["resolve_cmd"]
