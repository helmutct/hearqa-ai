"""Xtream Codes provider support — host+user+pass → live + EPG + VOD.

An Xtream Codes panel (the dominant reseller backend) exposes everything from
three derived URLs off one ``{scheme}://{host}:{port}`` base + username/password:

  - ``get.php?type=m3u_plus``  → an extended-M3U the existing ``parse_m3u`` reads.
  - ``xmltv.php``              → XMLTV the existing parser + ``EpgIndex`` read, and
                                 because both sides come from the SAME provider the
                                 ids match on the **exact-id branch** (~100% EPG
                                 coverage, no fuzzy/LLM tier needed).
  - ``player_api.php``         → JSON API for login validation + the VOD/series
                                 catalog (Phase 2).

So Xtream support is mostly *credential handling + URL derivation*: store the
creds securely (``creds_store``), derive the two URLs, and feed them to the
existing ``refresh_source`` pipeline unchanged.

Security: the password is the user's paid subscription secret. It is NEVER
returned to the browser, never stored in the source META row, never logged, and
never embedded in a client-reachable URL — playback goes through the server-side
``stream_proxy`` which holds the credentialed URL.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, replace
from datetime import UTC
from urllib.parse import urlencode, urlsplit

from hearqa_ai.iptv import egress
from hearqa_ai.iptv.charset import decode_feed
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# player_api login is a small JSON doc — short timeout so a wrong host fails fast
# with a plain-English error instead of hanging the connect request.
_VALIDATE_TIMEOUT_SECONDS = 12.0
# user_info is tiny; cap the validate body so a non-panel URL that streams
# megabytes is rejected as "not a provider login" instead of buffering it.
_VALIDATE_MAX_BYTES = 2 * 1024 * 1024
_DEFAULT_PORT = 80
_USER_AGENT = "Mozilla/5.0 (compatible; HearQA/1.0)"

# Placeholder we substitute for the password in any URL persisted at rest, so a
# DynamoDB dump never reveals it. Consumers re-inject the real password (from the
# KMS-encrypted creds) at play time via ``unmask_password``.
PASSWORD_MASK = "__HQPW__"


def mask_password(url: str, password: str) -> str:
    """Replace the password substring in a URL with ``PASSWORD_MASK`` (no-op if
    either is empty)."""
    if not url or not password:
        return url
    return url.replace(password, PASSWORD_MASK)


def unmask_password(url: str, password: str) -> str:
    """Re-inject the real password into a masked URL for server-side playback."""
    if not url or not password:
        return url
    return url.replace(PASSWORD_MASK, password)


class XtreamError(Exception):
    """Raised when an Xtream panel rejects the login or is unreachable.

    Carries a plain-English ``message`` safe to surface to the user (never
    contains the password)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(slots=True)
class XtreamCreds:
    """A validated Xtream login. ``password`` is sensitive — never log/serialize."""

    host: str
    port: int
    username: str
    password: str
    scheme: str = "http"

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"


def parse_host_port_scheme(
    host: str, port: int | None, scheme: str | None,
) -> tuple[str, int, str]:
    """Normalize messy user input into ``(host, port, scheme)``.

    Users paste all kinds of things in the "host" box: a bare hostname, a full
    ``http://host:port`` URL, a ``host:port`` pair. Untangle them so the rest of
    the module works with clean parts. Explicit ``port``/``scheme`` args win when
    given; otherwise we infer from the pasted URL (default http:80).
    """
    raw = (host or "").strip()
    inferred_scheme = scheme
    inferred_port = port
    inferred_host = raw
    if "://" in raw:
        parts = urlsplit(raw)
        inferred_scheme = scheme or parts.scheme or "http"
        inferred_host = parts.hostname or ""
        inferred_port = port or parts.port
    elif ":" in raw and raw.count(":") == 1:
        # bare "host:port"
        h, _, p = raw.partition(":")
        inferred_host = h
        if inferred_port is None and p.isdigit():
            inferred_port = int(p)
    inferred_host = inferred_host.strip().strip("/")
    final_scheme = (inferred_scheme or "http").lower()
    if final_scheme not in ("http", "https"):
        final_scheme = "http"
    final_port = inferred_port or (443 if final_scheme == "https" else _DEFAULT_PORT)
    if not inferred_host:
        raise XtreamError("Enter your provider's server address.")
    return inferred_host, int(final_port), final_scheme


