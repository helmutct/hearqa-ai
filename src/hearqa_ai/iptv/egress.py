"""Smart egress for IPTV panel-origin requests.

Many IPTV provider panels sit behind Cloudflare (or a geo-fence) that returns a
403/503 challenge to datacenter IPs — our Lambda runs in AWS us-east-1, so the
panel *origin* (the M3U / XMLTV / VOD JSON catalog and the stream-redirect hop)
gets blocked, even though the user's credentials are valid and their own
residential IP loads everything fine. The actual media usually lives on an open
CDN (e.g. BunnyCDN) reached via a redirect, so once the catalog is in and the
redirect is resolved, playback streams fine through the normal proxy.

This module makes panel-origin fetches resilient with a single rule:

  1. Try DIRECT (free, fast) — works for every open / permissive panel.
  2. If the response looks like an EDGE block (a 403/429/503 served by a
     Cloudflare-class shield, or a connection reset), retry ONCE through a
     configured residential / geo-matched egress proxy.
  3. Genuine origin errors (401 wrong password, 404, dead host) are NOT an edge
     block, so they are surfaced immediately — the user gets the honest reason.

Egress is configured by one secret, ``IPTV_EGRESS_PROXY_URL``, in the universal
``scheme://user:pass@host:port`` form every residential-proxy vendor exposes. It
MAY contain a ``{cc}`` placeholder, substituted with the caller's country code
(or ``IPTV_EGRESS_DEFAULT_CC``) for a geo-matched exit. When it is empty,
behaviour is byte-for-byte identical to a plain direct fetch — zero cost, zero
risk — so this is safe to ship before any proxy is provisioned.

Only the small, infrequent panel-origin requests use the proxy; the heavy media
bytes never do (they flow from the open CDN through the normal stream proxy), so
residential-proxy bandwidth stays tiny.
"""

from __future__ import annotations

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Default browser-ish UA — some panels reject obviously-scripted agents.
_DEFAULT_UA = "Mozilla/5.0 (compatible; HearQA/1.0)"

# HTTP statuses that, when served by a Cloudflare-class edge, mean the EDGE
# blocked us (bot / datacenter / geo) rather than the origin returning a real
# error. A residential egress can get past these; a genuine 401/404 cannot, so
# those are deliberately excluded.
_EDGE_BLOCK_STATUSES = {403, 429, 503}


def egress_configured() -> bool:
    """True when a residential egress proxy is set — i.e. the fallback is live."""
    return bool((get_settings().iptv_egress_proxy_url or "").strip())


def _proxy_for(country: str | None) -> str | None:
    """Resolve the proxy URL for a country hint, or ``None`` when unconfigured.

    Substitutes the ``{cc}`` placeholder with the lower-cased country code (or
    the configured default), so a single secret can target per-country exits.
    """
    settings = get_settings()
    base = (settings.iptv_egress_proxy_url or "").strip()
    if not base:
        return None
    cc = (country or settings.iptv_egress_default_cc or "").strip().lower()
    return base.replace("{cc}", cc)


def looks_blocked(
    *,
    status: int | None = None,
    headers: httpx.Headers | None = None,
    exc: Exception | None = None,
) -> bool:
    """Heuristic: does this response / exception look like an EDGE block a
    residential egress could get past (vs a genuine origin error)?"""
    if exc is not None:
        # A connection reset / read failure can be a silent drop of a datacenter
        # IP — worth one egress retry. Timeouts on a slow origin are NOT (the
        # proxy adds latency), so ReadTimeout is intentionally excluded.
        return isinstance(
            exc,
            (
                httpx.ConnectError,
                httpx.ConnectTimeout,
                httpx.ReadError,
                httpx.RemoteProtocolError,
            ),
        )
    if status in _EDGE_BLOCK_STATUSES and headers is not None:
        server = (headers.get("server") or "").lower()
        if "cloudflare" in server or headers.get("cf-ray") or headers.get("cf-mitigated"):
            return True
    return False


async def _open(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float | httpx.Timeout,
    follow_redirects: bool,
    proxy: str | None,
) -> tuple[httpx.Response, httpx.AsyncClient]:
    """Open a streaming GET. Returns (response, client); both must be closed by
    the caller. Status + headers are available before the body is read."""
    client = httpx.AsyncClient(
        timeout=timeout, follow_redirects=follow_redirects, proxy=proxy,
    )
    try:
        resp = await client.send(
            client.build_request("GET", url, headers=headers), stream=True,
        )
    except Exception:
        await client.aclose()
        raise
    return resp, client


