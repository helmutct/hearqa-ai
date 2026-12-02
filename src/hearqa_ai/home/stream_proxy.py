"""Home stream proxy — relay http/CORS-broken IPTV channels over https.

Why
===
A free-IPTV channel URL is often plain ``http://`` or lacks CORS headers,
so it can't play inside the secure (https) PWA — Chromium hard-blocks
mixed-content media and hls.js can't fetch CORS-less segments. This proxy
relays such a channel through ``GET /v1/home/stream``: it fetches the
origin server-side, upgrades the transport to https, adds permissive CORS,
injects a browser-like User-Agent/Referer, and **rewrites HLS manifests so
every segment / sub-playlist / key URL also flows back through the proxy**
(otherwise the browser would hit the http origin directly and re-trigger
the block).

Safety
======
- **Signed, not open:** every proxied URL carries an HMAC over the target
  URL (key = the C3 CloudFront origin secret). Only URLs the backend
  itself signed are honoured, so this is NOT an open relay.
- **SSRF-guarded:** the target must be http/https and resolve to a public
  IP — private / loopback / link-local / reserved ranges are rejected, so
  a signed URL can't be coerced into probing internal infrastructure.

Must stay active
================
``settings.stream_proxy_enabled`` is always ``True`` — NEVER disable it. The
live-TV / IPTV experience depends on it: most free streams fail direct
playback on mixed-content or CORS (often on their inner segments, even when
the manifest itself is https), so without the proxy they look "offline" even
when the stream is perfectly alive.

The proxy relays only what the USER's own configured source serves: nothing is
bundled, indexed or redistributed by this project.

Cost
====
Segment bytes transit the Lambda → pay-per-byte. Monitor egress as a task;
do NOT switch the proxy off to save cost — that breaks live TV.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from hearqa_ai.config import get_settings
from hearqa_ai.iptv import egress
from hearqa_ai.logging_config import get_logger

router = APIRouter(prefix="/v1/home", tags=["home"])
log = get_logger(__name__)

_UA = "Mozilla/5.0 (compatible; HearQA/1.0; +https://hearqa.com)"
_MANIFEST_CT = "application/vnd.apple.mpegurl"
_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')
_CORS = {
    # NOTE: do NOT set Access-Control-Allow-Origin here. The ai.hearqa.com CloudFront
    # distribution already attaches a valid CORS policy (ACAO: https://hearqa.com +
    # allow-credentials) to every response. Emitting our own ACAO ("*") too produced
    # TWO Access-Control-Allow-Origin headers on the GET, which browsers reject per the
    # CORS spec ("Failed to fetch" / status 0) — breaking ALL in-browser (PWA) live-TV
    # playback through the proxy. CloudFront owns the origin decision; we only add the
    # method/header hints + the no-cache directive below.
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Range, Origin, Accept",
    "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges",
    # Never let CloudFront cache a relayed manifest/segment (live edge moves).
    "Cache-Control": "no-store",
}


def _secret() -> bytes:
    return (get_settings().cloudfront_origin_secret or "hearqa-stream-proxy-dev").encode()


def _stream_base() -> str:
    """Public origin for proxied stream URLs. Prefers the cheaper bunny.net
    Pull Zone (stream.hearqa.com) when configured — it fronts this SAME
    ai.hearqa.com CloudFront/Lambda origin, just at ~1/8th the per-GB egress
    cost — falling back to ai_public_base_url unchanged when unset (today's
    behaviour, zero risk if the Pull Zone isn't provisioned yet)."""
    settings = get_settings()
    return (settings.stream_public_base_url or settings.ai_public_base_url).rstrip("/")


def _sign(url: str) -> str:
    return hmac.new(_secret(), url.encode(), hashlib.sha256).hexdigest()


def _b64(url: str) -> str:
    return base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def _unb64(s: str) -> str:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()


# --- Encrypted-target mode (credential-bearing sources, e.g. Xtream) ----------
# The legacy `u=` param is base64 of the target URL — REVERSIBLE, so the client
# can read it. That's fine for public free-IPTV URLs, but an Xtream stream URL
# embeds the user's password in its PATH, so it must never be client-readable.
# For those we AES-GCM-encrypt the target so `u=` is opaque; the proxy decrypts
# server-side. The HLS manifest rewriter propagates the SAME mode to every child
# segment/key URL (those also carry the password), so the password never reaches
# the browser at any depth. Key = SHA-256 of the origin secret (already in env);
# AES-GCM is authenticated, so encrypted-mode tokens need no separate HMAC.

def _aes_key() -> bytes:
    return hashlib.sha256(_secret()).digest()  # 32 bytes


def _encrypt_target(url: str) -> str:
    # Lazy import — cryptography is bundled (via python-jose[cryptography]) but
    # only the credentialed path needs it, so don't pay the import on cold start
    # for the common free-IPTV path.
    import os

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    ct = AESGCM(_aes_key()).encrypt(nonce, url.encode(), None)
    return base64.urlsafe_b64encode(nonce + ct).decode().rstrip("=")


def _decrypt_target(blob: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw = base64.urlsafe_b64decode(blob + "=" * (-len(blob) % 4))
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(_aes_key()).decrypt(nonce, ct, None).decode()


def _format_hint(url: str) -> str:
    """A `&f=hls|dash` query hint appended to the proxy URL so a NATIVE player
    (Tizen AVPlay) that can't read the file extension off this opaque proxy path
    still knows to set STREAMING_TYPE — an extension-less manifest URL otherwise
    gets mis-detected as a progressive file and fails with "not supported".
    Progressive segments/files (.ts/.mp4) get no hint (AVPlay needs none)."""
    low = url.split("?", 1)[0].lower()
    if low.endswith((".m3u8", ".m3u")):
        return "&f=hls"
    if low.endswith(".mpd"):
        return "&f=dash"
    return ""


def proxy_path(url: str, *, secure: bool = False, manifest_only: bool = False) -> str:
    """Signed (or encrypted), base-relative proxy path for ``url``.

    ``secure=True`` → AES-GCM-encrypt the target so it's opaque to the client
    (for credential-bearing URLs); otherwise the legacy base64+HMAC form. The
    ``f=`` format hint is informational (the /stream endpoint ignores it) — it
    only helps a native player pick the right STREAMING_TYPE for the opaque URL.

    ``manifest_only=True`` (``&m=1``) → the proxy normalizes ONLY the manifest
    (follows the redirect, rewrites segment URIs to ABSOLUTE CDN URLs) and the
    client fetches the heavy segment bytes STRAIGHT FROM THE CDN — collapsing
    per-segment Lambda egress to ~zero. For native clients (Tizen AVPlay, no
    CORS) on sources whose probe proved segments live on an open CDN with no
    path creds (``absoluteDirectOk``). The browser PWA never uses it (it needs
    the full relay for CORS)."""
    hint = _format_hint(url)
    mo = "&m=1" if manifest_only else ""
    if secure:
        return f"/v1/home/stream?u={_encrypt_target(url)}&e=1{mo}{hint}"
    return f"/v1/home/stream?u={_b64(url)}&s={_sign(url)}{mo}{hint}"


def proxied_channel_url(url: str, *, secure: bool = False, manifest_only: bool = False) -> str | None:
    """Absolute proxied URL for a channel. Used by the channel-list serializer
    + tuner to hand the player an https, CORS-clean, manifest-rewritten URL for
    every channel. ``secure=True`` encrypts the target (credentialed sources).
    ``manifest_only=True`` serves only the normalized manifest (segments direct
    from the CDN) — the bandwidth-cheap path for native clients. Returns None only
    if signing isn't possible — the proxy is meant to stay active (never disabled)."""
    settings = get_settings()
    if not settings.stream_proxy_enabled or not url:
        return None
    return _stream_base() + proxy_path(url, secure=secure, manifest_only=manifest_only)


def _is_public_host(host: str) -> bool:
    """SSRF guard: every resolved address for ``host`` must be a public IP."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        ip = info[4][0]
        try:
            addr = ipaddress.ip_address(ip.split("%", 1)[0])
        except ValueError:
            return False
        if (
            addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_reserved or addr.is_multicast or addr.is_unspecified
        ):
            return False
    return True


def _is_playlist_uri(url: str) -> bool:
    return url.split("?", 1)[0].lower().endswith((".m3u8", ".m3u"))


# Credentials-in-PATH (Xtream /live/{user}/{pass}/...). A URL like this must NEVER be
# emitted to the client in plaintext — even in manifest-only mode we relay it instead.
_PATH_CREDS_RE = re.compile(r"/(?:live|movie|series)/[^/]+/[^/]+/", re.I)


def _child_uri(absu: str, *, base: str, secure: bool, relay_segments: bool, is_playlist: bool) -> str:
    """Decide how a child URI is emitted. Full-relay → always through the proxy.
    Manifest-only → variant/sub PLAYLISTS still proxied (normalize their redirect, m=1
    propagated); a media SEGMENT/KEY/MAP goes DIRECT — UNLESS it carries creds in its
    PATH, in which case we relay it (defense-in-depth: the password-never-leaks invariant
    holds per-URI, independent of the upfront absoluteDirectOk probe flag)."""
    if relay_segments or is_playlist:
        return base + proxy_path(absu, secure=secure, manifest_only=not relay_segments)
    if secure and _PATH_CREDS_RE.search(urlsplit(absu).path):
        return base + proxy_path(absu, secure=secure, manifest_only=False)  # relay, hide creds
    return absu  # safe absolute CDN URL → client fetches direct


def _rewrite_manifest(
    text: str, manifest_url: str, base: str, *, secure: bool = False, relay_segments: bool = True,
) -> str:
    """Rewrite every URI in an HLS manifest, resolved (relative or absolute) against
    the manifest's FINAL post-redirect URL (RFC 8216).

    ``relay_segments=True`` (default, the browser/CORS path) → EVERY child URI flows
    back through the proxy: full byte relay, CORS-clean, password never leaks.

    ``relay_segments=False`` (MANIFEST-ONLY, native-client path) → only the things
    that still need normalizing go through the proxy: VARIANT/MEDIA SUB-PLAYLISTS
    (so their own redirect + segments get handled, manifest-only propagated). Media
    SEGMENTS and KEY/MAP init become ABSOLUTE CDN URLs the client fetches DIRECT —
    so the heavy bytes never transit the Lambda — except any credential-bearing URL,
    which is always relayed (see _child_uri)."""
    out: list[str] = []
    prev_stream_inf = False  # the URI line after #EXT-X-STREAM-INF is ALWAYS a variant playlist
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            out.append(line)
            continue
        if stripped.startswith("#"):
            if 'URI="' in line:
                # EXT-X-MEDIA → a sub-PLAYLIST (alt audio/subs) → treat as a playlist
                # (always proxy + normalize). KEY/MAP → segment-class (direct unless creds).
                is_media = stripped.startswith("#EXT-X-MEDIA")
                line = _URI_ATTR_RE.sub(
                    lambda m: f'URI="{_child_uri(urljoin(manifest_url, m.group(1)), base=base, secure=secure, relay_segments=relay_segments, is_playlist=is_media)}"',
                    line,
                )
            out.append(line)
            prev_stream_inf = stripped.startswith(("#EXT-X-STREAM-INF", "#EXT-X-I-FRAME-STREAM-INF"))
            continue
        absu = urljoin(manifest_url, stripped)
        # A URI line is a variant playlist if it follows #EXT-X-STREAM-INF (structural,
        # catches extension-less variants) OR ends in .m3u8/.m3u; else it's a media segment.
        is_playlist = prev_stream_inf or _is_playlist_uri(absu)
        out.append(_child_uri(absu, base=base, secure=secure, relay_segments=relay_segments, is_playlist=is_playlist))
        prev_stream_inf = False
    return "\n".join(out) + "\n"


@router.options("/stream")
async def stream_proxy_preflight() -> Response:
    return Response(status_code=204, headers=_CORS)


@router.get("/stream")
async def stream_proxy(request: Request) -> Response:
    settings = get_settings()
    if not settings.stream_proxy_enabled:
        raise HTTPException(status_code=404, detail="stream proxy disabled")

    u = request.query_params.get("u", "")
    encrypted = request.query_params.get("e") == "1"
    manifest_only = request.query_params.get("m") == "1"
    sig = request.query_params.get("s", "")
    if not u:
        raise HTTPException(status_code=400, detail="missing params")
    if encrypted:
        # Encrypted-target mode (credentialed sources): AES-GCM is authenticated,
        # so a successful decrypt IS the integrity proof — a forged/tampered
        # token fails the tag check and raises.
        try:
            target = _decrypt_target(u)
        except Exception as exc:
            raise HTTPException(status_code=403, detail="bad token") from exc
    else:
        if not sig:
            raise HTTPException(status_code=400, detail="missing params")
        try:
            target = _unb64(u)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="bad url") from exc
        # Constant-time signature check — only backend-signed targets are relayed.
        if not hmac.compare_digest(sig, _sign(target)):
            raise HTTPException(status_code=403, detail="bad signature")

    parts = urlsplit(target)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HTTPException(status_code=400, detail="unsupported target")
    if not _is_public_host(parts.hostname):
        log.warning("stream_proxy_blocked_host", host=parts.hostname)
        raise HTTPException(status_code=400, detail="blocked target host")

    fwd: dict[str, str] = {
        "User-Agent": _UA,
        "Referer": f"{parts.scheme}://{parts.hostname}/",
        "Accept": "*/*",
    }
    rng = request.headers.get("range")
    if rng:
        fwd["Range"] = rng

    # Stream the upstream rather than buffering it: a manifest is small (we read
    # it fully to rewrite), but a VOD movie can be multiple GB — buffering that
    # into `upstream.content` would OOM the Lambda. So open a streaming response,
    # sniff the first chunk to decide manifest-vs-bytes, then either rewrite
    # (manifest, fully read) or relay the body as a StreamingResponse.
    # Connect budget stays tight (7s, below hls.js's manifest timeout); the read
    # budget is longer so a large segment/file has time to flow.
    # Direct-first, with a residential-egress retry only if the panel ORIGIN
    # edge-blocks our datacenter IP (Cloudflare-shielded panels reject the
    # /live/ redirect hop). The redirect lands on an open CDN, so the heavy
    # segment bytes that follow are fetched DIRECT (a CDN never trips the block),
    # keeping residential bandwidth to the tiny redirect/manifest hop only.
    try:
        upstream, client = await egress.open_stream(
            target, headers=fwd, follow_redirects=True,
            # read = time-between-bytes, so a HEALTHY stream (bytes flowing) never trips it;
            # it only fires on a STALL. 18s (was 30) frees a stalled upstream — and thus the
            # provider's connection SLOT — sooner, so a stalled relay doesn't linger and cause
            # a false "max connections reached" on the user's next tune on a 1-connection line.
            timeout=httpx.Timeout(7.0, read=18.0),
            country=(settings.iptv_egress_default_cc or None),
        )
    except Exception as exc:
        log.warning("stream_proxy_upstream_failed", host=parts.hostname, exc_info=True)
        raise HTTPException(status_code=502, detail=f"upstream {type(exc).__name__}") from exc

    ct = upstream.headers.get("content-type", "").lower()
    path_lower = target.split("?", 1)[0].lower()
    aiter = upstream.aiter_bytes()
    try:
        first_chunk = b""
        async for first_chunk in aiter:
            break
    except Exception as exc:
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"upstream {type(exc).__name__}") from exc

    sniff = first_chunk[:7].lstrip()
    is_manifest = (
        "mpegurl" in ct
        or path_lower.endswith((".m3u8", ".m3u"))
        or sniff.startswith(b"#EXTM3U")
    )

    base = _stream_base()
    if is_manifest:
        # Manifests are small — read fully (first chunk + the rest), rewrite, done.
        upstream_status = upstream.status_code
        try:
            rest = [first_chunk]
            async for c in aiter:
                rest.append(c)
            body = b"".join(rest)
            final_url = str(upstream.url)
        finally:
            await upstream.aclose()
            await client.aclose()
        if upstream_status >= 400:
            # A ".m3u8"/".m3u" URL suffix or an mpegurl content-type is what got us
            # into this branch — but a dead/blocked channel origin often answers with
            # an HTML error page (e.g. Cloudflare 503) on that exact same URL shape.
            # Without this check we'd previously fall through to _rewrite_manifest()
            # on that HTML, which finds no #EXT lines and silently returns an
            # effectively-empty playlist wrapped in a 200 OK — hls.js then sees
            # "success, zero segments" forever, never firing an error/heal cycle, and
            # the player hangs on an infinite silent stall. Propagate the real
            # upstream failure instead so the player's error/heal path actually runs.
            log.warning(
                "stream_proxy_manifest_upstream_error",
                host=parts.hostname, upstream_status=upstream_status,
            )
            raise HTTPException(
                status_code=502, detail=f"upstream manifest status {upstream_status}"
            )
        try:
            rewritten = _rewrite_manifest(
                body.decode("utf-8", errors="replace"), final_url, base,
                secure=encrypted, relay_segments=not manifest_only,
            )
        except Exception:
            log.warning("stream_proxy_manifest_rewrite_failed", exc_info=True)
            raise HTTPException(status_code=502, detail="manifest parse failed")
        return Response(content=rewritten, media_type=_MANIFEST_CT, headers=_CORS)

    # Segment / key / init / VOD file — relay bytes WITHOUT buffering the whole
    # body (a movie can be GBs). Stream the first sniffed chunk, then the rest,
    # closing the upstream + client when the client disconnects or the body ends.
    # Range passthrough keeps seeking + byte-range requests working.
    status_code = upstream.status_code
    headers = dict(_CORS)
    headers["Accept-Ranges"] = "bytes"
    for h in ("content-range", "content-length"):
        v = upstream.headers.get(h)
        if v:
            headers[h.title()] = v

    async def _body_gen():
        try:
            yield first_chunk
            async for c in aiter:
                yield c
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        _body_gen(),
        status_code=status_code,
        media_type=ct or "application/octet-stream",
        headers=headers,
    )


__all__ = ["proxied_channel_url", "proxy_path", "router"]