def _api_url(creds: XtreamCreds, path: str, **params: str) -> str:
    base_params = {"username": creds.username, "password": creds.password}
    base_params.update(params)
    return f"{creds.base_url}/{path}?{urlencode(base_params)}"


def derive_m3u_url(creds: XtreamCreds, output: str = "m3u8") -> str:
    """The extended-M3U playlist URL (live + VOD entries).

    ``output=m3u8`` makes live stream URLs HLS (``.m3u8``) so the existing
    HlsAdapter + stream proxy play them; ``ts`` would be raw MPEG-TS which the
    browser can't play without transcoding."""
    return _api_url(creds, "get.php", type="m3u_plus", output=output)


def derive_xmltv_url(creds: XtreamCreds) -> str:
    """The XMLTV EPG URL for this provider (matched ids by construction)."""
    return _api_url(creds, "xmltv.php")


def player_api_url(creds: XtreamCreds, **params: str) -> str:
    """The JSON player_api endpoint. No ``action`` → login info; with an
    ``action`` (Phase 2) → VOD/series catalog calls."""
    return _api_url(creds, "player_api.php", **params)


def xtream_source_id(host: str, port: int, username: str) -> str:
    """Deterministic per-(provider,user) source id. The password is EXCLUDED so a
    password change doesn't orphan the cache, and so the id never encodes the
    secret. Per-user (username in the hash) — unlike BYO M3U sources we do NOT
    dedupe across users, since each login is a distinct paid account/slot."""
    raw = f"{host.lower()}:{port}:{username}"
    return "x" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:23]