async def open_stream(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = True,
    country: str | None = None,
) -> tuple[httpx.Response, httpx.AsyncClient]:
    """Streaming GET, direct-first with a single residential-egress retry on an
    edge block. Returns ``(response, client)`` — the caller MUST close both
    (``await response.aclose(); await client.aclose()``) once the body is
    consumed. When no egress is configured this is exactly a direct fetch.

    The response's status + headers are inspected before its body is touched, so
    a block is detected without consuming the (blocked) body.
    """
    hdrs = {"User-Agent": _DEFAULT_UA, **(headers or {})}
    proxy = _proxy_for(country)

    # Attempt 1 — direct.
    try:
        resp, client = await _open(
            url, headers=hdrs, timeout=timeout,
            follow_redirects=follow_redirects, proxy=None,
        )
    except Exception as exc:
        if proxy and looks_blocked(exc=exc):
            log.info("iptv_egress_retry", reason="connect-error", err=type(exc).__name__)
            return await _open(
                url, headers=hdrs, timeout=timeout,
                follow_redirects=follow_redirects, proxy=proxy,
            )
        raise

    # Attempt 2 — edge block detected on the direct response → retry via proxy.
    if proxy and looks_blocked(status=resp.status_code, headers=resp.headers):
        log.info("iptv_egress_retry", reason="edge-block", status=resp.status_code)
        await resp.aclose()
        await client.aclose()
        return await _open(
            url, headers=hdrs, timeout=timeout,
            follow_redirects=follow_redirects, proxy=proxy,
        )
    return resp, client


async def _read_capped(resp: httpx.Response, max_bytes: int) -> bytes:
    """Read a streaming body with a hard byte cap (OOM guard)."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"upstream body exceeded {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


async def fetch_capped(
    url: str,
    max_bytes: int,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = True,
    country: str | None = None,
) -> bytes:
    """Direct-first (egress-fallback) streaming GET with a hard byte cap.

    Aborts the body read once ``max_bytes`` is exceeded so a malicious /
    mis-configured upstream can't OOM the Lambda. Raises on a non-2xx status
    (after the egress retry has had its chance)."""
    resp, client = await open_stream(
        url, headers=headers, timeout=timeout,
        follow_redirects=follow_redirects, country=country,
    )
    try:
        resp.raise_for_status()
        return await _read_capped(resp, max_bytes)
    finally:
        await resp.aclose()
        await client.aclose()


class _EdgeBlocked(Exception):
    """Internal: the panel edge (Cloudflare/geo) blocked this attempt."""


# Capability of a provider panel as seen FROM the server, for source routing.
# server = our datacenter (or the residential egress) can fetch the catalog, so
#          it works on every client incl. the browser PWA.
# client = the panel edge-blocks datacenter IPs and no egress got past it — only
#          the user's own home-network device (TV/phone app) can reach it.
# error  = a genuine failure (DNS, timeout, dead host, non-edge 4xx/5xx).
ACCESS_SERVER = "server"
ACCESS_CLIENT = "client"
ACCESS_ERROR = "error"


async def fetch_classified(
    url: str,
    max_bytes: int,
    *,
    headers: dict[str, str] | None = None,
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = True,
    country: str | None = None,
) -> tuple[bytes | None, str]:
    """Fetch + classify panel reachability for capability detection.

    Returns ``(body, access)``:
      - ``(bytes, "server")`` — fetched OK (direct, or via the residential egress
        if one is configured). Body present, usable by the caller.
      - ``(None, "client")`` — the panel EDGE-BLOCKED us and no egress could get
        past it; only the user's own home-network device can fetch it. Body None.
      - ``(None, "error")`` — a genuine failure unrelated to edge blocking.

    This is the single signal that drives per-source routing (server-cacheable vs
    must-be-fetched-by-the-TV/phone-app). With no proxy configured, an edge block
    deterministically classifies as ``client``.
    """
    hdrs = {"User-Agent": _DEFAULT_UA, **(headers or {})}
    proxy = _proxy_for(country)

    async def _via(p: str | None) -> bytes:
        resp, client = await _open(
            url, headers=hdrs, timeout=timeout,
            follow_redirects=follow_redirects, proxy=p,
        )
        try:
            if looks_blocked(status=resp.status_code, headers=resp.headers):
                raise _EdgeBlocked()
            resp.raise_for_status()
            return await _read_capped(resp, max_bytes)
        finally:
            await resp.aclose()
            await client.aclose()

    # Attempt 1 — direct.
    try:
        return await _via(None), ACCESS_SERVER
    except _EdgeBlocked:
        pass  # an HTTP edge-block RESPONSE (403/429/503 + Cloudflare) → client
    except Exception as exc:
        # A connection / DNS / genuine-HTTP failure (no edge-block response). This
        # is "error" (dead host, typo, not a panel) — NOT "client" — because a real
        # Cloudflare block answers with a 403 page, it doesn't silently drop. The
        # ONE exception: if a residential egress is configured AND this looks like a
        # silent datacenter drop, give the proxy a single chance.
        if proxy and looks_blocked(exc=exc):
            try:
                return await _via(proxy), ACCESS_SERVER
            except Exception:
                return None, ACCESS_ERROR
        log.info("iptv_classify_error", host_err=type(exc).__name__)
        return None, ACCESS_ERROR

    # Direct returned an HTTP edge block. Try the residential egress if configured;
    # if none (or it also fails), the panel is reachable only from a home IP.
    if proxy:
        try:
            return await _via(proxy), ACCESS_SERVER
        except Exception:
            log.info("iptv_classify_proxy_failed")
            return None, ACCESS_CLIENT
    return None, ACCESS_CLIENT


__all__ = [
    "ACCESS_CLIENT",
    "ACCESS_ERROR",
    "ACCESS_SERVER",
    "egress_configured",
    "fetch_capped",
    "fetch_classified",
    "looks_blocked",
    "open_stream",
]
