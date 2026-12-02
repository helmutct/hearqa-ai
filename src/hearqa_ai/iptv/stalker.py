"""Stalker / Ministra (MAG portal) client — the third IPTV source type.

A Stalker portal is NOT an M3U playlist and NOT an Xtream login; it is the
middleware Infomir built for MAG set-top boxes. Identity is a **MAC address**
(not a username/password), the box does a **handshake** to get a short-lived
token, then pulls the channel list — and crucially each channel's playable URL
is **ephemeral**: the box calls ``create_link`` at play time to turn the
channel's stored ``cmd`` into a real stream URL that expires. That resolve-on-play
model is the architectural difference from M3U/Xtream (whose stream URLs are
stable), so this module exposes ``resolve_link()`` for the proxy/tune path to
call at play time rather than caching a dead URL.

Design intent (anti-overfit): this is built to the *protocol* as implemented by
maintained open clients (stalkerhek, MAG firmware behaviour), robust across
portal builds — endpoint discovery (``portal.php`` vs ``server/load.php``),
tolerant JSON parsing, MAG-emulation headers — NOT to any single portal. Every
panel-origin request goes through the same residential-:mod:`egress` fallback we
use for Xtream, so a Cloudflare/geo-shielded portal is handled the same way.

Nothing here is wired into the front door yet; the registration endpoint + the
play-time resolve are added once this is verified against a live portal.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit, urlunsplit

from hearqa_ai.iptv import egress
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Cap on a portal JSON response. Channel lists are big but bounded; this guards
# the Lambda against a hostile/misconfigured portal streaming forever.
_MAX_JSON_BYTES = 24 * 1024 * 1024  # 24 MB

# MAG-250 emulation. Many portals reject a non-MAG User-Agent outright, so this
# is the load-bearing "look like a set-top box" signal — kept literal on purpose.
_MAG_UA = (
    "Mozilla/5.0 (QtEmbedded; U; Linux; C) AppleWebKit/533.3 "
    "(KHTML, like Gecko) MAG200 stbapp ver: 2 rev: 250 Safari/533.3"
)
_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
# A portal's "cmd" is often prefixed with a launcher token ("ffmpeg ", "auto ")
# before the real URL — strip it to get a playable address.
_CMD_PREFIX_RE = re.compile(r"^\s*(?:ffmpeg|auto|matrix|mpts)\s+", re.IGNORECASE)


class StalkerError(Exception):
    """Plain-English, user-surfaceable Stalker portal failure."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(slots=True)
class StalkerCreds:
    """A Stalker portal identity. The MAC is the secret (stored KMS-encrypted,
    masked at rest — same treatment as an Xtream password)."""

    portal_url: str  # base, e.g. http://host:8080  (path normalized away)
    mac: str  # 00:1A:79:XX:XX:XX

    def host(self) -> str:
        return urlsplit(self.portal_url).hostname or self.portal_url


def normalize_portal(raw: str) -> str:
    """Reduce any portal-ish URL a user might paste to a clean scheme://host:port
    base. People paste ``http://host:8080/c/``, ``…/stalker_portal/``,
    ``…/portal.php`` — all of which mean the same server root. We discover the
    real API path ourselves, so strip everything down to the origin."""
    raw = (raw or "").strip()
    if not raw:
        raise StalkerError("Enter your portal address.")
    if "://" not in raw:
        raw = "http://" + raw
    parts = urlsplit(raw)
    if not parts.hostname:
        raise StalkerError("That portal address doesn't look right.")
    # Keep scheme + host(:port) only; drop path/query/fragment.
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def validate_mac(mac: str) -> str:
    mac = (mac or "").strip().upper()
    if not _MAC_RE.match(mac):
        raise StalkerError("Enter a MAC like 00:1A:79:AA:BB:CC.")
    return mac


def stalker_source_id(portal_url: str, mac: str) -> str:
    """Deterministic per-(portal, MAC) source id — mirrors ``xtream_source_id``.
    The MAC is the box identity (like an Xtream username), so it's part of the key;
    the hash never reveals it. Per-(portal,MAC) so two MACs on one portal are two
    sources, and re-adding the same line reuses the same cache rows. 's' prefix
    distinguishes it from xtream ('x') ids at a glance."""
    raw = f"{portal_url.lower()}|{mac.upper()}"
    return "s" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:23]


# Candidate API base paths, in priority order. Portals are built on one of these
# two conventions; we try each until one handshakes (endpoint discovery, so we're
# not hard-coded to a single portal's layout).
_API_PATHS = ("/portal.php", "/server/load.php", "/stalker_portal/server/load.php")