async def validate_login(
    creds: XtreamCreds, *, country: str | None = None,
) -> tuple[dict[str, object] | None, str]:
    """Confirm the credentials AND classify the panel's reachability.

    Returns ``(user_info, access)``:
      - ``(dict, "server")`` — our datacenter (or the configured egress) reached
        ``player_api`` and the login is valid; ``user_info`` carries
        status/expiry/max-connections.
      - ``(None, "client")`` — the panel **edge-blocks datacenter IPs**
        (Cloudflare / geo) so we could NOT verify from here, but the user's own
        home-network device can: the source registers as ``client`` and the
        TV/phone app validates + fetches it locally. This is NOT an error.
      - raises ``XtreamError`` on a genuine failure (unreachable / not a panel) or
        when the panel WAS reachable but the login is wrong / expired.
    """
    async def _try(c: XtreamCreds) -> tuple[bytes | None, str]:
        try:
            return await egress.fetch_classified(
                player_api_url(c), _VALIDATE_MAX_BYTES,
                headers={"User-Agent": _USER_AGENT},
                timeout=_VALIDATE_TIMEOUT_SECONDS, country=country,
            )
        except Exception:
            # A raw connection/DNS failure. `fetch_classified` normally converts
            # these to ACCESS_ERROR, but it can also propagate — either way this
            # is "no HTTP answer", which is what the https→http retry is for.
            return None, egress.ACCESS_ERROR

    body, access = await _try(creds)

    # SCHEME FALLBACK — https that never CONNECTS retries over http.
    #
    # A great many IPTV panels serve port 80 only, but users paste `https://`
    # out of habit (every other site on the web taught them to). The panel then
    # looks dead: there is no TLS listener at all, so there is no HTTP answer to
    # classify, and the honest ACCESS_CLIENT path — which defers validation to
    # the user's home-network device — is never reached. The error text then
    # sends them to re-read an address that was correct all along.
    #
    # Measured in production: three sources sat at status=error since 2026-07-24,
    # same owner, same minute. `jt0x.com:80` was OPEN (and is a working source
    # with 892 channels) while `jt0x.com:443` refused; same for trelx11.com.
    #
    # ⚠️ DELIBERATELY ONE-WAY. Downgrading https→http rescues a panel that is
    # otherwise unreachable. Upgrading http→https would push credentials at a
    # port the user did not choose, possibly with an invalid certificate — and
    # on Tizen a bad cert is unrecoverable (no TLS bypass exists there).
    #
    # ⚠️ ONLY ON ACCESS_ERROR. An edge block (ACCESS_CLIENT) and a panel that
    # answers (wrong password, expired) are both definitive: retrying would just
    # double the latency and bury the real cause.
    if access == egress.ACCESS_ERROR and creds.scheme == "https":
        alt = replace(creds, scheme="http", port=_DEFAULT_PORT)
        alt_body, alt_access = await _try(alt)
        if alt_access != egress.ACCESS_ERROR:
            log.info("xtream_scheme_fallback_http", host=creds.host)
            # Mutate the CALLER's creds: whatever validated is what must be
            # persisted, or every later refresh and probe goes back to the dead
            # port and the source rots after a seemingly successful import.
            creds.scheme, creds.port = "http", _DEFAULT_PORT
            body, access = alt_body, alt_access

    if access == egress.ACCESS_CLIENT:
        # Edge-blocked from our datacenter — defer validation to the home-network
        # client (the TV/phone app on the user's own IP). Honest, not an error.
        log.info("xtream_validate_client_only", host=creds.host)
        return None, egress.ACCESS_CLIENT
    if access == egress.ACCESS_ERROR or body is None:
        raise XtreamError(
            "We couldn't reach that server. Check the address and try again."
        )
    try:
        # decode_feed (not a hard utf-8): many BR/PT panels serve cp1252/latin-1,
        # where utf-8+replace turns "é" into "�" (mojibake — e.g. "CAZÉ TV" became
        # "CAZ� TV", which then can't be searched/matched). charset detection
        # recovers the accents; valid-utf-8 panels are unaffected.
        data = json.loads(decode_feed(body))
    except ValueError as exc:
        raise XtreamError(
            "That doesn't look like an IPTV provider login. Check the address."
        ) from exc
    user_info = data.get("user_info") if isinstance(data, dict) else None
    if not isinstance(user_info, dict) or str(user_info.get("auth")) != "1":
        raise XtreamError("Wrong username or password for this provider.")
    status = str(user_info.get("status") or "").lower()
    if status and status not in ("active", "trial"):
        # Expired / banned / disabled — surface honestly so the user knows it's
        # their subscription, not our app.
        raise XtreamError(
            "This subscription isn't active with your provider right now."
        )
    log.info(
        "xtream_validate_ok",
        host=creds.host,
        status=status or "unknown",
        max_conn=str(user_info.get("max_connections") or ""),
    )
    return user_info, egress.ACCESS_SERVER


# --- VOD / Series catalog (player_api.php actions) ---------------------------
# Bounded fetch budget — the catalog can be large; cap to keep registration
# within the gateway budget and memory sane.
_CATALOG_TIMEOUT_SECONDS = 25.0
_CATALOG_MAX_BYTES = 40 * 1024 * 1024


async def _fetch_json(
    creds: XtreamCreds, action: str, *, country: str | None = None, **params: str,
) -> object:
    """GET a player_api action and parse JSON. Returns [] / {} on any failure
    (VOD is best-effort and must never fail live registration). Goes through the
    egress helper so a Cloudflare-shielded panel's catalog still loads."""
    url = player_api_url(creds, action=action, **params)
    try:
        body = await egress.fetch_capped(
            url, _CATALOG_MAX_BYTES, headers={"User-Agent": _USER_AGENT},
            timeout=_CATALOG_TIMEOUT_SECONDS, country=country,
        )
        # Charset-aware decode (see validate_login) — recovers cp1252/latin-1
        # accents in channel/VOD names instead of mojibaking them.
        return json.loads(decode_feed(body))
    except Exception:
        log.warning("xtream_catalog_fetch_failed", action=action, host=creds.host, exc_info=True)
        return [] if action.startswith("get_") and "info" not in action else {}


async def fetch_live_categories(creds: XtreamCreds, *, country: str | None = None) -> list[dict]:
    data = await _fetch_json(creds, "get_live_categories", country=country)
    return data if isinstance(data, list) else []


async def fetch_live_streams(
    creds: XtreamCreds, category_id: str | None = None, *, country: str | None = None,
) -> list[dict]:
    """The provider's LIVE channels as compact structured JSON — the robust path
    for Xtream live (vs the giant ``get.php?type=m3u_plus`` which bundles the whole
    VOD catalog). ~100 KB for hundreds of channels instead of tens of MB."""
    params = {"category_id": category_id} if category_id else {}
    data = await _fetch_json(creds, "get_live_streams", country=country, **params)
    return data if isinstance(data, list) else []


async def fetch_vod_categories(creds: XtreamCreds) -> list[dict]:
    data = await _fetch_json(creds, "get_vod_categories")
    return data if isinstance(data, list) else []


# The full VOD catalog can be thousands of titles; re-fetching it on every
# "play/find a movie" query is the dominant latency. Cache the full list per
# source in warm-container memory so repeated lookups are instant. A movie
# catalog is quasi-static — providers add new releases ~daily, so a multi-hour
# TTL is safe (a brand-new title appearing a few hours late is fine), and the
# cache is wiped on every Lambda cold start anyway, so this really just bounds
# staleness WITHIN a container's life (≈ fetch once per container, not per query).
# Keyed by host:port:username (NEVER the password).
_vod_cache: dict[str, tuple[float, list[dict]]] = {}
_VOD_CACHE_TTL = 6 * 60 * 60.0  # 6 hours


async def fetch_vod_streams(creds: XtreamCreds, category_id: str | None = None) -> list[dict]:
    cache_key = f"{creds.host}:{creds.port}:{creds.username}" if category_id is None else None
    if cache_key is not None:
        hit = _vod_cache.get(cache_key)
        if hit is not None and (time.monotonic() - hit[0]) < _VOD_CACHE_TTL:
            return hit[1]
    params = {"category_id": category_id} if category_id else {}
    data = await _fetch_json(creds, "get_vod_streams", **params)
    result = data if isinstance(data, list) else []
    if cache_key is not None and result:
        _vod_cache[cache_key] = (time.monotonic(), result)
    return result


async def fetch_series_categories(creds: XtreamCreds) -> list[dict]:
    data = await _fetch_json(creds, "get_series_categories")
    return data if isinstance(data, list) else []


# Mirrors _vod_cache: the full series list (category_id=None) is what the category
# QUALITY ranking (see router.py's _rank_vod_categories) reads to group items by
# category without an extra per-category round-trip. Same quasi-static assumption.
_series_cache: dict[str, tuple[float, list[dict]]] = {}
_SERIES_CACHE_TTL = 6 * 60 * 60.0  # 6 hours


async def fetch_series(creds: XtreamCreds, category_id: str | None = None) -> list[dict]:
    cache_key = f"{creds.host}:{creds.port}:{creds.username}" if category_id is None else None
    if cache_key is not None:
        hit = _series_cache.get(cache_key)
        if hit is not None and (time.monotonic() - hit[0]) < _SERIES_CACHE_TTL:
            return hit[1]
    params = {"category_id": category_id} if category_id else {}
    data = await _fetch_json(creds, "get_series", **params)
    result = data if isinstance(data, list) else []
    if cache_key is not None and result:
        _series_cache[cache_key] = (time.monotonic(), result)
    return result


async def fetch_series_info(creds: XtreamCreds, series_id: str) -> dict:
    data = await _fetch_json(creds, "get_series_info", series_id=series_id)
    return data if isinstance(data, dict) else {}