def _headers(creds: StalkerCreds, token: str | None) -> dict[str, str]:
    """MAG-emulation headers shared by every request. The token (once we have it)
    rides as a Bearer header; the MAC rides as a cookie — both are required by
    most portals for the authenticated calls."""
    h = {
        "User-Agent": _MAG_UA,
        "Accept": "*/*",
        "X-User-Agent": "Model: MAG250; Link: WiFi",
        "Cookie": f"mac={creds.mac}; stb_lang=en; timezone=Europe/London",
    }
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _api_url(portal: str, path: str, query: str) -> str:
    return f"{portal}{path}?{query}&JsHttpRequest=1-xml"


async def _get_json(
    portal: str, path: str, query: str, creds: StalkerCreds, token: str | None,
    *, country: str | None,
) -> dict:
    """One authenticated portal GET → parsed JSON ``js`` payload envelope.

    Uses the egress-fallback fetch so a Cloudflare/geo-shielded portal is reached
    through the residential exit, exactly like Xtream. Raises StalkerError with a
    plain-English message on any failure."""
    url = _api_url(portal, path, query)
    try:
        body = await egress.fetch_capped(
            url, _MAX_JSON_BYTES, headers=_headers(creds, token),
            timeout=20.0, country=country,
        )
    except Exception as exc:
        raise StalkerError("We couldn't reach that portal. Check the address and try again.") from exc
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise StalkerError("That address didn't answer like a Stalker portal.") from exc
    if not isinstance(data, dict):
        raise StalkerError("That address didn't answer like a Stalker portal.")
    return data


async def _discover_and_handshake(creds: StalkerCreds, *, country: str | None) -> tuple[str, str]:
    """Find the working API path AND get a token in one pass. Returns
    ``(api_path, token)``. Tries each candidate path until one returns a token —
    this is the endpoint-discovery that keeps us portal-build-agnostic."""
    last: StalkerError | None = None
    reached_no_token = False
    for path in _API_PATHS:
        try:
            data = await _get_json(
                creds.portal_url, path, "type=stb&action=handshake&token=",
                creds, None, country=country,
            )
        except StalkerError as exc:
            last = exc
            continue
        token = ""
        js = data.get("js")
        if isinstance(js, dict):
            token = str(js.get("token") or "")
        if token:
            return path, token
        # The portal answered like a portal but gave no token — that's an
        # identity rejection (wrong MAC / not authorized), a more useful message
        # than a 404 on the *other* candidate paths we also try.
        reached_no_token = True
    if reached_no_token:
        raise StalkerError("That portal didn't accept this MAC — check the MAC address (or the line may be expired).")
    raise last or StalkerError("That portal didn't accept the handshake (wrong address or MAC).")


@dataclass(slots=True)
class StalkerSession:
    """A live, authenticated portal session: the discovered API path + token,
    reusable for the burst of calls in one refresh (or one play-time resolve)."""

    creds: StalkerCreds
    api_path: str
    token: str
    country: str | None = None

    async def _call(self, query: str) -> dict:
        return await _get_json(
            self.creds.portal_url, self.api_path, query, self.creds, self.token,
            country=self.country,
        )


async def open_session(creds: StalkerCreds, *, country: str | None = None) -> StalkerSession:
    """Handshake + (best-effort) profile so the portal marks the box authorized.
    Some portals gate the channel list behind a get_profile call, so we do it but
    never fail on it."""
    api_path, token = await _discover_and_handshake(creds, country=country)
    session = StalkerSession(creds=creds, api_path=api_path, token=token, country=country)
    # Best-effort authorization handshake follow-up — ignore failures, the list
    # call below is the real gate.
    try:
        await session._call("type=stb&action=get_profile")
    except StalkerError:
        pass
    return session


def _strip_cmd(cmd: str) -> str:
    """A channel ``cmd`` is like ``ffmpeg http://host/ch/123_`` — strip the
    launcher prefix to the real URL."""
    return _CMD_PREFIX_RE.sub("", (cmd or "").strip())


def _rows_of(data: dict) -> list[dict]:
    """Extract the channel-row array from a portal response, tolerating the two
    shapes seen in the wild: ``js.data`` (a list) and ``js`` itself being a list."""
    js = data.get("js")
    if isinstance(js, dict):
        d = js.get("data")
        if isinstance(d, list):
            return [r for r in d if isinstance(r, dict)]
    if isinstance(js, list):
        return [r for r in js if isinstance(r, dict)]
    return []