async def fetch_vod_info(creds: XtreamCreds, vod_id: str) -> dict:
    """get_vod_info for one movie — the richest provider metadata Xtream exposes
    (plot, cast, director, genre, and often a tmdb_id). We use the tmdb_id as a
    free, exact Tier-0 seed for enrichment, and the rest as a graceful fallback
    when TMDB misses. Best-effort: {} on any failure."""
    data = await _fetch_json(creds, "get_vod_info", vod_id=vod_id)
    return data if isinstance(data, dict) else {}


async def detect_capabilities(
    creds: XtreamCreds, *, country: str | None = None,
) -> tuple[bool | None, bool | None]:
    """Probe whether this panel carries Movies / Series (a cheap categories
    call each). Returns ``(has_vod, has_series)`` — ``None`` for either when the
    probe failed (panel slow/unreachable), so the caller can leave it unknown
    rather than wrongly claiming a section is empty. Never raises."""
    async def _count(action: str) -> bool | None:
        try:
            data = await _fetch_json(creds, action, country=country)
            return bool(isinstance(data, list) and len(data) > 0)
        except Exception:
            return None

    vod, series = await asyncio.gather(
        _count("get_vod_categories"), _count("get_series_categories"),
    )
    return vod, series


def _s(value: object, default: str = "") -> str:
    """Coerce a panel field to a clean string. Panels send ints, None, nested
    dicts — never trust the type."""
    if value is None:
        return default
    if isinstance(value, (str, int, float)):
        return str(value)
    return default


def _int(value: object) -> int | None:
    """Coerce a panel field (often a string like "7" or 1) to an int, or None."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    if isinstance(value, float):
        return int(value)
    return None


def _tmdb_int(*values: object) -> int | None:
    """First positive int across the candidate fields (panels spell it
    ``tmdb_id`` or ``tmdb``, as int or string). 0/empty/non-numeric → None."""
    for v in values:
        s = _s(v).strip()
        if s.isdigit() and int(s) > 0:
            return int(s)
    return None


def _first_url(value: object) -> str | None:
    """A backdrop field is sometimes a list of URLs, sometimes a string."""
    if isinstance(value, list):
        for x in value:
            s = _s(x).strip()
            if s:
                return s
        return None
    s = _s(value).strip()
    return s or None


def parse_vod_info(stream_id: str, info: object) -> dict:
    """Normalize get_vod_info → the provider's rich movie metadata.

    Shape varies by panel: ``{info:{...}, movie_data:{...}}`` is typical but
    ``info`` may be ``[]`` and fields may be int/str. We extract the tmdb_id
    (the prize — a free exact enrichment seed) plus plot/cast/genre/etc. as a
    graceful fallback when TMDB itself has no match."""
    payload = info if isinstance(info, dict) else {}
    meta = payload.get("info")
    if not isinstance(meta, dict):
        meta = {}
    movie = payload.get("movie_data")
    if not isinstance(movie, dict):
        movie = {}
    date = _s(meta.get("releasedate") or meta.get("release_date"))
    return {
        "stream_id": _s(movie.get("stream_id")) or stream_id,
        "name": _s(movie.get("name") or meta.get("name")) or None,
        "tmdb_id": _tmdb_int(meta.get("tmdb_id"), meta.get("tmdb"), movie.get("tmdb_id")),
        "plot": _s(meta.get("plot") or meta.get("description")) or None,
        "cast": _s(meta.get("cast") or meta.get("actors")) or None,
        "director": _s(meta.get("director")) or None,
        "genre": _s(meta.get("genre")) or None,
        "year": (date[:4] if date[:4].isdigit() else None),
        "rating": _s(meta.get("rating")) or None,
        "backdrop": _first_url(meta.get("backdrop_path") or meta.get("backdrop")),
        "icon": _s(meta.get("movie_image") or meta.get("cover_big")) or None,
        "trailer": _s(meta.get("youtube_trailer")) or None,
        "ext": _s(movie.get("container_extension")) or None,
    }


def parse_vod_items(raw: object, is_series: bool) -> list[dict]:
    """Normalize a get_vod_streams / get_series list into uniform items.

    Robust to real-panel variance: ``raw`` may not be a list; items may use
    ``name`` or ``title``; ids/ext may be ints; icon may be ``cover``,
    ``stream_icon``, or ``cover_big``. Anything without an id is dropped."""
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        name = _s(it.get("name") or it.get("title"))
        if is_series:
            sid = _s(it.get("series_id"))
            icon = it.get("cover") or it.get("cover_big") or it.get("stream_icon")
            ext = ""
        else:
            sid = _s(it.get("stream_id"))
            icon = it.get("stream_icon") or it.get("cover") or it.get("movie_image")
            ext = _s(it.get("container_extension"))
        if not sid:
            continue
        out.append({
            "id": sid,
            "name": name or sid,
            "icon": _s(icon) or None,
            "category_id": _s(it.get("category_id")) or None,
            "ext": ext or None,
            "kind": "series" if is_series else "movie",
            # Provider "added" epoch (when the title landed in the catalog) → the
            # "Recently added" sort in the grid browse. Best-effort; may be absent.
            "added": _int(it.get("added") or it.get("last_modified")),
            # Many panels include a tmdb id right in the list — a free, exact
            # enrichment seed (skips both get_vod_info AND a TMDB search).
            "tmdb_id": _tmdb_int(it.get("tmdb_id"), it.get("tmdb")),
        })
    return out


def parse_vod_categories(raw: object) -> list[dict]:
    """Normalize get_vod_categories / get_series_categories."""
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        cid = _s(c.get("category_id"))
        if cid:
            out.append({"category_id": cid, "name": _s(c.get("category_name")) or "—"})
    return out


def parse_series_detail(series_id: str, info: object) -> dict:
    """Normalize get_series_info into {name, plot, cover, seasons{season:[eps]}}.

    Hardened against the documented quirks: the whole payload may be a list or
    ``{}``; ``info`` may be ``[]`` instead of a dict; ``episodes`` may be a list
    or a dict keyed by season; episode ``id``/``episode_num`` may be int or str."""
    payload = info if isinstance(info, dict) else {}
    meta = payload.get("info")
    if not isinstance(meta, dict):
        meta = {}
    episodes_raw = payload.get("episodes")
    seasons: dict[str, list[dict]] = {}

    def _add_episode(season_key: str, ep: object) -> None:
        if not isinstance(ep, dict):
            return
        eid = _s(ep.get("id"))
        if not eid:
            return
        num_raw = _s(ep.get("episode_num"))
        seasons.setdefault(season_key, []).append({
            "episode_id": eid,
            "title": _s(ep.get("title") or ep.get("name") or (f"Episode {num_raw}" if num_raw else "Episode")).strip(),
            "season": int(season_key) if season_key.isdigit() else 0,
            "episode": int(num_raw) if num_raw.isdigit() else 0,
            "ext": _s(ep.get("container_extension")) or None,
        })

    if isinstance(episodes_raw, dict):
        for season, eps in episodes_raw.items():
            if isinstance(eps, list):
                for ep in eps:
                    _add_episode(_s(season), ep)
    elif isinstance(episodes_raw, list):
        # Some panels return a flat list; bucket by each episode's season field.
        for ep in episodes_raw:
            season = _s(ep.get("season")) if isinstance(ep, dict) else "1"
            _add_episode(season or "1", ep)

    return {
        "series_id": series_id,
        "name": _s(meta.get("name")),
        "plot": _s(meta.get("plot")) or None,
        "cover": _s(meta.get("cover") or meta.get("cover_big")) or None,
        # tmdb_id when the panel supplies it → free exact enrichment seed.
        "tmdb_id": _tmdb_int(meta.get("tmdb_id"), meta.get("tmdb")),
        "seasons": seasons,
    }


def build_live_play_url(creds: XtreamCreds, stream_id: str, output: str = "m3u8") -> str:
    """Credentialed live-stream URL. ``output=m3u8`` → HLS (browser/PWA-friendly);
    the channels endpoint flips it to ``.ts`` for the TV's AVPlay on demand."""
    output = (output or "m3u8").lstrip(".")
    return f"{creds.base_url}/live/{creds.username}/{creds.password}/{stream_id}.{output}"