async def _fetch_ordered(session: StalkerSession, *, max_pages: int = 240) -> list[dict]:
    """Paginated fallback for portals that don't implement get_all_channels.
    Walks get_ordered_list (genre=* ) using the portal's own total_items /
    max_page_items to know when to stop. Page count is hard-capped so a
    misreporting portal can't loop forever."""
    out: list[dict] = []
    total: int | None = None
    page = 1
    while page <= max_pages:
        data = await session._call(
            f"type=itv&action=get_ordered_list&genre=*&fav=0&sortby=number&p={page}"
        )
        rows = _rows_of(data)
        if not rows:
            break
        out.extend(rows)
        if total is None:
            js = data.get("js")
            if isinstance(js, dict) and js.get("total_items") is not None:
                try:
                    total = int(js.get("total_items"))
                except (TypeError, ValueError):
                    total = None
        if total is not None and len(out) >= total:
            break
        page += 1
    return out


async def fetch_all_channels(session: StalkerSession) -> list[dict]:
    """Pull the full live channel list. Prefer the single get_all_channels call
    (most portals); if that portal build doesn't support it (empty), fall back to
    paginated get_ordered_list. Robust across both conventions."""
    rows = _rows_of(await session._call("type=itv&action=get_all_channels"))
    if rows:
        return rows
    return await _fetch_ordered(session)


async def fetch_genres(session: StalkerSession) -> dict[str, str]:
    """genre_id → title, for human group names on the channel rows."""
    try:
        data = await session._call("type=itv&action=get_genres")
    except StalkerError:
        return {}
    js = data.get("js")
    out: dict[str, str] = {}
    if isinstance(js, list):
        for g in js:
            if isinstance(g, dict):
                gid = str(g.get("id") or "")
                if gid:
                    out[gid] = str(g.get("title") or "")
    return out


async def resolve_link(session: StalkerSession, cmd: str) -> str:
    """Turn a channel ``cmd`` into a real, playable (but short-lived) stream URL
    via create_link — the call the proxy makes at play time. The portal returns
    the launch command; strip the prefix to the URL."""
    q = "type=itv&action=create_link&cmd=" + quote(cmd, safe="")
    data = await session._call(q)
    js = data.get("js")
    real = ""
    if isinstance(js, dict):
        real = str(js.get("cmd") or js.get("url") or "")
    real = _strip_cmd(real)
    if not real:
        raise StalkerError("The portal didn't return a playable link for this channel.")
    return real


def build_channels(rows: list[dict], genres: dict[str, str]) -> list[object]:
    """Map get_all_channels rows → IptvChannel list. The channel ``url`` holds the
    raw ``cmd`` (resolved to a real URL at play time via :func:`resolve_link`);
    ``tvg_id`` = ``xmltv_id`` so a portal-supplied XMLTV guide joins on the exact
    branch. Tolerant of the usual per-portal field variance."""
    from hearqa_ai.iptv.m3u_parser import IptvChannel

    out: list[IptvChannel] = []
    for r in rows:
        name = str(r.get("name") or r.get("title") or "").strip()
        # Primary cmd, plus any alternate sources the portal lists under cmds[] —
        # kept as fallbacks (each is a cmd resolved at play time), mirroring the
        # M3U/Xtream duplication=recovery model.
        cmd = str(r.get("cmd") or "").strip()
        alts: list[str] = []
        cmds = r.get("cmds")
        if isinstance(cmds, list):
            for c in cmds:
                if isinstance(c, dict):
                    u = str(c.get("url") or c.get("cmd") or "").strip()
                    if u and u != cmd:
                        if not cmd:
                            cmd = u
                        elif u not in alts:
                            alts.append(u)
        if not cmd or not name:
            continue
        # Genre id + EPG id each have two field-name conventions in the wild.
        gid = str(r.get("tv_genre_id") or r.get("genre_id") or "")
        tvg = str(r.get("xmltv_id") or r.get("epg_id") or "").strip()
        out.append(IptvChannel(
            tvg_id=tvg,
            name=name,
            logo=(str(r.get("logo") or "").strip() or None),
            group=genres.get(gid, ""),
            country=None,
            language=None,
            url=cmd,  # raw cmd — resolved to a real URL at play time
            stream_format="unknown",
            alt_urls=alts[:6],
        ))
    return out


__all__ = [
    "StalkerCreds",
    "StalkerError",
    "StalkerSession",
    "build_channels",
    "fetch_all_channels",
    "fetch_genres",
    "normalize_portal",
    "open_session",
    "resolve_link",
    "stalker_source_id",
    "validate_mac",
]