def build_live_channels(
    streams: object, categories: object, creds: XtreamCreds, *, output: str = "m3u8",
) -> list[IptvChannel]:
    """Map get_live_streams JSON → IptvChannel list. tvg-id = epg_channel_id, so
    the provider's xmltv ids match on the exact branch (~100% EPG). Robust to the
    usual panel variance (ints, missing fields)."""
    from hearqa_ai.iptv.m3u_parser import IptvChannel

    cats = {}
    if isinstance(categories, list):
        for c in categories:
            if isinstance(c, dict):
                cid = _s(c.get("category_id"))
                if cid:
                    cats[cid] = _s(c.get("category_name")) or ""
    fmt = "hls" if output == "m3u8" else ("ts" if output == "ts" else "unknown")
    out: list[IptvChannel] = []
    if not isinstance(streams, list):
        return out
    for s in streams:
        if not isinstance(s, dict):
            continue
        sid = _s(s.get("stream_id"))
        if not sid:
            continue
        archive = _int(s.get("tv_archive")) or 0
        out.append(IptvChannel(
            tvg_id=_s(s.get("epg_channel_id")),
            name=_s(s.get("name")) or sid,
            logo=_s(s.get("stream_icon")) or None,
            group=cats.get(_s(s.get("category_id")), ""),
            country=None,
            language=None,
            url=build_live_play_url(creds, sid, output),
            stream_format=fmt,
            stream_id=sid,
            tv_archive=archive > 0,
            tv_archive_days=_int(s.get("tv_archive_duration")) or 0,
        ))
    return out


def build_timeshift_url(
    creds: XtreamCreds, stream_id: str, start_epoch: int, duration_min: int, output: str = "ts",
) -> str:
    """Catch-up / replay URL for a PAST programme. The standard Xtream timeshift
    path: /timeshift/{user}/{pass}/{duration_min}/{YYYY-MM-DD:HH-MM}/{stream}.{ext}
    (start in the SERVER's local time, which is what the EPG times are in). The TV
    plays it like VOD (seekable)."""
    from datetime import datetime
    output = (output or "ts").lstrip(".")
    start = datetime.fromtimestamp(int(start_epoch), tz=UTC).strftime("%Y-%m-%d:%H-%M")
    return f"{creds.base_url}/timeshift/{creds.username}/{creds.password}/{int(duration_min)}/{start}/{stream_id}.{output}"


def build_vod_play_url(creds: XtreamCreds, stream_id: str, ext: str = "mp4") -> str:
    """Credentialed direct URL for a movie. Built fresh from creds at play time —
    never stored. Caller wraps it in the secure (encrypted) proxy."""
    ext = (ext or "mp4").lstrip(".")
    return f"{creds.base_url}/movie/{creds.username}/{creds.password}/{stream_id}.{ext}"


def build_series_play_url(creds: XtreamCreds, episode_id: str, ext: str = "mp4") -> str:
    """Credentialed direct URL for a series episode (same caveats as movies)."""
    ext = (ext or "mp4").lstrip(".")
    return f"{creds.base_url}/series/{creds.username}/{creds.password}/{episode_id}.{ext}"


__all__ = [
    "PASSWORD_MASK",
    "XtreamCreds",
    "XtreamError",
    "build_live_channels",
    "build_live_play_url",
    "build_series_play_url",
    "build_vod_play_url",
    "derive_m3u_url",
    "derive_xmltv_url",
    "detect_capabilities",
    "fetch_live_categories",
    "fetch_live_streams",
    "fetch_series",
    "fetch_series_categories",
    "fetch_series_info",
    "fetch_vod_categories",
    "fetch_vod_info",
    "fetch_vod_streams",
    "mask_password",
    "parse_host_port_scheme",
    "parse_vod_info",
    "player_api_url",
    "unmask_password",
    "validate_login",
    "xtream_source_id",
]
