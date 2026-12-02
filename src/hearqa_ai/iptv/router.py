"""FastAPI router for `/v1/iptv/*` — server-side IPTV cache."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.config import get_settings
from hearqa_ai.enrichment import catalog_service, catalog_store, store
from hearqa_ai.home.stream_proxy import proxied_channel_url
from hearqa_ai.iptv import quality_store, watch_store
from hearqa_ai.iptv.cache import (
    add_favorite,
    add_reminder,
    delete_user_source,
    get_source_meta,
    get_user_source_link,
    list_favorites,
    list_reminders,
    list_user_sources,
    load_channels,
    load_epg_window,
    mark_source_importing,
    register_user_source,
    remove_favorite,
    remove_reminder,
    scan_due_sources,
    scan_enrich_due_sources,
    search_epg_titles,
    set_import_progress,
    set_source_country,
    set_source_health,
    set_source_max_connections,
    set_source_playback_profile,
    set_source_subscription,
    touch_source_seen,
    update_source_status,
)
from hearqa_ai.iptv.catalog_index import index_catalog_safe
from hearqa_ai.iptv.chan_desc import describe_channels
from hearqa_ai.iptv.charset import fold_text
from hearqa_ai.iptv.creds_store import (
    delete_creds,
    delete_stalker_creds,
    get_creds,
    get_stalker_creds,
    put_creds,
    put_stalker_creds,
)
from hearqa_ai.iptv.genre import classify_groups
from hearqa_ai.iptv.health import probe_channel_urls
from hearqa_ai.iptv.hevc_dedupe import fold_hevc_duplicates
from hearqa_ai.iptv.m3u_parser import infer_stream_format
from hearqa_ai.iptv.program_enrich import enrich_program_title, region_for
from hearqa_ai.iptv.recommend import build_recommendations
from hearqa_ai.iptv.refresher import (
    ingest_catalog,
    refresh_source,
    refresh_stalker,
    refresh_xtream_live,
)
from hearqa_ai.iptv.source_probe import PROBE_SCHEMA_VERSION, probe_source
from hearqa_ai.iptv.stalker import (
    StalkerCreds,
    StalkerError,
    normalize_portal,
    open_session,
    stalker_source_id,
    validate_mac,
)
from hearqa_ai.iptv.vod_dedupe import dedupe_vod_items
from hearqa_ai.iptv.xtream import (
    XtreamCreds,
    XtreamError,
    build_series_play_url,
    build_vod_play_url,
    derive_m3u_url,
    derive_xmltv_url,
    detect_capabilities,
    fetch_series,
    fetch_series_categories,
    fetch_series_info,
    fetch_vod_categories,
    fetch_vod_info,
    fetch_vod_streams,
    parse_host_port_scheme,
    parse_series_detail,
    parse_vod_categories,
    parse_vod_info,
    parse_vod_items,
    unmask_password,
    validate_login,
    xtream_source_id,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.auth import Permission, require_permission
from hearqa_ai.shared.dynamodb import get_items
from hearqa_ai.shared.service_auth import require_service_token

router = APIRouter(prefix="/v1/iptv", tags=["iptv"])
log = get_logger(__name__)

# Gates every user-facing endpoint below (registered per-route via
# `dependencies=[Depends(require_iptv_permission)]`) on the "iptv" resource
# permission (User.Permissions in DynamoDB — see shared/auth.py). The two
# `/internal/*` cron endpoints and `/admin/source-quality` are deliberately
# excluded — they authenticate via X-Internal-Token / the admin group, not a
# per-user JWT, so a per-user permission check doesn't apply to them.
require_iptv_permission = require_permission(Permission.IPTV)


def require_admin(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> str:
    """Gate operator-only endpoints: a valid Cognito JWT carrying the `hearqa-admins`
    group. Returns the admin sub. 401 if the token is bad, 403 if not an admin."""
    from hearqa_ai.config import get_settings
    from hearqa_ai.shared.auth import AuthError, validate_jwt
    admin_aud = get_settings().cognito_admin_client_id
    try:
        claims = validate_jwt(authorization, extra_audiences=(admin_aud,) if admin_aud else ())
    except AuthError as exc:
        raise HTTPException(status_code=401, detail="Not authorized.") from exc
    if "hearqa-admins" not in (claims.groups or ()):
        raise HTTPException(status_code=403, detail="Admins only.")
    return claims.sub


class RegisterSourceRequest(BaseModel):
    m3u_url: str = Field(..., min_length=8, max_length=2048)
    xmltv_url: str | None = Field(default=None, max_length=2048)
    label: str | None = Field(default=None, max_length=80)


class ConnectXtreamRequest(BaseModel):
    """Connect a provider by Xtream Codes login (the common reseller format).

    ``host`` accepts a bare hostname, ``host:port``, or a full ``http://host:port``
    URL — we untangle it. ``port``/``scheme`` override what's parsed from host."""
    host: str = Field(..., min_length=3, max_length=255)
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)
    port: int | None = Field(default=None, ge=1, le=65535)
    scheme: str | None = Field(default=None, pattern="^https?$")
    label: str | None = Field(default=None, max_length=80)
    # ISO-3166 alpha-2 of the user's Home country (from prefs). Picks the egress
    # geo-exit so a Cloudflare/geo-shielded panel validates + loads from a
    # residential IP in the right region. Optional — falls back to the server
    # default exit when absent.
    country: str | None = Field(default=None, max_length=8)


class ConnectStalkerRequest(BaseModel):
    """Connect a Stalker / Ministra (MAG) portal by its address + box MAC.

    ``portal_url`` accepts any portal-ish URL (``host:port``, ``…/c/``,
    ``…/portal.php``) — we reduce it to the origin and discover the API path
    ourselves. ``mac`` is the box identity the portal authorizes (the secret)."""
    portal_url: str = Field(..., min_length=4, max_length=255)
    mac: str = Field(..., min_length=12, max_length=23)
    label: str | None = Field(default=None, max_length=80)
    country: str | None = Field(default=None, max_length=8)


class RegisterSourceResponse(BaseModel):
    source_id: str
    channel_count: int
    programme_count: int
    epg_match_rate: float | None
    skipped: bool
    # Capability: "server" (plays on any device incl. the PWA), "client" (panel
    # blocks our datacenter → only the home-network TV/phone app can fetch+play),
    # "error". Drives the source badge + which client may ingest/play it.
    access: str | None = None


class UserSource(BaseModel):
    """One of a user's own (BYO) IPTV sources, with live health folded in."""
    source_id: str
    label: str
    kind: str = "m3u"  # "m3u" (BYO paste) | "xtream" (provider login)
    m3u_url: str | None = None
    xmltv_url: str | None = None
    added_at: int | None = None
    channel_count: int | None = None
    last_refresh_at: int | None = None
    # Content version of the channel list (the parsed-body hash). The TV caches
    # channels keyed by this and skips re-downloading when it's unchanged — the
    # big API-cost saver. Changes only when the channels actually change.
    body_hash: str | None = None
    epg_match_rate: float | None = None
    # "server" | "client" | "error" | None (not yet probed). See RegisterSourceResponse.
    access: str | None = None
    # Content capabilities — does this provider carry Movies / Series? Drives the
    # TV's capability-aware nav. None = unknown (M3U, or probe not yet run).
    has_vod: bool | None = None
    has_series: bool | None = None
    # Import lifecycle: "importing" (catalog still loading) | "ready" | "error".
    # Lets the client poll to "ready" instead of showing a scary timeout when a
    # big provider takes a while. None = legacy row (treat as ready).
    status: str | None = None
    # Provider's concurrent-stream cap (Xtream only). Lets the player turn a
    # connection-limit failure into an honest "streaming on another device?" hint.
    # None = unknown (M3U, legacy row, or provider didn't report it).
    max_connections: int | None = None
    # Granular import phase (connecting | loading | matching | ready | error) — drives
    # the registration UI's live progress panel while a (possibly slow) import runs.
    # None = legacy row (treat by `status`).
    import_phase: str | None = None
    # --- Source-Health fields (all already computed; previously dropped) ---------
    # Source country (ISO-2) — origin label.
    country: str | None = None
    # Provider/panel host = the reseller key (free from the URL).
    provider_host: str | None = None
    # Catch-up / replay capability across the source (any channel keeps an archive)
    # + the max days back. None/0 = no catch-up (plain M3U).
    has_catchup: bool | None = None
    catchup_days: int | None = None
    # Xtream subscription standing captured at connect: "active"|"trial"|"expired"|…
    sub_status: str | None = None
    sub_expires_at: int | None = None  # epoch seconds; None = provider reported none
    # Persisted "last health check" snapshot — folded from META + real-playback
    # telemetry; the Source-Health card reads this instead of recomputing.
    health: dict[str, Any] | None = None


class UserSourcesResponse(BaseModel):
    sources: list[UserSource]


class ChannelRow(BaseModel):
    tvg_id: str
    name: str
    logo: str | None
    group: str
    country: str | None
    language: str | None
    url: str
    # Absolute https proxy URL for an http/CORS-broken channel so it plays in
    # the secure PWA; None when the channel is already https or the proxy is
    # disabled (player then uses `url` directly).
    proxied_url: str | None = None
    # Container/protocol hint ("hls" | "ts" | "dash" | "unknown") so the TV's
    # AVPlay is told the streaming type instead of guessing.
    stream_format: str = "unknown"
    # Fallback stream URLs (same channel, other qualities/servers) — the player
    # fails over to these when the primary feed dies. Already proxied/credentialed
    # like the primary. Empty when the channel has no alternates.
    alt_urls: list[str] = Field(default_factory=list)
    # Catch-up / replay (Xtream): the channel keeps an archive of past programmes
    # the client can play via /play-timeshift, and how many days back. False/0 for
    # plain M3U (no catch-up). stream_id is the raw Xtream channel id needed to
    # build a timeshift URL (not secret — the password stays masked/proxied).
    tv_archive: bool = False
    tv_archive_days: int = 0
    stream_id: str | None = None
    # Canonical genre (one of iptv/genre.GENRE_VOCAB) for category-first navigation
    # that's consistent across any source/language; "other" until classified.
    genre: str = "other"
    # SafeSearch: the channel's group is adult (LLM + keyword). Drives blur/exclude.
    is_adult: bool = False
    # Playability FACT (device-neutral, never a verdict): the channel's video
    # orientation when the probe could tell — "portrait" = a vertical/phone stream
    # whose frame height exceeds a 1080p TV decoder's ceiling (plays on a phone or a
    # 4K TV, not on an FHD panel). The CLIENT turns this into a per-device verdict +
    # "best on your phone" handoff; the server never emits a "phoneOnly" boolean, so
    # the same row stays directly playable on a capable device. None = unknown.
    orientation: str | None = None


class ChannelsResponse(BaseModel):
    source_id: str
    channels: list[ChannelRow]
    last_refresh_at: int | None
    epg_match_rate: float | None


class HealthRequest(BaseModel):
    # The raw channel URLs to probe (the grid sends the http/proxied set).
    urls: list[str] = Field(default_factory=list, max_length=200)


class HealthResponse(BaseModel):
    # url -> "alive" | "dead" | "unknown"
    results: dict[str, str]


class ProgrammeRow(BaseModel):
    channel_id: str
    start_epoch: int
    stop_epoch: int
    title: str
    description: str | None
    category: str | None


class EpgResponse(BaseModel):
    source_id: str
    programmes: list[ProgrammeRow]


def _source_id_from_url(url: str) -> str:
    """Deterministic source id from the M3U URL. Sharing a URL across
    users uses the same cache row — exactly what we want for the
    multi-user benefit."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


# A MAC address (Stalker/Ministra identity), e.g. 00:1A:79:AA:BB:CC.
_MAC_RE = re.compile(r"\b(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b")
# Hallmarks of a Stalker / Ministra (MAC) portal URL — a fundamentally different
# protocol (portal handshake + per-MAC token + ephemeral per-play create_link),
# NOT an M3U playlist. Pasting one into the playlist box would otherwise fail
# with a confusing "couldn't load the channel list" — detect it and explain.
_STALKER_HINTS = ("stalker_portal", "/server/load.php", "portal.php", "type=stb")


def _looks_like_stalker_portal(url: str) -> bool:
    low = url.lower()
    # A MAC address anywhere is the unambiguous tell.
    if _MAC_RE.search(url):
        return True
    # Specific Stalker/Ministra endpoint markers.
    if any(h in low for h in _STALKER_HINTS):
        return True
    # The classic bare portal root (http://host/c/ or http://host/c) — only when
    # it's the path tail, so a legitimate playlist path containing "/c/" mid-URL
    # isn't misflagged.
    path = low.split("?", 1)[0].rstrip("/")
    return path.endswith("/c")


@router.post("/sources", response_model=RegisterSourceResponse, dependencies=[Depends(require_iptv_permission)])
async def register_source(
    req: RegisterSourceRequest,
    user_sub: str = Depends(get_user_sub),
) -> RegisterSourceResponse:
    """Register a source for the calling user and refresh it. Idempotent
    — re-posting the same M3U URL re-uses the existing cache row."""
    # Front-door clarity: a Stalker/MAC portal isn't an M3U playlist (different
    # protocol entirely). Recognize it up front and tell the user what to do,
    # instead of a baffling parse failure.
    if _looks_like_stalker_portal(req.m3u_url):
        raise HTTPException(
            status_code=422,
            detail=(
                "That looks like a MAC / portal login, which isn't supported yet. "
                "Ask your provider for an Xtream login (server address + username + "
                "password) or a direct M3U playlist link — either works here."
            ),
        )
    source_id = _source_id_from_url(req.m3u_url)
    label = (req.label or req.m3u_url.rsplit("/", 1)[-1])[:80] or "playlist"

    existing = await get_source_meta(source_id)
    previous_hash = existing.get("bodyHash") if existing else None
    # The body-hash skip is keyed on the M3U only. If the user changed (or added)
    # the TV-guide URL for the same playlist, force a re-parse so the guide
    # actually re-matches — otherwise the new EPG silently no-ops.
    existing_xmltv = (str(existing.get("xmltvUrl")) if existing and existing.get("xmltvUrl") else None)
    if (req.xmltv_url or None) != existing_xmltv:
        previous_hash = None

    # Mark importing + link the source IMMEDIATELY, so it appears in the user's
    # list and the UI polls to "ready" rather than blocking on a slow playlist.
    await mark_source_importing(source_id, user_id=user_sub, m3u_url=req.m3u_url, xmltv_url=req.xmltv_url, kind="m3u")
    await register_user_source(
        user_sub, source_id, label=label, m3u_url=req.m3u_url, xmltv_url=req.xmltv_url
    )
    await set_import_progress(source_id, "connecting")
    try:
        result = await refresh_source(
            source_id,
            user_id=user_sub,
            m3u_url=req.m3u_url,
            xmltv_url=req.xmltv_url,
            previous_hash=previous_hash,
        )
    except (httpx.HTTPError, ValueError) as exc:
        # A dead / wrong / oversized playlist URL must surface as a clean,
        # plain-English error (the "pick a pack" + bring-your-own-URL flows
        # both land here), NOT a 500 INT_001. The frontend shows this message
        # and re-offers the pack picker.
        log.warning("iptv_register_fetch_failed", source_id=source_id, m3u_url=req.m3u_url, error=str(exc))
        await update_source_status(source_id, "error")
        await set_import_progress(source_id, "error")
        raise HTTPException(
            status_code=422,
            detail="We couldn't load that channel list — the link may be wrong, moved, or offline. Try another pack.",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.error("iptv_register_unexpected", source_id=source_id, exc_info=True)
        await update_source_status(source_id, "error")
        await set_import_progress(source_id, "error")
        raise HTTPException(
            status_code=503,
            detail="We couldn't set up that source right now. Please try again in a moment.",
        ) from exc

    # Guarantee 'ready' even on the hash-match skip path (refresh returns without
    # re-writing META, which would otherwise leave status stuck at 'importing').
    if result.skipped:
        await update_source_status(source_id, "ready")

    return RegisterSourceResponse(
        source_id=source_id,
        channel_count=result.channel_count,
        programme_count=result.programme_count,
        epg_match_rate=result.epg_match_rate,
        skipped=result.skipped,
        access=result.access,
    )


@router.post("/xtream", response_model=RegisterSourceResponse, dependencies=[Depends(require_iptv_permission)])
async def connect_xtream(
    req: ConnectXtreamRequest,
    user_sub: str = Depends(get_user_sub),
) -> RegisterSourceResponse:
    """Connect a provider via Xtream Codes login.

    Validates the login against the panel, stores the password KMS-encrypted,
    derives the M3U + XMLTV URLs, and runs the existing refresh pipeline. Because
    both URLs come from the same provider the EPG ids match on the exact branch
    (~100% guide coverage). The password is masked out of everything persisted at
    rest and never returned to the browser."""
    country = (req.country or "").strip().lower() or None
    source_id = ""
    marked = False
    try:
        host, port, scheme = parse_host_port_scheme(req.host, req.port, req.scheme)
        creds = XtreamCreds(
            host=host, port=port, username=req.username,
            password=req.password, scheme=scheme,
        )
        user_info, _access = await validate_login(creds, country=country)
        source_id = xtream_source_id(host, port, req.username)
        # Store creds (KMS) BEFORE refresh so a refresh failure still leaves a
        # connectable source the user can retry.
        await put_creds(user_sub, source_id, creds)
        m3u_url = derive_m3u_url(creds)
        xmltv_url = derive_xmltv_url(creds)
        label = (req.label or host)[:80]
        masked_m3u = m3u_url.replace(req.password, "__HQPW__")
        masked_xmltv = xmltv_url.replace(req.password, "__HQPW__")
        # Mark the source 'importing' + link it to the user IMMEDIATELY — it shows
        # up in their list right away and the UI polls to 'ready' instead of a
        # scary timeout if the catalog takes a while.
        await mark_source_importing(source_id, user_id=user_sub, m3u_url=masked_m3u, xmltv_url=masked_xmltv, kind="xtream", country=country)
        marked = True
        await register_user_source(user_sub, source_id, label=label, m3u_url=masked_m3u, xmltv_url=masked_xmltv, kind="xtream")
        await set_import_progress(source_id, "connecting")
        # Probe Movies/Series availability so the TV's capability-aware nav shows
        # only the On-Demand sections this provider actually carries. Best-effort.
        has_vod, has_series = await detect_capabilities(creds, country=country)
        # Live channels via the structured player_api (fast, clean, live-only) —
        # not the giant get.php m3u. Sets status='ready' on the META when done.
        result = await refresh_xtream_live(
            source_id,
            user_id=user_sub,
            creds=creds,
            m3u_url=m3u_url,
            xmltv_url=xmltv_url,
            scrub_secret=req.password,
            country=country,
            has_vod=has_vod,
            has_series=has_series,
        )
        # Persist the provider's concurrent-stream cap (from the login's user_info)
        # so the player can explain a connection-limit failure honestly instead of
        # "channel dead". Best-effort; absent/zero means "unknown / unlimited".
        max_conn = (user_info or {}).get("max_connections")
        if max_conn not in (None, "", 0, "0"):
            try:
                await set_source_max_connections(source_id, int(max_conn))
            except (ValueError, TypeError):
                pass
        # Persist subscription standing (status + expiry) from the SAME user_info we
        # already fetched (no new call) → the Source-Health card shows "Active ·
        # expires in N days" honestly. Best-effort.
        _sub_status = (user_info or {}).get("status")
        _exp_raw = (user_info or {}).get("exp_date")
        _exp_epoch: int | None = None
        if _exp_raw not in (None, "", "null", "0", 0):
            try:
                _exp_epoch = int(_exp_raw)
            except (ValueError, TypeError):
                _exp_epoch = None
        if _sub_status or _exp_epoch is not None:
            try:
                await set_source_subscription(
                    source_id,
                    status=str(_sub_status) if _sub_status else None,
                    expires_at=_exp_epoch,
                )
            except Exception:
                pass
        # Kick the owned-catalog indexer (bounded, so connect stays snappy). The
        # cron refresh drains the rest of the cursor over subsequent runs.
        if has_vod or has_series:
            await index_catalog_safe(
                user_sub, source_id, creds, budget=100, deadline_seconds=6.0, region=country,
            )
        # Aprender COMO os streams desta fonte são entregues (container, codec
        # real, redirect, necessidade de relay) para o serializer acertar já na
        # PRIMEIRA sintonia de cada canal.
        #
        # ⚠️ AGUARDADO, NÃO `create_task` — E ISTO NUNCA RODOU. Era uma tarefa
        # solta depois do último `await` do handler, e o Lambda CONGELA o
        # ambiente assim que a resposta é liberada.
        # `tests/shared/test_deferred_work.py` documenta cinco casos idênticos, e
        # a prova aqui está em produção: o `probedAt` da única fonte perfilada
        # está 3 MINUTOS depois do `lastRefreshAt` — foi o cron, não o cadastro.
        # O comentário anterior já admitia ("may not finish if the Lambda
        # freezes") e mesmo assim contava com isso.
        #
        # ⚠️ LIMITADO EM 8 s, e o prazo é seguro porque NÃO descarta o trabalho
        # que cronometra: `_derive_profile` roda fora do `wait_for`, sobre as
        # amostras concluídas (ver `source_probe`). Medido contra um provedor
        # real: ~1,6 s por amostra com concorrência 3, então as 5 amostras que
        # dão `confidence: high` levam ~3,4 s. O que não couber vira uma sonda
        # completa de 45 s no cron, que agora alcança a fonte (ver `refresh_due`).
        #
        # Best-effort duplo: `probe_and_store_profile` já engole tudo, e o `try`
        # aqui garante que um perfil ausente jamais derrube um cadastro que deu
        # certo — o import é o produto; o perfil é o bônus.
        try:
            await probe_and_store_profile(
                source_id, password=req.password, country=country, probe_timeout=8.0,
            )
        except Exception:
            log.warning("iptv_register_probe_failed", source_id=source_id, exc_info=True)
    except XtreamError as exc:
        # Plain-English provider error (wrong password / unreachable / expired /
        # encryption-not-configured). Never logs the password.
        log.warning("iptv_xtream_connect_failed", host=req.host[:60], error=exc.message)
        raise HTTPException(status_code=422, detail=exc.message) from exc
    except (httpx.HTTPError, ValueError) as exc:
        # Login validated but the catalog fetch failed (timeout / oversized /
        # transient). Surface a clean, retryable message instead of a 500 — the
        # creds are already stored, so a retry can succeed.
        log.warning("iptv_xtream_refresh_failed", host=req.host[:60], error=str(exc))
        if marked:
            # ⚠️ OS DOIS CAMPOS, sempre. `status` e `importPhase` são lidos por
            # consumidores diferentes, e atualizar só um deixa a linha mentindo:
            # em produção há 3 fontes com `status=error` e `importPhase=connecting`
            # desde julho, congeladas para sempre. Paridade entre os ramos do
            # mesmo endpoint, não feature.
            await update_source_status(source_id, "error")
            await set_import_progress(source_id, "error")
        raise HTTPException(
            status_code=422,
            detail="Connected, but we couldn't load this provider's channel list just now. Please try again.",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.error("iptv_xtream_connect_unexpected", host=req.host[:60], exc_info=True)
        if marked:
            await update_source_status(source_id, "error")
            await set_import_progress(source_id, "error")
        raise HTTPException(
            status_code=503,
            detail="We couldn't set up this provider right now. Please try again in a moment.",
        ) from exc
    return RegisterSourceResponse(
        source_id=source_id,
        channel_count=result.channel_count,
        programme_count=result.programme_count,
        epg_match_rate=result.epg_match_rate,
        skipped=result.skipped,
        access=result.access,
    )


@router.post("/stalker", response_model=RegisterSourceResponse, dependencies=[Depends(require_iptv_permission)])
async def connect_stalker(
    req: ConnectStalkerRequest,
    user_sub: str = Depends(get_user_sub),
) -> RegisterSourceResponse:
    """Connect a Stalker / Ministra (MAG) portal by address + MAC. Validates the
    portal (handshake + endpoint discovery), stores the MAC KMS-encrypted, and runs
    the refresh pipeline. Channels store the portal's raw per-channel ``cmd``; the
    real, short-lived stream URL is resolved at PLAY time (POST .../resolve-live) —
    the portal's ephemeral-link model. The MAC is masked from everything persisted
    and never returned to the browser. Mirrors connect_xtream."""
    country = (req.country or "").strip().lower() or None
    source_id = ""
    marked = False
    try:
        portal = normalize_portal(req.portal_url)
        mac = validate_mac(req.mac)
        creds = StalkerCreds(portal_url=portal, mac=mac)
        # Validate by opening a session (handshake) BEFORE we persist anything.
        await open_session(creds, country=country)
        source_id = stalker_source_id(portal, mac)
        await put_stalker_creds(user_sub, source_id, creds)
        label = (req.label or normalize_portal(req.portal_url).split("://", 1)[-1])[:80]
        # The portal_url is not secret (the MAC is); store it as the m3uUrl handle so
        # the source list + re-derivation work the same as M3U/Xtream.
        await mark_source_importing(
            source_id, user_id=user_sub, m3u_url=portal, xmltv_url=None,
            kind="stalker", country=country,
        )
        marked = True
        await register_user_source(user_sub, source_id, label=label, m3u_url=portal, kind="stalker")
        await set_import_progress(source_id, "connecting")
        result = await refresh_stalker(source_id, user_id=user_sub, creds=creds, country=country)
    except StalkerError as exc:
        log.warning("iptv_stalker_connect_failed", portal=req.portal_url[:60], error=exc.message)
        raise HTTPException(status_code=422, detail=exc.message) from exc
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("iptv_stalker_refresh_failed", portal=req.portal_url[:60], error=str(exc))
        if marked:
            await update_source_status(source_id, "error")
            await set_import_progress(source_id, "error")
        raise HTTPException(
            status_code=422,
            detail="Connected to the portal, but we couldn't load its channel list just now. Please try again.",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.error("iptv_stalker_connect_unexpected", portal=req.portal_url[:60], exc_info=True)
        if marked:
            await update_source_status(source_id, "error")
            await set_import_progress(source_id, "error")
        raise HTTPException(
            status_code=503,
            detail="We couldn't set up this portal right now. Please try again in a moment.",
        ) from exc
    return RegisterSourceResponse(
        source_id=source_id,
        channel_count=result.channel_count,
        programme_count=result.programme_count,
        epg_match_rate=result.epg_match_rate,
        skipped=result.skipped,
        access=result.access,
    )


@router.get("/sources", response_model=UserSourcesResponse, dependencies=[Depends(require_iptv_permission)])
async def list_sources(user_sub: str = Depends(get_user_sub)) -> UserSourcesResponse:
    """The calling user's own (BYO) sources, newest first, with per-source
    health (channel count / last refresh / EPG match) folded in from META.
    This is the per-account source list that lets a user's sources follow
    them across devices."""
    links = await list_user_sources(user_sub)
    metas = await asyncio.gather(
        *[get_source_meta(str(link.get("sourceId") or "")) for link in links],
        return_exceptions=True,
    )
    sources: list[UserSource] = []
    for link, meta in zip(links, metas):
        m = meta if isinstance(meta, dict) else None
        sources.append(
            UserSource(
                source_id=str(link.get("sourceId") or ""),
                label=str(link.get("label") or "playlist"),
                kind=str(link.get("kind") or (m.get("kind") if m else None) or "m3u"),
                m3u_url=str(link.get("m3uUrl")) if link.get("m3uUrl") else (str(m.get("m3uUrl")) if m and m.get("m3uUrl") else None),
                xmltv_url=str(link.get("xmltvUrl")) if link.get("xmltvUrl") else (str(m.get("xmltvUrl")) if m and m.get("xmltvUrl") else None),
                added_at=int(link.get("addedAt") or 0) or None,
                channel_count=int(m.get("channelCount") or 0) if m and m.get("channelCount") is not None else None,
                last_refresh_at=int(m.get("lastRefreshAt") or 0) or None if m else None,
                # The client caches the SERIALIZED channel list keyed by this stamp. The
                # serializer's output depends on the playbackProfile (which can change a
                # source's feed serving WITHOUT changing its channel CONTENT), so fold the
                # profile version into the stamp → a re-probe busts the client cache and it
                # re-fetches the new serving. We DON'T touch the real bodyHash (the refresher
                # uses it for content-change detection); this composite is client-cache only.
                body_hash=_stamp_with_profile(m),
                epg_match_rate=_as_float(m.get("epgMatchRate")) if m else None,
                access=(str(m.get("access")) if m and m.get("access") else None),
                has_vod=(bool(m.get("hasVod")) if m and m.get("hasVod") is not None else None),
                has_series=(bool(m.get("hasSeries")) if m and m.get("hasSeries") is not None else None),
                status=(str(m.get("status")) if m and m.get("status") else None),
                max_connections=(int(m.get("maxConnections")) if m and m.get("maxConnections") is not None else None),
                import_phase=(str(m.get("importPhase")) if m and m.get("importPhase") else None),
                country=(str(m.get("country")) if m and m.get("country") else None),
                provider_host=(str(m.get("providerHost")) if m and m.get("providerHost") else None),
                has_catchup=(bool(m.get("hasCatchup")) if m and m.get("hasCatchup") is not None else None),
                catchup_days=(int(m.get("catchupDays")) if m and m.get("catchupDays") is not None else None),
                sub_status=(str(m.get("subStatus")) if m and m.get("subStatus") else None),
                sub_expires_at=(int(m.get("subExpiresAt")) if m and m.get("subExpiresAt") is not None else None),
                health=(_jsonable(m.get("health")) if m and isinstance(m.get("health"), dict) else None),
            )
        )
    sources.sort(key=lambda s: s.added_at or 0, reverse=True)
    return UserSourcesResponse(sources=sources)


# --- Source Health: real-playback quality telemetry + persisted snapshot ------
# Quality is HARVESTED from the player (it already decodes + measures res/codec/
# stalls) — no server-side probing. The client posts a tiny verdict per play; the
# health snapshot folds those + the already-stored META into a small, persisted
# "last health check" the card reads without recomputing.

HEALTH_TTL_SECONDS = 6 * 60 * 60  # serve the persisted snapshot for 6h before refold


class QualityVerdict(BaseModel):
    channel_key: str = Field(..., max_length=256)
    played: bool = True
    resolution_h: int | None = Field(default=None, ge=0, le=8192)
    video_codec: str | None = Field(default=None, max_length=40)
    audio_codec: str | None = Field(default=None, max_length=40)
    bitrate_kbps: int | None = Field(default=None, ge=0, le=500_000)
    stalled: bool = False
    used_proxy: bool | None = None
    used_hevc_failover: bool | None = None
    error_class: str | None = Field(default=None, max_length=40)
    # Tempo até o primeiro quadro. O motor já media e o número morria no
    # aparelho — e numa TV Samsung de VAREJO (`secure_protocol:enabled`) isso o
    # torna inobservável: shell, dlog e inspector remoto são todos bloqueados
    # pelo firmware, então esta rota é o único canal de observação que resta.
    # Nulo quando não houve primeiro quadro (falha) ou o motor não mede.
    # Teto de 10 min: acima disso é relógio errado, não uma sintonia lenta.
    ttff_ms: int | None = Field(default=None, ge=0, le=600_000)
    # QUANTOS PALPITES ATÉ ACERTAR. 0 = o primeiro candidato da cadeia tocou;
    # 1+ = cada um custou um timeout inteiro antes (até 15 s no Tizen —
    # probe 2 s + prepare 13 s —, até 20 s no Android). `used_proxy` sozinho não
    # distingue "acertou de primeira" de "errou uma vez", porque o proxy é
    # sempre o ÚLTIMO candidato: `false` só diz "não chegou ao fim".
    # Teto de 15: uma cadeia real tem 3-6 feeds; acima disso é dado corrompido.
    feed_idx: int | None = Field(default=None, ge=0, le=15)


class SourceHealthResponse(BaseModel):
    health: dict[str, Any]


def _expiry_days(expires_at: Any) -> int | None:
    if expires_at is None:
        return None
    try:
        return max(0, round((int(expires_at) - int(time.time())) / 86400))
    except (TypeError, ValueError):
        return None


def _health_score(snap: dict[str, Any]) -> int:
    """A small 0–100 confidence from the cheap signals (no fake precision). Weighted:
    guide coverage, real-playback reliability, reachability, has-a-catalog."""
    parts: list[tuple[float, float]] = []  # (value 0-1, weight)
    if snap.get("epgPct") is not None:
        parts.append((min(1.0, snap["epgPct"] / 100), 0.30))
    q = snap.get("quality") or {}
    if q.get("reliabilityPct") is not None:
        parts.append((q["reliabilityPct"] / 100, 0.40))
    if snap.get("access"):
        parts.append((1.0 if snap.get("accessOk") else 0.4, 0.20))
    parts.append((1.0 if (snap.get("channels") or 0) > 0 else 0.0, 0.10))
    if not parts:
        return 0
    total_w = sum(w for _, w in parts)
    return round(100 * sum(v * w for v, w in parts) / total_w)


def _build_health_snapshot(
    meta: dict[str, Any] | None, quality: dict[str, Any], catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fold the already-stored META + the real-playback quality summary (+ the optional
    catalog-coverage block from `_catalog_coverage`) into a small snapshot. All-int/str/
    bool/dict (no float — DDB float trap) so it persists cleanly."""
    m = meta or {}
    epg = _as_float(m.get("epgMatchRate"))
    access = (str(m.get("access")) if m.get("access") else None)
    snap: dict[str, Any] = {
        "checkedAt": int(time.time()),
        "channels": int(m.get("channelCount") or 0),
        "epgPct": round(epg * 100) if epg is not None else None,
        "access": access,
        "accessOk": access == "server",
        "vod": (bool(m.get("hasVod")) if m.get("hasVod") is not None else None),
        "series": (bool(m.get("hasSeries")) if m.get("hasSeries") is not None else None),
        "catchupDays": int(m.get("catchupDays") or 0) or None,
        "maxConnections": (int(m.get("maxConnections")) if m.get("maxConnections") is not None else None),
        "subStatus": (str(m.get("subStatus")) if m.get("subStatus") else None),
        "expiryDays": _expiry_days(m.get("subExpiresAt")),
        "quality": (_jsonable(quality) if quality else None),
        # Catalog-coverage: how much of a VOD/series library we've recognized + made
        # recommendation-ready. Standalone signal — deliberately NOT folded into `score`
        # (that rates the PROVIDER; this rates OUR indexing progress). Null for M3U/no-VOD.
        "catalogTotal": (catalog or {}).get("catalogTotal"),
        "identifiedPct": (catalog or {}).get("identifiedPct"),
        "enrichedPct": (catalog or {}).get("enrichedPct"),
    }
    snap["score"] = _health_score(snap)
    return snap


async def _catalog_coverage(user_id: str, source_id: str, meta: dict[str, Any] | None) -> dict[str, Any] | None:
    """Catalog-coverage for the health card: what fraction of a VOD/series library we
    recognized (matched to a title) and made recommendation-ready (enriched). Only for
    sources with VOD/series; best-effort → None. Reads the per-user indexer status +
    owned map, and the AUTHORITATIVE enriched count from the global facet rows."""
    m = meta or {}
    if not (m.get("hasVod") or m.get("hasSeries")):
        return None
    try:
        status = await catalog_store.get_status(user_id, source_id) or {}
        owned = await catalog_store.get_owned_map(user_id)
    except Exception:
        return None
    total = int(status.get("total") or 0)
    matched = int(status.get("matchedRunning") or 0)
    owned_n = len(owned)
    if total <= 0 and owned_n == 0:
        return None  # indexer hasn't run yet — no honest number to show
    enriched = await store.count_enriched(list(owned)) if owned_n else 0
    return {
        "catalogTotal": total or owned_n or None,
        "identifiedPct": min(100, round(100 * matched / total)) if total else None,
        "enrichedPct": min(100, round(100 * enriched / owned_n)) if owned_n else None,
    }


@router.post("/sources/{source_id}/quality", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def report_quality(
    source_id: str,
    req: QualityVerdict,
    user_sub: str = Depends(get_user_sub),
) -> None:
    """Ingest ONE play's quality verdict (the player already measured it). Gated to
    sources the user actually has (so verdicts can't be poisoned). Best-effort,
    fire-and-forget from the client via the existing per-play throttle."""
    if not await get_user_source_link(user_sub, source_id):
        raise HTTPException(status_code=404, detail="Source not found.")
    await quality_store.record_verdict(source_id, req.model_dump())


@router.get("/sources/{source_id}/health", response_model=SourceHealthResponse, dependencies=[Depends(require_iptv_permission)])
async def source_health(
    source_id: str,
    refresh: bool = False,
    user_sub: str = Depends(get_user_sub),
) -> SourceHealthResponse:
    """The source's persisted health snapshot (the 'last health check'). Serves the
    stored snapshot for HEALTH_TTL_SECONDS, then re-folds META + telemetry once and
    re-stamps it — so opening the card is a cheap read, never a recompute per view."""
    if not await get_user_source_link(user_sub, source_id):
        raise HTTPException(status_code=404, detail="Source not found.")
    meta = await get_source_meta(source_id)
    stored = (meta or {}).get("health")
    stored = stored if isinstance(stored, dict) else None
    fresh = bool(stored) and (int(time.time()) - int(stored.get("checkedAt") or 0) < HEALTH_TTL_SECONDS)
    if fresh and not refresh:
        return SourceHealthResponse(health=_jsonable(stored))
    quality = await quality_store.summarize_source(source_id)
    catalog = await _catalog_coverage(user_sub, source_id, meta)
    snap = _build_health_snapshot(meta, quality, catalog)
    await set_source_health(source_id, snap)
    return SourceHealthResponse(health=snap)


@router.get("/admin/source-quality")
async def admin_source_quality(
    refresh: bool = False,
    _admin: str = Depends(require_admin),
) -> dict[str, Any]:
    """Platform-admin inventory: every source with its quality + user count, grouped
    by reseller (provider host). Cached on a TTL — one cheap read, not a live scan."""
    from hearqa_ai.iptv.quality_rollup import get_rollup
    return await get_rollup(refresh=refresh)


@router.delete("/sources/{source_id}", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def remove_source(
    source_id: str,
    user_sub: str = Depends(get_user_sub),
) -> None:
    """Unlink a source from the calling user (link row only — shared cache rows
    stay for other users / dedup). For Xtream sources also delete the stored
    credentials so the password doesn't outlive the source."""
    await delete_user_source(user_sub, source_id)
    # Creds are per-user (PK=IPTV#USER#{uid}); safe to always attempt both — a source
    # is at most one of these, and a no-op delete on the absent one is harmless.
    await delete_creds(user_sub, source_id)
    await delete_stalker_creds(user_sub, source_id)


def _stamp_with_profile(meta: dict | None) -> str | None:
    """The client channel-cache stamp = the content version folded with the playback
    profile version. A re-probe changes a source's SERVING (proxy vs direct) without
    changing its channel CONTENT, so a content-only stamp would let clients keep stale
    URLs. Folding probedAt in busts the client cache on any serving change. Client-cache
    only — the real bodyHash (content-change detection) is untouched."""
    if not meta:
        return None
    base = str(meta.get("bodyHash") or "")
    if not base and meta.get("lastRefreshAt"):
        base = f"r{int(meta['lastRefreshAt'])}"
    pp = meta.get("playbackProfile")
    if isinstance(pp, dict) and pp.get("probedAt"):
        base = f"{base}.p{int(pp['probedAt'])}"
    # ⚠️ E A ÉPOCA DE QUALIDADE, pelo MESMO motivo do `probedAt`: um veredito
    # novo pode mudar qual feed a rota entrega como primário (ver `proven_feeds`)
    # sem mudar o CONTEÚDO da fonte. Sem isto no carimbo, o cliente serviria a
    # ordem antiga do IndexedDB — possivelmente para sempre, já que uma fonte
    # estável não refresca — e a lição aprendida nunca chegaria à TV.
    qe = meta.get("qualityEpoch")
    if qe:
        base = f"{base}.q{int(qe)}"
    return base or None


async def probe_and_store_profile(
    source_id: str, *, password: str | None = None, country: str | None = None,
    probe_timeout: float = 45.0,
) -> dict[str, Any] | None:
    """Run the source_probe over a source's channels and persist its playbackProfile.
    Best-effort: never raises, never blocks anything user-facing. Used fire-and-forget
    at registration and inline by the cron re-probe. ``password`` unmasks Xtream URLs."""
    try:
        rows = await load_channels(source_id)
        if not rows:
            return None
        unmask = (lambda u: unmask_password(u, password)) if password else None
        prof = await probe_source(rows, unmask=unmask, country=country, probe_timeout=probe_timeout)
        await set_source_playback_profile(source_id, prof)
        return prof
    except Exception:
        log.warning("iptv_source_probe_failed", source_id=source_id)
        return None


def _xtream_ts_variant(real_url: str) -> str | None:
    """Derive the raw MPEG-TS live URL from an Xtream HLS / extension-less live
    URL. Xtream live URLs are ``{base}/live/{user}/{pass}/{stream_id}.{ext}`` —
    AVPlay (Samsung TV) plays the ``.ts`` form natively and lower-latency, and it
    sidesteps HLS-in-HEVC quirks. Returns None when the URL isn't a live URL, so
    the caller safely keeps HLS."""
    base = real_url.split("?", 1)[0]
    if base.endswith(".ts"):
        return real_url
    if base.endswith(".m3u8"):
        return real_url[: -len(".m3u8")] + ".ts"
    if re.search(r"/live/[^/]+/[^/]+/\d+$", base):
        return real_url + ".ts"
    return None


async def _require_owned_source(user_sub: str, source_id: str) -> dict[str, Any]:
    """Fetch a source's META, 404ing unless it exists AND is linked to the
    calling user. Xtream/stalker endpoints already get this transitively (their
    per-user creds lookup returns nothing for a non-owner), and a few endpoints
    check ``meta["ownerUserId"]`` directly — but plain-M3U sources have no creds
    row to piggyback on, so any endpoint returning source-specific data (channel
    URLs) or triggering a source-specific action (a refresh) for a source_id
    that ISN'T also creds-gated must call this explicitly. `source_id` is a
    deterministic hash of the M3U URL shared across users who register the same
    playlist (intentional, for cache reuse) — that's exactly why "the row
    exists" isn't enough proof the caller is one of ITS registered users."""
    meta = await get_source_meta(source_id)
    if not meta or not await get_user_source_link(user_sub, source_id):
        raise HTTPException(status_code=404, detail="Source not registered")
    return meta


@router.get("/sources/{source_id}/channels", response_model=ChannelsResponse, dependencies=[Depends(require_iptv_permission)])
async def list_channels(
    source_id: str,
    user_sub: str = Depends(get_user_sub),
    prefer: str | None = None,
    platform: str | None = None,
) -> ChannelsResponse:
    meta = await _require_owned_source(user_sub, source_id)
    # Mark the source actively used (feeds the cron's dormancy gate) — best-effort —
    # E, EM PARALELO, os feeds que já se provaram nesta fonte.
    #
    # ⚠️ EM PARALELO PORQUE SEQUENCIAL SERIA UM IMPOSTO. As duas leituras são
    # independentes, e medido contra produção o `gather` sai MAIS BARATO que as
    # sequenciais de hoje:
    #
    #     sequencial (touch + creds + qualidade)   412 ms
    #     em paralelo                              210 ms
    #
    # Ou seja: a evidência viaja de graça — a rota fica mais rápida, não mais
    # lenta. `proven_feeds` é best-effort e devolve `{}` em qualquer erro, então
    # o pior caso é a ordem de sempre.
    _, provados = await asyncio.gather(
        touch_source_seen(source_id, int(time.time())),
        quality_store.proven_feeds(source_id),
    )
    # For Xtream sources the stored stream URLs have the password masked — load
    # the caller's creds once to re-inject it server-side and hand the player an
    # ENCRYPTED (opaque) proxy URL so the password never reaches the browser.
    kind = str(meta.get("kind") or "m3u")
    is_xtream = kind == "xtream"
    # Stalker channel URLs are EPHEMERAL: the stored `url` is a raw portal `cmd`, not
    # a playable stream. We hand it to the client AS-IS; the client resolves it to a
    # real, short-lived URL at play time via POST .../resolve-live (the create_link
    # model). So no proxying/credentialing happens here for stalker.
    is_stalker = kind == "stalker"
    # Opt-in: the TV app (AVPlay) sends ?prefer=ts to get raw MPEG-TS for Xtream;
    # the PWA omits it and keeps HLS. M3U sources ignore it (provider URL fixed).
    want_ts = (prefer or "").lower() == "ts"
    # The Android app (Capacitor + native ExoPlayer/Media3) identifies itself so the
    # AVPlay-specific `needsProxy` override below (redirect-to-relative-segments HLS)
    # is NOT applied to it: per the HLS spec, segment URIs are resolved against the
    # PLAYLIST's own (post-redirect) fetch URL — ExoPlayer (like ffmpeg/hls.js/VLC and
    # what TiviMate/most third-party players use) does this correctly out of the box.
    # Samsung's Tizen AVPlay decoder is the outlier that black-screens on it — that is
    # the ONLY engine this profile flag was ever proven necessary for. Forcing Android
    # through the relay here would be pure unneeded bunny.net cost for a bug Android's
    # own player doesn't have. The proxy is still offered to Android as a FALLBACK
    # alternate (see the alt_urls loop below) in case a specific source misbehaves for
    # ExoPlayer too in some other, still-undiscovered way.
    is_android = (platform or "").lower() == "android"
    password: str | None = None
    if is_xtream:
        creds = await get_creds(user_sub, source_id)
        password = creds.password if creds else None
    # LEARNED SOURCE PLAYBACK PROFILE (from source_probe). When the probe proved this
    # source's DIRECT feeds are AVPlay-unreliable — HLS that 302-redirects to a CDN with
    # relative segments, or a live raw .ts that false-"not supported"s — the normalized
    # PROXY is the reliable primary for EVERY channel, first play. `absoluteDirectOk` lets
    # that proxy run MANIFEST-ONLY (segments straight from the CDN → ~zero Lambda egress).
    # Absent / low-confidence profile → every branch below behaves EXACTLY as before.
    _pp = meta.get("playbackProfile")
    _pp = _pp if isinstance(_pp, dict) else {}  # defensive: a non-dict never AttributeErrors the hot path
    _pp_trust = str(_pp.get("confidence") or "") in ("high", "medium")
    prof_needs_proxy = bool(_pp_trust and _pp.get("needsProxy"))
    prof_abs_direct = bool(_pp.get("absoluteDirectOk"))
    # Groups whose sampled channel is PORTRAIT (vertical) — those channels share a
    # format (cam/social feeds), so the whole group is stamped orientation=portrait
    # without probing each one. A device-neutral fact; the client decides phone-only.
    _portrait_groups = {str(g) for g in (_pp.get("portraitGroups") or []) if g}
    # Transform a stored stream URL → the playable (proxied/credentialed) URL the
    # client should use. Shared by the primary URL + each fallback alternate.
    def _playable(stored: str) -> tuple[str, str | None, str]:
        fmt = str(infer_stream_format(stored)) or "unknown"
        if is_stalker:
            # Raw cmd — not yet a URL. Pass through; client resolves at play time.
            return (stored, None, "unknown")
        if is_xtream and password:
            real = unmask_password(stored, password)
            # The PROXIED failover is built from the base/HLS form (NOT the raw .ts):
            # relayed HLS is segmented — each segment a short request that survives
            # the Lambda function timeout — whereas a raw .ts through the proxy is one
            # long connection that the timeout would cut. Direct play (below) is raw
            # .ts for native low latency; the relay only ever runs as the rare failover.
            proxied = proxied_channel_url(real, secure=True)
            if want_ts:
                # PROFILE OVERRIDE: a source whose probe proved direct feeds are AVPlay-
                # unreliable (HLS-redirect-relative / false-not-supported live .ts) plays
                # the NORMALIZED PROXY as the reliable primary, first try — no doomed
                # direct→fallback detour. manifest-only when segments are absolute-direct
                # (the bandwidth-cheap path); the raw .ts + .m3u8 are kept as fallbacks
                # (injected in the loop) for the rare case the proxy is down.
                if prof_needs_proxy and not is_android:
                    mo = proxied_channel_url(real, secure=True, manifest_only=prof_abs_direct)
                    return (mo or proxied or real, mo or proxied, "hls")
                # The paired TV plays the provider DIRECTLY: native AVPlay (no browser
                # CORS), the user's home residential IP, no relay hop — no Lambda
                # timeout, no proxy throttle. PRIMARY = raw .ts: LOWEST latency, so every
                # channel that already works keeps playing instantly with ZERO added
                # delay. The native HLS (.m3u8) variant is injected as the FIRST fallback
                # in the channel loop — a raw live TS sometimes reports a false "not
                # supported" on AVPlay even for plain H.264/AAC, and HLS (AVPlay's robust
                # live format) rescues exactly those channels. So ONLY the channels that
                # don't already work ever pay HLS's higher latency. The encrypted HLS
                # proxy stays the final relay. Returned only to the paired device; never logged.
                ts = _xtream_ts_variant(real)
                return (ts or real, proxied, "ts" if ts else fmt)
            return (proxied or "", proxied, fmt)  # PWA: never expose the credentialed URL
        proxied = proxied_channel_url(stored)
        return (stored, proxied, fmt)

    rows = await load_channels(source_id)
    channels = []
    for r in rows:
        stored = str(r.get("url") or "")
        fmt = str(r.get("streamFormat") or "") or infer_stream_format(stored)
        # The PWA (browser) relays EVERY channel through the proxy — an https
        # channel routinely carries mixed-content / CORS-broken SEGMENTS that only
        # the manifest-rewriting proxy fixes in a browser. The paired TV (native
        # AVPlay, no CORS) plays DIRECT (see _playable) with the proxy as failover.
        # Either way the proxy stays active — the failover depends on it.
        display_url, proxied, sniffed = _playable(stored)
        if is_xtream and password:
            fmt = sniffed  # "ts" for the low-latency AVPlay primary
        # Fallback alternates → same transform; the player fails over to these.
        alt_urls: list[str] = []
        # TV (native AVPlay) fallbacks, injected BEFORE the provider's own alternates:
        #  • normal source → native HLS (.m3u8) right after the low-latency raw-.ts
        #    primary (HLS rescues channels where a raw live TS false-"not supported"s);
        #  • profile says needs-proxy → the proxy is the primary, so offer the direct
        #    raw .ts then native .m3u8 as fallbacks for the rare proxy-down case.
        if is_xtream and password and want_ts:
            real0 = unmask_password(stored, password)
            if prof_needs_proxy and not is_android:
                cands: list[str] = []
                # When the primary is the MANIFEST-ONLY proxy, the FULL-RELAY proxy is the
                # first fallback: it rescues a source whose CDN binds segments to the
                # manifest-fetch IP (so the TV can't fetch them direct) by relaying the
                # bytes through the Lambda. Then the direct raw .ts + native .m3u8.
                if prof_abs_direct:
                    relay = proxied_channel_url(real0, secure=True)  # no m=1 → full relay
                    if relay:
                        cands.append(relay)
                cands.append(_xtream_ts_variant(real0) or "")
                cands.append(real0)
                for cand in cands:
                    if cand and cand != display_url and cand not in alt_urls:
                        alt_urls.append(cand)
            elif prof_needs_proxy and is_android:
                # Android already plays DIRECT as primary (see _playable above) — the
                # proxy is offered here ONLY as a last-resort fallback, never the first
                # try, so this source only ever costs bunny.net relay if ExoPlayer
                # itself actually fails on it (unconfirmed/rare) rather than by default.
                cands = []
                mo = proxied_channel_url(real0, secure=True, manifest_only=prof_abs_direct)
                if mo:
                    cands.append(mo)
                full_relay = proxied_channel_url(real0, secure=True)
                if full_relay and full_relay != mo:
                    cands.append(full_relay)
                for cand in cands:
                    if cand and cand != display_url and cand not in alt_urls:
                        alt_urls.append(cand)
            elif real0 and real0 != display_url:
                alt_urls.append(real0)
        for a in (r.get("altUrls") or []):
            au, _ap, _af = _playable(str(a))
            if au and au not in alt_urls:
                alt_urls.append(au)
        # A LIÇÃO APRENDIDA VOLTA PARA A REPRODUÇÃO.
        #
        # Se alguém já provou que ESTE canal só toca pelo relay, entregue o relay
        # como primário — para todo mundo, já na PRIMEIRA sintonia. Sem isto, cada
        # TV re-descobre sozinha: `probeTimeoutMs` (2 s) + `prepareTimeoutMs`
        # (até 13 s) por hop morto, toda vez, até acertar.
        #
        # ⚠️ REORDENA, NUNCA REMOVE. O feed que era primário vira o primeiro
        # alternativo, então a cadeia continua completa e um veredito errado custa
        # alguns segundos — jamais um canal inatingível. É o mesmo invariante que
        # o `streamPref` do cliente já respeita.
        #
        # ⚠️ E SÓ COM PROVA DE QUE TOCOU (`plays > 0`, ver `proven_feeds`): uma
        # falha isolada pode ser a origem em manutenção ou a rede do outro
        # usuário, e não é motivo para mandar todo mundo pelo relay pago.
        # ⚠️ A VARIÁVEL É `proxied` — `proxied_url` NUNCA EXISTIU nesta função.
        # O `and` fazia curto-circuito enquanto `provados` vinha sempre vazio (a
        # escrita de vereditos estava quebrada, ver test_ttl_e_palavra_reservada),
        # então o NameError só apareceu quando a telemetria voltou a gravar:
        # HTTP 500 na rota INTEIRA e o app dizendo "Nenhum canal nesta fonte"
        # para uma fonte com 2.228 canais saudáveis.
        if provados and proxied and display_url != proxied:
            if provados.get(f"{source_id}:{str(r.get('tvgId') or r.get('name') or '')}"):
                if display_url and display_url not in alt_urls:
                    alt_urls.insert(0, display_url)
                display_url = proxied
        channels.append(
            ChannelRow(
                tvg_id=str(r.get("tvgId") or ""),
                name=str(r.get("name") or "Unknown"),
                logo=r.get("logo"),
                group=str(r.get("group") or ""),
                country=r.get("country"),
                language=r.get("language"),
                url=display_url,
                proxied_url=proxied,
                stream_format=fmt or "unknown",
                alt_urls=alt_urls,
                tv_archive=bool(r.get("tvArchive")),
                tv_archive_days=int(r.get("tvArchiveDays") or 0),
                stream_id=(str(r.get("streamId")) if r.get("streamId") else None),
                genre=str(r.get("genre") or "other"),
                is_adult=bool(r.get("isAdult")),
                orientation=("portrait" if str(r.get("group") or "") in _portrait_groups else None),
            )
        )
    return ChannelsResponse(
        source_id=source_id,
        channels=fold_hevc_duplicates(channels),
        last_refresh_at=int(meta.get("lastRefreshAt") or 0) or None,
        epg_match_rate=_as_float(meta.get("epgMatchRate")),
    )


class ProgramEnrichResponse(BaseModel):
    """TMDB art + synopsis for a live channel's NOW-PLAYING programme, when its title is
    a movie/series. Empty (all-null) for news/talk/sport/loop titles — the client then
    keeps the bare EPG card. All fields nullable so old clients ignore the addition."""
    tmdb_id: int | None = None
    media_type: str | None = None
    title: str | None = None
    poster: str | None = None
    backdrop: str | None = None
    year: str | None = None
    rating: float | None = None
    age_rating: str | None = None
    genres: list[str] = []
    overview: str | None = None
    runtime: int | None = None
    description: str | None = None  # L4: a one-line "what this channel shows" when the
    #   now-playing title isn't a movie/series (news/sport) OR the channel has no EPG.


@router.get("/sources/{source_id}/program-enrich", response_model=ProgramEnrichResponse, dependencies=[Depends(require_iptv_permission)])
async def program_enrich(
    source_id: str,
    title: str | None = None,
    channel: str | None = None,
    lang: str | None = None,
    user_sub: str = Depends(get_user_sub),
) -> ProgramEnrichResponse:
    """LAZY info enrichment for the channel the user RESTED on. Two layers, one call:
      • L3 — if the now-playing `title` is a movie/series, return its TMDB poster +
        synopsis + ★ (globally cached + negative-cached);
      • L4 — else (news/sport title, or a no-EPG channel) return a one-line "what this
        channel shows" for the `channel` name (cached LLM, the floor so a guide-less
        channel is never just a name).
    Off the guide-load path; one channel per rest. INTERNATIONAL: the region (matching +
    synopsis language) and the description language are the SOURCE's country, else the
    user's app locale (`lang`), else neutral — never a hardcoded market."""
    meta = await get_source_meta(source_id)
    country = str((meta or {}).get("country") or "") or None if meta else None
    region = region_for(country, lang)
    if title and title.strip():
        slim = await enrich_program_title(title, region)
        if slim:
            return ProgramEnrichResponse(**slim)  # L3: rich program card
    # L4 floor: describe the channel itself (in the user's language).
    if channel and channel.strip():
        descs = await describe_channels([channel], lang or (country or "").lower() or None)
        if descs.get(channel):
            return ProgramEnrichResponse(description=descs[channel])
    return ProgramEnrichResponse()


@router.post("/health", response_model=HealthResponse, dependencies=[Depends(require_iptv_permission)])
async def channel_health(
    req: HealthRequest,
    user_sub: str = Depends(get_user_sub),
) -> HealthResponse:
    """Liveness-probe a batch of channel URLs so the grid can hide dead
    free-IPTV origins. Bounded + cached server-side; verdicts are
    conservative (only definitive failures are "dead", everything else is
    kept "unknown" → fail-open)."""
    _ = user_sub  # auth gates the probe; results aren't user-specific
    results = await probe_channel_urls(req.urls)
    return HealthResponse(results=results)


@router.get("/live-now", dependencies=[Depends(require_iptv_permission)])
async def live_now(user_sub: str = Depends(get_user_sub)) -> dict:
    """What's actually on the user's OWN sports channels right now (+ coming up),
    read from their guide (EPG) — no external fixtures, no broadcaster guessing.
    The small LLM reads mojibaked/multilingual programme titles into structured
    events (cached forever per title), the per-source result is cached ~10 min by
    bodyHash, and the user's followed teams (from prefs) float their matches first.
    Empty when nothing's on / the source has no sports-channel EPG."""
    from hearqa_ai.iptv.live_now import live_now_for_user
    from hearqa_ai.prefs.store import get_content_prefs
    try:
        prefs = await get_content_prefs(user_sub)
    except Exception:
        prefs = {}
    events = await live_now_for_user(user_sub, list(prefs.get("teams") or []))
    return {"events": events}


@router.get("/sources/{source_id}/epg", response_model=EpgResponse, dependencies=[Depends(require_iptv_permission)])
async def list_epg(
    source_id: str,
    channel_id: str,
    start_epoch: int,
    end_epoch: int,
    user_sub: str = Depends(get_user_sub),
) -> EpgResponse:
    _ = user_sub
    if end_epoch <= start_epoch:
        raise HTTPException(status_code=400, detail="end_epoch must be > start_epoch")
    rows = await load_epg_window(source_id, channel_id, start_epoch, end_epoch)
    programmes = [
        ProgrammeRow(
            channel_id=str(r.get("channelId") or channel_id),
            start_epoch=int(r.get("startEpoch") or 0),
            stop_epoch=int(r.get("stopEpoch") or 0),
            title=str(r.get("title") or ""),
            description=r.get("description"),
            category=r.get("category"),
        )
        for r in rows
    ]
    return EpgResponse(source_id=source_id, programmes=programmes)


class BulkEpgRequest(BaseModel):
    channel_ids: list[str] = Field(..., max_length=400)
    start_epoch: int
    end_epoch: int


@router.post("/sources/{source_id}/epg/bulk", response_model=EpgResponse, dependencies=[Depends(require_iptv_permission)])
async def list_epg_bulk(
    source_id: str,
    req: BulkEpgRequest,
    user_sub: str = Depends(get_user_sub),
) -> EpgResponse:
    """The TV guide's window of programmes for MANY channels in ONE call — keeps the
    grid's API cost to a single request per visible window (vs one per channel). The
    response is a flat list (each row carries its channel_id); the client groups it."""
    _ = user_sub
    if req.end_epoch <= req.start_epoch:
        raise HTTPException(status_code=400, detail="end_epoch must be > start_epoch")
    ids = [c for c in dict.fromkeys(req.channel_ids) if c][:400]  # dedup, bound
    if not ids:
        return EpgResponse(source_id=source_id, programmes=[])
    windows = await asyncio.gather(
        *(load_epg_window(source_id, cid, req.start_epoch, req.end_epoch) for cid in ids),
        return_exceptions=True,
    )
    programmes: list[ProgrammeRow] = []
    for cid, rows in zip(ids, windows):
        if isinstance(rows, BaseException):
            continue  # one bad channel never fails the whole grid
        programmes.extend(
            ProgrammeRow(
                channel_id=str(r.get("channelId") or cid),
                start_epoch=int(r.get("startEpoch") or 0),
                stop_epoch=int(r.get("stopEpoch") or 0),
                title=str(r.get("title") or ""),
                description=r.get("description"),
                category=r.get("category"),
            )
            for r in rows
        )
    return EpgResponse(source_id=source_id, programmes=programmes)


@router.get("/sources/{source_id}/epg/search", response_model=EpgResponse, dependencies=[Depends(require_iptv_permission)])
async def search_epg(
    source_id: str,
    q: str,
    start_epoch: int,
    end_epoch: int,
    user_sub: str = Depends(get_user_sub),
) -> EpgResponse:
    """Search screen's "Programação" group — programmes across EVERY channel
    of this source whose title/sub-title matches `q`, restricted to a caller-
    supplied window (the client sends "now .. +24h" so results always read as
    a near-term timeline, never stale/far-future clutter). One S3 read no
    matter how many channels match (see epg_s3_store.search_epg)."""
    _ = user_sub
    if end_epoch <= start_epoch:
        raise HTTPException(status_code=400, detail="end_epoch must be > start_epoch")
    if len(q.strip()) < 2:
        return EpgResponse(source_id=source_id, programmes=[])
    rows = await search_epg_titles(source_id, q, start_epoch, end_epoch)
    programmes = [
        ProgrammeRow(
            channel_id=str(r.get("channelId") or ""),
            start_epoch=int(r.get("startEpoch") or 0),
            stop_epoch=int(r.get("stopEpoch") or 0),
            title=str(r.get("title") or ""),
            description=r.get("description"),
            category=r.get("category"),
        )
        for r in rows
    ]
    return EpgResponse(source_id=source_id, programmes=programmes)


async def _refresh_one_meta(meta: dict) -> bool:
    """Refresh a single source from its META row, server-side, with the owner's
    stored creds. Re-decodes (charset) + re-classifies genres + re-matches EPG +
    advances the owned-catalog cursor. Returns True on success."""
    source_id = str(meta.get("PK") or "").split("IPTV#SRC#", 1)[-1]
    owner = str(meta.get("ownerUserId") or "")
    kind = str(meta.get("kind") or "m3u")
    if not source_id or not owner or str(meta.get("access") or "") == "client":
        return False  # client-fetched (geo/Cloudflare-blocked) sources can't refresh server-side
    if kind == "xtream":
        creds = await get_creds(owner, source_id)
        if not creds:
            return False
        await refresh_xtream_live(
            source_id, user_id=owner, creds=creds,
            m3u_url=derive_m3u_url(creds), xmltv_url=derive_xmltv_url(creds),
            scrub_secret=creds.password,
            has_vod=bool(meta.get("hasVod")), has_series=bool(meta.get("hasSeries")),
        )
    elif kind == "stalker":
        screds = await get_stalker_creds(owner, source_id)
        if not screds:
            return False
        await refresh_stalker(
            source_id, user_id=owner, creds=screds,
            country=str(meta.get("country") or "") or None,
        )
    else:
        m3u_url = str(meta.get("m3uUrl") or "")
        if not m3u_url:
            return False
        xmltv_url = meta.get("xmltvUrl")
        await refresh_source(
            source_id, user_id=owner, m3u_url=m3u_url,
            xmltv_url=str(xmltv_url) if xmltv_url else None,
            previous_hash=str(meta.get("bodyHash") or "") or None, source_kind=kind,
        )
    return True


@router.post("/internal/refresh-due")
async def refresh_due(
    limit: int = 5,
    source: str | None = None,
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
) -> dict[str, int]:
    """Scheduled sweep so content is NEVER outdated for ANY user — even those who
    don't open the app. With `?source=<id>` refreshes just that source (1 GetItem,
    no table scan); without it, refreshes the most-stale sources (needs the Scan
    grant). Cron-only: guarded by the internal token (normal CloudFront-edge users
    don't have it)."""
    expected = get_settings().iptv_internal_token
    if expected and x_internal_token != expected:
        raise HTTPException(status_code=403, detail="forbidden")
    if source:
        m = await get_source_meta(source)
        due = [m] if m else []
    else:
        now = int(time.time())
        # Activity-gate: skip sources nobody has opened in 30 days (they self-heal on
        # the owner's next open) — so the free app doesn't pay to refresh dormant users.
        due = await scan_due_sources(
            # 6h (was 12h) so the GUIDE stays fresh — the dominant cost (programme
            # writes) is now gated on the xmltvHash, so a 6h eligibility check that
            # finds an unchanged guide is nearly free. The 30-day dormancy gate below
            # still keeps the free app from paying to refresh sources nobody opens.
            now=now, max_age_seconds=6 * 3600, limit=max(1, min(limit, 25)),
            active_within_seconds=30 * 24 * 3600,
        )
    refreshed = 0
    probed = 0
    now_ts = int(time.time())
    for meta in due:
        sid = str(meta.get("PK") or "").split("IPTV#SRC#", 1)[-1]
        try:
            if await _refresh_one_meta(meta):
                refreshed += 1
        except Exception:
            log.warning("iptv_refresh_due_one_failed", source_id=sid, exc_info=True)

    # A SONDA, EM SEU PRÓPRIO LAÇO — e as duas razões estão medidas em produção.
    #
    # ⚠️ 1. ELA ESTAVA PRESA ATRÁS DO REFRESH, no mesmo `try`. Uma exceção em
    # `_refresh_one_meta` (um provedor instável, uma busca parcial, uma lista
    # vazia) pulava a sonda daquela fonte na varredura inteira — e a fonte que
    # mais precisa de perfil é justamente a instável.
    #
    # ⚠️ 2. E O CANDIDATO ERA `due`, que é a lista de quem tem CONTEÚDO velho.
    # A elegibilidade da sonda (perfil ausente/desatualizado) não tem relação
    # nenhuma com isso, nem com o portão de dormência de 30 dias, que existe
    # para não pagar refresh de quem não abre o app. Medido: `scan_due_sources`
    # devolvia ZERO fontes, e uma fonte com 892 canais estava sem perfil há 38
    # DIAS — o cron rodou a cada 3 h todo esse tempo e nunca a alcançou.
    #
    # A consequência do perfil ausente é concreta: o serializer entrega URLs sem
    # saber COMO a fonte serve, e o player descobre falhando — até 15 s por canal
    # na escada de recuperação.
    #
    # NUNCA-PERFILADA PRIMEIRO, de graça: `probedAt` ausente vira 0, então a
    # ordenação crescente já a coloca na frente das meramente desatualizadas.
    try:
        candidatos = due if source else await scan_due_sources(
            now=now_ts, max_age_seconds=0, limit=25, active_within_seconds=None,
        )
    except Exception:
        log.warning("iptv_probe_scan_failed", exc_info=True)
        candidatos = due
    candidatos = sorted(
        candidatos,
        key=lambda m: int((m.get("playbackProfile") or {}).get("probedAt") or 0),
    )
    for meta in candidatos:
        # `probed < 2` FICA: é controle de custo real (a sonda faz até 12
        # amostras de rede por fonte), e nada aqui justifica mexer nele.
        if probed >= 2:
            break
        sid = str(meta.get("PK") or "").split("IPTV#SRC#", 1)[-1]
        try:
            pp = meta.get("playbackProfile") or {}
            age = now_ts - int(pp.get("probedAt") or 0)
            stale_schema = int(pp.get("schemaVersion") or 0) < PROBE_SCHEMA_VERSION
            kind = str(meta.get("kind") or "m3u")
            owner = str(meta.get("ownerUserId") or "")
            if (not pp or stale_schema or age > 14 * 24 * 3600) and owner and kind in ("xtream", "m3u") \
                    and str(meta.get("access") or "") != "client":
                pw = None
                if kind == "xtream":
                    c = await get_creds(owner, sid)
                    pw = c.password if c else None
                if await probe_and_store_profile(sid, password=pw, country=str(meta.get("country") or "") or None):
                    probed += 1
        except Exception:
            log.warning("iptv_probe_due_one_failed", source_id=sid, exc_info=True)
    log.info("iptv_refresh_due", due=len(due), refreshed=refreshed, probed=probed)
    return {"due": len(due), "refreshed": refreshed, "probed": probed}


# Com que idade uma fonte JÁ COMPLETA volta à fila de descoberta.
#
# O trade-off é entre custo e frescor, e os dois lados são conhecidos: reabrir
# a cada tick faria toda fonte completa varrer o provedor 8x/dia (o gasto que a
# guarda existe para evitar); nunca reabrir foi o defeito — um mês parado com
# 216 títulos novos do lado de fora.
#
# 24 h é o menor período que custa no MÁXIMO uma varredura por dia por fonte
# (o cron roda de 3 em 3 horas, então 7 dos 8 ticks continuam pulando), e
# nenhum catálogo de IPTV muda mais rápido que isso de forma que o usuário note.
# A varredura em si é barata: o `index_catalog_chunk` é paginado e resumível, e
# a resolução reusa o cache GLOBAL por tmdb_id entre todos os usuários.
_CATALOG_RECHECK_SECONDS = 24 * 3600


@router.post("/internal/enrich-due")
async def enrich_due(
    limit: int = 5,
    source: str | None = None,
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
) -> dict[str, int]:
    """Background POSTER-coverage sweep so NO owned title stays a black placeholder — even
    for content nobody has opened. Advances each active Xtream source's whole owned catalog
    (paged + resumable) until every title has its TMDB poster/metadata. Cheap TMDB-only work:
    the Bedrock embed/cinematic profile is DEFERRED to lazy open (`skip_embed`), so a full
    catalog fills for ~free, and the GLOBAL per-tmdb_id cache means overlapping users share it.
    `?source=<id>` targets one source (no scan). Cron-only (internal token)."""
    from hearqa_ai.iptv.catalog_index import DEFAULT_BUDGET, index_catalog_chunk

    expected = get_settings().iptv_internal_token
    if expected and x_internal_token != expected:
        raise HTTPException(status_code=403, detail="forbidden")
    lim = max(1, min(limit, 10))
    now = int(time.time())
    if source:
        m = await get_source_meta(source)
        candidates = [m] if m else []
    else:
        # Over-fetch (many may already be complete) + 30-day dormancy gate so the free app
        # never pays to backfill sources nobody opens ($0-idle preserved).
        candidates = await scan_enrich_due_sources(
            now=now, limit=max(lim * 3, 15), active_within_seconds=30 * 24 * 3600,
        )
    # GLOBAL wall-clock budget so the whole sweep returns well under the Lambda's 90s
    # timeout (the cron hits the Function URL directly). Per-source time is carved from
    # what's left. Everything is resumable (cursor persisted per chunk), so a source that
    # doesn't finish this tick continues next tick.
    sweep_started = time.monotonic()
    global_deadline = 75.0
    advanced = 0
    total_enriched = 0
    for meta in candidates:
        if advanced >= lim or time.monotonic() - sweep_started > global_deadline:
            break
        sid = str(meta.get("PK") or "").split("IPTV#SRC#", 1)[-1]
        owner = str(meta.get("ownerUserId") or "")
        if not sid or not owner or str(meta.get("kind") or "") != "xtream" \
                or str(meta.get("access") or "") == "client":
            continue
        try:
            if not source:  # scan path: skip a source already fully covered
                st = await catalog_store.get_status(owner, sid) or {}
                # ⚠️ "COMPLETO" É SOBRE OS TÍTULOS QUE JÁ CONHECEMOS, NÃO SOBRE O
                # PROVEDOR. `enrichComplete` quer dizer "todo título conhecido tem
                # pôster" — enriquecimento. Usá-lo sozinho como gate respondia a
                # OUTRA pergunta ("há algo novo lá fora?") e criava um ciclo fechado:
                #
                #   enrichComplete=True → o cron pula → ninguém indexa →
                #   nada descobre título novo → nada reseta a flag → para sempre
                #
                # O reset existe e está correto (`catalog_index`: `if matched > 0:
                # enrichComplete = False`), só que vive DENTRO da função que o cron
                # deixou de chamar. Medido em produção: uma fonte parada em
                # total=18786 desde 31/07 enquanto o provedor já tinha 19002 — 216
                # títulos invisíveis por um mês, com o cron rodando 8x/dia e ZERO
                # FailedInvocations. Um cron verde que não faz nada.
                #
                # Todo provedor IPTV adiciona conteúdo — é o que ele vende. Então a
                # fonte volta à fila quando a última DESCOBERTA envelhece, e o
                # `lastIndexedAt` (que já era gravado) é esse carimbo.
                #
                # ⚠️ AUSENTE/0 CONTA COMO ANTIGO. Uma linha legada sem o carimbo é a
                # mais desatualizada de todas; tratá-la como recém-vista devolveria o
                # defeito exatamente onde ele é pior.
                if st.get("enrichComplete"):
                    visto_ha = now - int(st.get("lastIndexedAt") or 0)
                    if visto_ha < _CATALOG_RECHECK_SECONDS:
                        continue
            creds = await get_creds(owner, sid)
            if not creds:
                continue
            region = str(meta.get("country") or "") or None
            # Drive chunks until this source is fully enriched, its per-source slice, or
            # the global budget — whichever first.
            src_started = time.monotonic()
            src_deadline = min(25.0, global_deadline - (time.monotonic() - sweep_started))
            while (time.monotonic() - src_started < src_deadline
                   and time.monotonic() - sweep_started < global_deadline):
                res = await index_catalog_chunk(
                    owner, sid, creds, budget=DEFAULT_BUDGET, deadline_seconds=8.0,
                    region=region, full_enrich=True,
                )
                total_enriched += int(res.get("enriched") or 0)
                if res.get("done") and res.get("enrich_complete"):
                    break
            advanced += 1
        except Exception:
            log.warning("iptv_enrich_due_one_failed", source_id=sid, exc_info=True)
    log.info("iptv_enrich_due", candidates=len(candidates), advanced=advanced, enriched=total_enriched)
    return {"candidates": len(candidates), "advanced": advanced, "enriched": total_enriched}


#: Quanto tempo a varredura inteira pode levar. Igual ao `enrich-due`: bem
#: abaixo dos 90 s do Lambda, porque o cron bate direto na Function URL.
_RAILS_SWEEP_DEADLINE = 75.0

#: Só recompute chaves que já passaram do TTL. Uma linha fresca não ganha nada
#: com uma recomputação — e cada uma custa uma leitura da biblioteca inteira.
_RAILS_MIN_AGE = 900


@router.post("/internal/rails-due", dependencies=[Depends(require_service_token)])
async def rails_due(limit: int = 5) -> dict[str, int]:
    """Recomputa os trilhos da tela inicial ANTES de alguém abrir o app.

    ⚠️ ISTO É O CONSERTO DOS 7 SEGUNDOS, e a razão de ele existir está no
    comentário de `catalog_service.build_rails`: aquele cache tem UM escritor —
    a requisição do usuário. Nada nunca o revalidou, e a prova estava em
    produção: as seis linhas de trilhos tinham 16, 26, 37, 39, 41 e 44 DIAS
    contra um TTL de 15 minutos. Quem paga o recálculo é sempre quem está
    esperando a tela abrir.

    É a diferença de desenho que a Netflix tem e nós não tínhamos: a home é um
    artefato materializado por um trabalho de fundo, e servir é ler uma linha.
    A linha `RAILS#` já ERA esse artefato — faltava quem a escrevesse.

    ⚠️ ENUMERA USUÁRIOS PELO ÍNDICE QUE JÁ EXISTE. `scan_enrich_due_sources`
    (GSI2) já seleciona exatamente a população certa: fontes com VOD/série,
    ativas nos últimos 30 dias. Uma fonte só de canais ao vivo não tem títulos
    e `_compute_rails` devolveria `[]` — não há trilho para aquecer. Nenhum
    índice novo, nenhum Scan.

    ⚠️ E DEDUPLICA POR USUÁRIO. O GSI devolve FONTES; os trilhos são por
    USUÁRIO. Quem tem duas fontes apareceria duas vezes, e cada recomputação lê
    a biblioteca inteira e pode disparar uma chamada de modelo.

    ⚠️ NÃO ESTENDE `enrich-due`. Aquele já roda até o limite de 75 s (e, agora
    que os atalhos declaram `enrich_complete`, finalmente gasta esse tempo com
    trabalho real). Somar trilhos ali tiraria orçamento da cobertura de
    pôsteres.
    """
    lim = max(1, min(limit, 10))
    now = int(time.time())
    iniciou = time.monotonic()
    try:
        candidatos = await scan_enrich_due_sources(
            now=now, limit=max(lim * 3, 15), active_within_seconds=30 * 24 * 3600,
        )
    except Exception:
        log.warning("iptv_rails_due_scan_failed", exc_info=True)
        candidatos = []

    vistos: set[str] = set()
    usuarios = 0
    chaves = 0
    for meta in candidatos:
        if usuarios >= lim or time.monotonic() - iniciou > _RAILS_SWEEP_DEADLINE:
            break
        dono = str(meta.get("ownerUserId") or "")
        if not dono or dono in vistos:
            continue
        vistos.add(dono)
        try:
            # As chaves que este usuário REALMENTE tem — nunca um produto
            # cartesiano de locale × kind × adult. Ver `list_rails_keys`.
            existentes = await catalog_store.list_rails_keys(dono)
            if not existentes:
                # Sem linha nenhuma: ele ainda não abriu a home. Recomputar
                # agora seria adivinhar o locale dele, e a primeira abertura
                # grava a chave certa de qualquer forma.
                continue
            usuarios += 1
            for chave, gravado_em in existentes:
                if time.monotonic() - iniciou > _RAILS_SWEEP_DEADLINE:
                    break
                if now - gravado_em < _RAILS_MIN_AGE:
                    continue
                locale, _, resto = chave.partition(":")
                kind_txt, _, adult_txt = resto.partition(":")
                await catalog_service.refresh_rails(
                    dono,
                    locale=locale or "en",
                    kind=kind_txt if kind_txt in ("movie", "series") else None,
                    include_adult=adult_txt == "1",
                    key=chave,
                )
                chaves += 1
        except Exception:
            # Uma biblioteca problemática não pode abortar a varredura — mesmo
            # contrato do `enrich-due`.
            log.warning("iptv_rails_due_one_failed", user=dono[:8], exc_info=True)
    log.info("iptv_rails_due", candidates=len(candidatos), users=usuarios, keys=chaves)
    return {"candidates": len(candidatos), "users": usuarios, "keys": chaves}


@router.post("/sources/{source_id}/refresh", response_model=RegisterSourceResponse, dependencies=[Depends(require_iptv_permission)])
async def force_refresh(
    source_id: str,
    user_sub: str = Depends(get_user_sub),
) -> RegisterSourceResponse:
    """Force a refresh ignoring the body-hash skip. For a user who knows their
    playlist changed — the cron sweep uses the separate internal-token-gated
    `/internal/refresh-due`, not this route, so gating this one to the owner
    doesn't affect it."""
    meta = await _require_owned_source(user_sub, source_id)
    kind = str(meta.get("kind") or "m3u")
    if kind == "stalker":
        screds = await get_stalker_creds(user_sub, source_id)
        if not screds:
            raise HTTPException(
                status_code=422,
                detail="This portal needs to be reconnected — please add it again.",
            )
        try:
            result = await refresh_stalker(
                source_id, user_id=user_sub, creds=screds,
                country=str(meta.get("country") or "") or None,
            )
        except (StalkerError, httpx.HTTPError, ValueError) as exc:
            log.warning("iptv_force_refresh_failed", source_id=source_id, error=str(exc))
            raise HTTPException(status_code=422, detail="Couldn't refresh this portal just now. Please try again.") from exc
        return RegisterSourceResponse(
            source_id=source_id,
            channel_count=result.channel_count,
            programme_count=result.programme_count,
            epg_match_rate=result.epg_match_rate,
            skipped=result.skipped,
            access=result.access,
        )
    is_xtream = kind == "xtream"
    if is_xtream:
        # The stored META URLs are masked — re-derive the credentialed URLs from
        # the KMS-encrypted creds rather than using the masked ones.
        creds = await get_creds(user_sub, source_id)
        if not creds:
            raise HTTPException(
                status_code=422,
                detail="This provider needs to be reconnected — please sign in again.",
            )
        has_vod, has_series = await detect_capabilities(creds)
        try:
            result = await refresh_xtream_live(
                source_id,
                user_id=user_sub,
                creds=creds,
                m3u_url=derive_m3u_url(creds),
                xmltv_url=derive_xmltv_url(creds),
                scrub_secret=creds.password,
                has_vod=has_vod,
                has_series=has_series,
            )
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("iptv_force_refresh_failed", source_id=source_id, error=str(exc))
            raise HTTPException(status_code=422, detail="Couldn't refresh this provider just now. Please try again.") from exc
        # Drain a chunk of the owned-catalog cursor on each refresh (incl. the
        # cron) — larger budget than connect since a refresh isn't latency-critical.
        if has_vod or has_series:
            await index_catalog_safe(
                user_sub, source_id, creds, budget=250, deadline_seconds=12.0,
            )
        return RegisterSourceResponse(
            source_id=source_id,
            channel_count=result.channel_count,
            programme_count=result.programme_count,
            epg_match_rate=result.epg_match_rate,
            skipped=result.skipped,
            access=result.access,
        )
    m3u_url = str(meta.get("m3uUrl") or "")
    xmltv_url_raw = meta.get("xmltvUrl")
    xmltv_url = str(xmltv_url_raw) if xmltv_url_raw else None
    try:
        result = await refresh_source(
            source_id,
            user_id=user_sub,
            m3u_url=m3u_url,
            xmltv_url=xmltv_url,
            previous_hash=None,  # force re-parse even on hash match
        )
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("iptv_force_refresh_failed", source_id=source_id, error=str(exc))
        raise HTTPException(status_code=422, detail="Couldn't refresh this source just now. Please try again.") from exc
    return RegisterSourceResponse(
        source_id=source_id,
        channel_count=result.channel_count,
        programme_count=result.programme_count,
        epg_match_rate=result.epg_match_rate,
        skipped=result.skipped,
        access=result.access,
    )


# Decoded-size caps for the client-ingest path. The request itself is bounded by
# the Lambda 6 MB payload limit, so clients send the XMLTV GZIPPED (the parse
# pipeline auto-decompresses) to stay small; these are belt-and-suspenders.
_INGEST_M3U_MAX = 8 * 1024 * 1024
_INGEST_XMLTV_MAX = 8 * 1024 * 1024


class IngestRequest(BaseModel):
    # Base64 of the raw M3U the home-network client fetched (required) + the raw
    # XMLTV guide (optional — send it GZIPPED to fit the request limit; the parse
    # pipeline auto-decompresses). No multipart dep: a JSON body keeps the Python
    # Lambda's import surface minimal.
    m3u_b64: str = Field(..., min_length=1)
    xmltv_b64: str | None = None


def _decode_capped(b64: str, max_bytes: int, what: str) -> bytes:
    import base64
    try:
        data = base64.b64decode(b64, validate=False)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"The {what} upload was malformed.") from exc
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail=f"That {what} is too large.")
    return data


@router.post("/sources/{source_id}/ingest", response_model=RegisterSourceResponse, dependencies=[Depends(require_iptv_permission)])
async def ingest_source(
    source_id: str,
    req: IngestRequest,
    user_sub: str = Depends(get_user_sub),
) -> RegisterSourceResponse:
    """Ingest a catalog the user's OWN home-network device (TV/phone app) fetched.

    For Cloudflare/geo-blocked panels (``access="client"``) our datacenter can't
    reach the provider — only the user's device on their home network can. It
    fetches the raw M3U (+ optional gzipped XMLTV), base64s them, and POSTs them
    here; we parse + EPG-match + cache them with the SAME pipeline as a server
    refresh, so guide quality is identical. Owner-only; the provider password
    (embedded in Xtream stream URLs) is scrubbed out before anything is cached."""
    meta = await get_source_meta(source_id)
    if not meta or str(meta.get("ownerUserId") or "") != user_sub:
        raise HTTPException(status_code=404, detail="Source not registered")

    m3u_body = _decode_capped(req.m3u_b64, _INGEST_M3U_MAX, "channel list")
    if not m3u_body.strip():
        raise HTTPException(status_code=422, detail="The channel list was empty.")
    xml_body = (
        _decode_capped(req.xmltv_b64, _INGEST_XMLTV_MAX, "guide")
        if req.xmltv_b64 else None
    )

    source_kind = str(meta.get("kind") or "m3u")
    scrub_secret: str | None = None
    if source_kind == "xtream":
        creds = await get_creds(user_sub, source_id)
        scrub_secret = creds.password if creds else None
    stored_m3u = str(meta.get("m3uUrl") or "")
    stored_xmltv = str(meta.get("xmltvUrl")) if meta.get("xmltvUrl") else None

    result = await ingest_catalog(
        source_id,
        user_id=user_sub,
        m3u_body=m3u_body,
        xml_body=xml_body,
        stored_m3u=stored_m3u,
        stored_xmltv=stored_xmltv,
        source_kind=source_kind,
        scrub_secret=scrub_secret,
    )
    return RegisterSourceResponse(
        source_id=source_id,
        channel_count=result.channel_count,
        programme_count=result.programme_count,
        epg_match_rate=result.epg_match_rate,
        skipped=result.skipped,
        access=result.access,
    )


class ProviderUrlsResponse(BaseModel):
    m3u_url: str
    xmltv_url: str | None = None


@router.get("/sources/{source_id}/provider-urls", response_model=ProviderUrlsResponse, dependencies=[Depends(require_iptv_permission)])
async def provider_urls(
    source_id: str,
    user_sub: str = Depends(get_user_sub),
) -> ProviderUrlsResponse:
    """Credentialed provider URLs for a source the OWNER's home-network device
    (TV/phone app) must fetch itself — i.e. a Cloudflare/geo-blocked `client`
    source our datacenter can't reach. For Xtream we re-derive the get.php +
    xmltv.php URLs from the KMS-encrypted creds (so the password leaves the
    server only to the authenticated owner's own device, over TLS, to reach
    THEIR own subscription); for a BYO M3U the stored URL is already the real
    one. Owner-only."""
    meta = await get_source_meta(source_id)
    if not meta or str(meta.get("ownerUserId") or "") != user_sub:
        raise HTTPException(status_code=404, detail="Source not registered")
    if str(meta.get("kind") or "m3u") == "xtream":
        creds = await get_creds(user_sub, source_id)
        if not creds:
            raise HTTPException(
                status_code=422,
                detail="This provider needs to be reconnected — please sign in again.",
            )
        return ProviderUrlsResponse(
            m3u_url=derive_m3u_url(creds),
            xmltv_url=derive_xmltv_url(creds),
        )
    m3u = str(meta.get("m3uUrl") or "")
    xmltv = str(meta.get("xmltvUrl")) if meta.get("xmltvUrl") else None
    return ProviderUrlsResponse(m3u_url=m3u, xmltv_url=xmltv)


# --- Movies + Series (VOD) ----------------------------------------------------
# Browsing the catalog uses player_api (no streaming-slot cost); playback builds
# a credentialed direct URL server-side and returns it wrapped in the ENCRYPTED
# proxy so the password never reaches the browser.

class VodCategory(BaseModel):
    category_id: str
    name: str


class VodVersion(BaseModel):
    """One playable version of a deduped title (e.g. Subtitled / Dubbed / 4K)."""
    play_id: str
    ext: str | None = None
    label: str = ""  # "" when indistinguishable (a plain fallback copy)


class VodItem(BaseModel):
    id: str
    name: str
    icon: str | None = None
    category_id: str | None = None
    ext: str | None = None
    kind: str  # "movie" | "series"
    # Provider-supplied TMDB id when present — a free exact enrichment seed.
    tmdb_id: int | None = None
    # SafeSearch: this item's category is adult — the client blurs it until
    # focused and search hides it unless the query is explicitly adult.
    is_adult: bool = False
    # Provider "added" epoch → the grid browse's "Recently added" sort. May be None.
    added: int | None = None
    # Duplicate provider entries of the SAME work, collapsed into one card. Each
    # is a selectable version (chooser when ≥2 distinct labels) + a playback
    # fallback. Empty when there's no duplicate.
    versions: list[VodVersion] = []


class SeriesEpisode(BaseModel):
    episode_id: str
    title: str
    season: int
    episode: int
    ext: str | None = None


class SeriesDetailResponse(BaseModel):
    series_id: str
    name: str
    plot: str | None = None
    cover: str | None = None
    tmdb_id: int | None = None
    seasons: dict[str, list[SeriesEpisode]]


# Browse returns the WHOLE list (per-category OR the flat list of a source with no
# categories) so EVERY title is reachable by navigating — no structural assumption about how
# a provider groups content. _VOD_CATEGORY_CAP is a MEMORY-SAFETY ceiling only (protect the
# weak TV from a pathological single grouping), set far above any real categorization — it is
# NOT tuned to any source. SEARCH stays a small preview (you don't scroll 5k search hits).
_VOD_SEARCH_CAP = 300
_VOD_CATEGORY_CAP = 5000


async def _require_xtream_creds(user_sub: str, source_id: str) -> XtreamCreds:
    meta = await get_source_meta(source_id)
    if not meta or str(meta.get("kind") or "m3u") != "xtream":
        raise HTTPException(status_code=404, detail="No provider connected for movies here.")
    creds = await get_creds(user_sub, source_id)
    if not creds:
        raise HTTPException(
            status_code=422,
            detail="This provider needs to be reconnected — please sign in again.",
        )
    return creds


async def _rank_vod_categories(
    creds: XtreamCreds, cats: list[dict], *, is_series: bool, user_sub: str, source_id: str,
) -> list[dict]:
    """Reorder categories so ones with POOR TMDB coverage (no posters/details —
    typically niche/uncatalogued packs like vertical short-dramas) sort toward the
    END instead of the default (first) landing spot the browse page opens on.

    Provider- and language-AGNOSTIC: the signal is purely "what fraction of this
    category's items resolved a tmdb_id" (provider-supplied, or resolved via our
    own owned-catalog join) — never a category NAME/id, so it works identically for
    any source/locale, and a genuinely well-catalogued niche category isn't punished
    just because it's small. One full flat list fetch (already 6h-cached — see
    xtream.py) + an in-memory groupby; no extra per-category round-trip. Best-effort:
    any failure returns the categories in the provider's original order."""
    if not cats:
        return cats
    try:
        raw = await (fetch_series(creds, None) if is_series else fetch_vod_streams(creds, None))
        items = parse_vod_items(raw, is_series)
        if not items:
            return cats
        owned = await catalog_store.list_owned(user_sub)
        by_play = {o["play_id"]: o for o in owned if o["source_id"] == source_id and o["play_id"]}
        totals: dict[str, int] = {}
        resolved: dict[str, int] = {}
        for it in items:
            cid = it.get("category_id")
            if not cid:
                continue
            totals[cid] = totals.get(cid, 0) + 1
            h = by_play.get(it["id"])
            if it.get("tmdb_id") or (h and h.get("tmdb_id")):
                resolved[cid] = resolved.get(cid, 0) + 1

        def score(c: dict) -> float:
            total = totals.get(c["category_id"], 0)
            # No signal yet (empty, or provider-side category_id mismatch) — neutral,
            # neither rewarded nor punished, so it settles in the untouched middle.
            return resolved.get(c["category_id"], 0) / total if total else 0.5

        return sorted(cats, key=lambda c: -score(c))  # stable: ties keep provider order
    except Exception:
        log.warning("vod_category_ranking_failed", source_id=source_id[:12], exc_info=True)
        return cats


@router.get("/sources/{source_id}/vod/categories", response_model=list[VodCategory], dependencies=[Depends(require_iptv_permission)])
async def vod_categories(
    source_id: str,
    content: str = "movie",
    user_sub: str = Depends(get_user_sub),
) -> list[VodCategory]:
    creds = await _require_xtream_creds(user_sub, source_id)
    is_series = content == "series"
    raw = (
        await fetch_series_categories(creds)
        if is_series
        else await fetch_vod_categories(creds)
    )
    cats = parse_vod_categories(raw)
    cats = await _rank_vod_categories(
        creds, cats, is_series=is_series, user_sub=user_sub, source_id=source_id)
    return [VodCategory(**c) for c in cats]


@router.get("/sources/{source_id}/vod/streams", response_model=list[VodItem], dependencies=[Depends(require_iptv_permission)])
async def vod_streams(
    source_id: str,
    content: str = "movie",
    category_id: str | None = None,
    q: str | None = None,
    include_adult: bool = False,
    user_sub: str = Depends(get_user_sub),
) -> list[VodItem]:
    creds = await _require_xtream_creds(user_sub, source_id)
    is_series = content == "series"
    raw = (
        await fetch_series(creds, category_id)
        if is_series
        else await fetch_vod_streams(creds, category_id)
    )
    needle = fold_text((q or "").strip())
    items = parse_vod_items(raw, is_series)
    if needle:
        # Accent-insensitive (fold both sides) so "caze"/"coracao" match
        # "Cazé"/"Coração" — the on-screen keyboard has no accent keys.
        items = [it for it in items if needle in fold_text(it["name"])]

    # SafeSearch: tag each item's category as adult (for the client's blur), and
    # on SEARCH exclude adult unless the caller explicitly asked (include_adult,
    # derived from an explicit query). Deliberate category browse keeps adult
    # visible (blurred) — only passive discovery (search) is filtered.
    adult_cat_ids = await _adult_category_ids(creds, is_series)
    for it in items:
        it["is_adult"] = it.get("category_id") in adult_cat_ids
    if needle and not include_adult:
        items = [it for it in items if not it["is_adult"]]

    # Collapse provider duplicates ("2067", "2067 LEG", "2067 4K") into ONE card
    # carrying selectable versions — BEFORE the browse cap, so the cap counts
    # distinct titles, not copies.
    items = dedupe_vod_items(items)
    # BROWSE (a category, or the flat list of a no-category source) → return it WHOLE so
    # nothing is stranded, regardless of the source's structure. SEARCH → a small preview.
    cap = _VOD_SEARCH_CAP if needle else _VOD_CATEGORY_CAP
    items = items[:cap]
    await _hydrate_vod_identity(user_sub, source_id, items, media_type="tv" if is_series else "movie")
    return [VodItem(**it) for it in items]


async def _adult_category_ids(creds, is_series: bool) -> set[str]:
    """The set of category_ids denoting adult content (SafeSearch). Uses the AI genre
    classifier (`classify_groups`: Nova-Micro, understands category names in ANY language —
    Korean/Hindi/Arabic included — with the keyword list only as a fallback; cached globally
    so it's ~free after the first source sees a category). Best-effort — an error just tags
    nothing adult (fail-open to visible; the client blur still won't apply)."""
    try:
        raw = (
            await fetch_series_categories(creds)
            if is_series
            else await fetch_vod_categories(creds)
        )
        cats = parse_vod_categories(raw)
        # ⚠️ DELIBERADAMENTE **NÃO** `cache_only=True` AQUI, embora este seja um
        # caminho de leitura e a regra geral deste trabalho seja tirar o LLM
        # dele. Medido antes de decidir:
        #
        # Este veredicto não é só uma etiqueta — ele decide o BLUR do cliente E
        # remove conteúdo adulto da BUSCA (`if needle and not include_adult`
        # logo abaixo). Um miss de cache não devolve "não sei": devolve
        # `is_adult=False`, e uma categoria adulta recém-criada pelo provedor
        # apareceria sem blur numa busca passiva.
        #
        # O ganho seria pequeno — as categorias de um provedor são estáveis e
        # já classificadas no ingest, então o miss é raro — e o custo do miss é
        # do tipo que não se percebe até acontecer com alguém. Um caminho de
        # leitura barato não vale afrouxar uma proteção de conteúdo.
        #
        # (O `except` abaixo já falha aberto pelo mesmo motivo estrutural, e é
        # uma fraqueza conhecida; a diferença é que ali o alternativo seria
        # derrubar a listagem inteira.)
        verdicts = await classify_groups([c["name"] for c in cats if c.get("name")])
        return {
            c["category_id"]
            for c in cats
            if c.get("category_id") and verdicts.get(c.get("name") or "", ("", False))[1]
        }
    except Exception:
        return set()


async def _hydrate_vod_identity(user_sub: str, source_id: str, items: list[dict], *, media_type: str) -> None:
    """Attach the RESOLVED tmdb_id + TMDB poster to listing items by joining the
    user's owned-catalog index (keyed by tmdb_id, carrying the provider play_id).

    This is what makes cards "IMDB-style" and opens them straight into full
    enrichment — for ANY provider, even ones (like many panels) that ship no
    tmdb_id in the bulk listing and use messy localized titles: the background
    indexer already resolved each title to TMDB, so we just re-attach it here.
    ``media_type`` is the whole list's TMDB axis ("movie"/"tv", from the caller's
    `content` — a browse call is always ALL-movies or ALL-series) — required so a
    poster join can't cross-hit a same-numbered title of the OTHER media type (see
    enrichment/store.py's module docstring). Best-effort: a join failure leaves
    the provider's own name/icon untouched."""
    if not items:
        return
    try:
        owned = await catalog_store.list_owned(user_sub)
        by_play = {o["play_id"]: o for o in owned if o["source_id"] == source_id and o["play_id"]}
        if not by_play:
            return
        for it in items:
            h = by_play.get(str(it.get("id") or ""))
            if h and not it.get("tmdb_id"):
                it["tmdb_id"] = h["tmdb_id"]
        # Upgrade provider icons to TMDB posters where we have the title meta.
        tids = {int(it["tmdb_id"]) for it in items if it.get("tmdb_id")}
        if tids:
            metas = await get_items([(store.title_pk(t, media_type), "META") for t in tids])
            for it in items:
                t = it.get("tmdb_id")
                if not t:
                    continue
                poster = str((metas.get((store.title_pk(t, media_type), "META")) or {}).get("poster") or "")
                if poster:
                    it["icon"] = poster
    except Exception:
        log.warning("vod_identity_hydration_failed", source_id=source_id[:12], exc_info=True)


@router.get("/sources/{source_id}/series/{series_id}", response_model=SeriesDetailResponse, dependencies=[Depends(require_iptv_permission)])
async def series_detail(
    source_id: str,
    series_id: str,
    user_sub: str = Depends(get_user_sub),
) -> SeriesDetailResponse:
    creds = await _require_xtream_creds(user_sub, source_id)
    info = await fetch_series_info(creds, series_id)
    parsed = parse_series_detail(series_id, info)
    return SeriesDetailResponse(
        series_id=parsed["series_id"],
        name=parsed["name"],
        plot=parsed["plot"],
        cover=parsed["cover"],
        tmdb_id=parsed.get("tmdb_id"),
        seasons={s: [SeriesEpisode(**ep) for ep in eps] for s, eps in parsed["seasons"].items()},
    )


class VodInfoResponse(BaseModel):
    """Provider-supplied metadata for one movie (get_vod_info). The ``tmdb_id``,
    when present, is a free exact seed for enrichment; the rest is a graceful
    fallback when TMDB has no match."""
    stream_id: str
    name: str | None = None
    tmdb_id: int | None = None
    plot: str | None = None
    cast: str | None = None
    director: str | None = None
    genre: str | None = None
    year: str | None = None
    rating: str | None = None
    backdrop: str | None = None
    icon: str | None = None
    trailer: str | None = None
    ext: str | None = None


@router.get("/sources/{source_id}/vod/{stream_id}", response_model=VodInfoResponse, dependencies=[Depends(require_iptv_permission)])
async def vod_info(
    source_id: str,
    stream_id: str,
    user_sub: str = Depends(get_user_sub),
) -> VodInfoResponse:
    """Rich provider metadata for one movie — primarily to surface the provider's
    tmdb_id as a Tier-0 enrichment seed (exact match, no AI). Best-effort."""
    creds = await _require_xtream_creds(user_sub, source_id)
    info = await fetch_vod_info(creds, stream_id)
    return VodInfoResponse(**parse_vod_info(stream_id, info))


class VodPlayRequest(BaseModel):
    content: str = Field("movie", pattern="^(movie|series)$")
    stream_id: str | None = None
    episode_id: str | None = None
    ext: str | None = Field(default=None, max_length=8)
    title: str | None = Field(default=None, max_length=200)
    icon: str | None = Field(default=None, max_length=2048)
    # Other versions of the SAME movie (subtitled/dubbed/quality copies) — played
    # as fallbacks if the chosen one fails. "Duplication = recovery."
    alt_ids: list[str] = Field(default_factory=list)
    # The paired TV (native AVPlay) plays the credentialed URL DIRECTLY — no relay
    # hop, no Lambda timeout (a movie plays start→finish), no 2 MB/s cap. The
    # encrypted proxy is returned as the seamless failover. The PWA omits this.
    direct: bool = False


class VodPlayResponse(BaseModel):
    envelope: dict[str, Any]


@router.post("/sources/{source_id}/vod/play", response_model=VodPlayResponse, dependencies=[Depends(require_iptv_permission)])
async def vod_play(
    source_id: str,
    req: VodPlayRequest,
    user_sub: str = Depends(get_user_sub),
) -> VodPlayResponse:
    """Build the credentialed direct URL server-side, wrap it in the ENCRYPTED
    proxy (password opaque to the browser), and return a playable envelope."""
    creds = await _require_xtream_creds(user_sub, source_id)
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    if req.content == "series":
        if not req.episode_id:
            raise HTTPException(status_code=400, detail="episode_id required")
        real = build_series_play_url(creds, req.episode_id, req.ext or "mp4")
        item_id = f"xvod-series-{source_id}-{req.episode_id}"
        kind = "tv"
    else:
        if not req.stream_id:
            raise HTTPException(status_code=400, detail="stream_id required")
        real = build_vod_play_url(creds, req.stream_id, req.ext or "mp4")
        item_id = f"xvod-movie-{source_id}-{req.stream_id}"
        kind = "movie"
    proxied = proxied_channel_url(real, secure=True)
    if not proxied:
        raise HTTPException(status_code=503, detail="Playback isn't available right now.")
    # Build fallback URLs from the movie's OTHER versions (same work, different
    # subtitled/dubbed/quality copy) so a dead/stalled stream rolls to the next.
    alt_urls: list[str] = []
    if req.content == "movie":
        for aid in req.alt_ids[:5]:
            if not aid or aid == req.stream_id:
                continue
            ap = proxied_channel_url(build_vod_play_url(creds, aid, req.ext or "mp4"), secure=True)
            if ap and ap != proxied:
                alt_urls.append(ap)
    env = MediaEnvelope(
        id=item_id,
        kind=kind,
        adapter="direct",
        title=req.title or "Video",
        subtitle="Your library",
        artwork=req.icon,
        src=(real if req.direct else proxied),
        durationSeconds=None,
        isLive=False,
        provider=ProviderRef(id="iptv", label="Your library", logo=req.icon, origin="user"),
        reason="From your provider",
    )
    env_dict = env.model_dump()
    if req.direct:
        env_dict["proxiedUrl"] = proxied  # seamless failover if direct can't reach
    if alt_urls:
        env_dict["altUrls"] = alt_urls
    return VodPlayResponse(envelope=env_dict)


class TimeshiftPlayRequest(BaseModel):
    stream_id: str = Field(..., max_length=64)
    start_epoch: int = Field(..., ge=0)         # programme start (UTC seconds)
    duration_min: int = Field(..., ge=1, le=720)  # programme length in minutes (cap 12h)
    title: str | None = Field(default=None, max_length=300)
    icon: str | None = Field(default=None, max_length=2048)
    direct: bool = False                         # paired TV plays the credentialed URL directly


@router.post("/sources/{source_id}/play-timeshift", response_model=VodPlayResponse, dependencies=[Depends(require_iptv_permission)])
async def play_timeshift(
    source_id: str,
    req: TimeshiftPlayRequest,
    user_sub: str = Depends(get_user_sub),
) -> VodPlayResponse:
    """Catch-up / replay: build a credentialed timeshift URL for a PAST programme
    and return a seekable (VOD-like) envelope. Xtream only — the encrypted proxy is
    the failover; the paired TV plays direct."""
    creds = await _require_xtream_creds(user_sub, source_id)
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
    from hearqa_ai.iptv.xtream import build_timeshift_url

    real = build_timeshift_url(creds, req.stream_id, req.start_epoch, req.duration_min)
    proxied = proxied_channel_url(real, secure=True)
    if not proxied:
        raise HTTPException(status_code=503, detail="Catch-up isn't available right now.")
    env = MediaEnvelope(
        id=f"xts-{source_id}-{req.stream_id}-{req.start_epoch}",
        kind="movie",
        adapter="direct",
        title=req.title or "Catch-up",
        subtitle="Catch-up",
        artwork=req.icon,
        src=(real if req.direct else proxied),
        durationSeconds=req.duration_min * 60,
        isLive=False,
        provider=ProviderRef(id="iptv", label="Catch-up", logo=req.icon, origin="user"),
        reason="Catch-up TV",
    )
    env_dict = env.model_dump()
    if req.direct:
        env_dict["proxiedUrl"] = proxied
    return VodPlayResponse(envelope=env_dict)


# --- Stalker live resolve-on-play --------------------------------------------
# A Stalker channel's stored url is a raw `cmd`; the real, short-lived stream URL is
# minted by create_link AT PLAY TIME (iptv/stalker_session.resolve_cmd handles the
# cached portal session + token-expiry retry, shared with tune.py).

class ResolveLiveRequest(BaseModel):
    cmd: str = Field(..., max_length=2048)
    alt_cmds: list[str] = Field(default_factory=list, max_length=8)
    title: str | None = Field(default=None, max_length=300)
    icon: str | None = Field(default=None, max_length=2048)
    direct: bool = False  # paired TV plays the resolved URL directly; PWA gets the proxy


@router.post("/sources/{source_id}/resolve-live", response_model=VodPlayResponse, dependencies=[Depends(require_iptv_permission)])
async def resolve_live(
    source_id: str,
    req: ResolveLiveRequest,
    user_sub: str = Depends(get_user_sub),
) -> VodPlayResponse:
    """Resolve a Stalker channel's ephemeral `cmd` → a real, short-lived stream URL
    AT PLAY TIME (the portal's create_link model) and return a playable envelope —
    mirrors play_timeshift. The TV/PWA calls this just before playing a stalker
    channel; Xtream/M3U never need it (their URLs are stable)."""
    meta = await get_source_meta(source_id)
    if not meta or str(meta.get("kind") or "") != "stalker":
        raise HTTPException(status_code=400, detail="Not a portal source.")
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
    from hearqa_ai.iptv.stalker_session import resolve_cmd

    country = str(meta.get("country") or "") or None
    try:
        real = await resolve_cmd(user_sub, source_id, req.cmd, country=country)
    except StalkerError as exc:
        raise HTTPException(status_code=502, detail="The portal didn't return a playable link. Try again.") from exc
    if real is None:
        raise HTTPException(
            status_code=422,
            detail="This portal needs to be reconnected — please add it again.",
        )
    proxied = proxied_channel_url(real, secure=True)
    if not proxied and not req.direct:
        raise HTTPException(status_code=503, detail="Playback isn't available right now.")
    # Resolve alt cmds (best-effort) for the player's fallback chain.
    alt_urls: list[str] = []
    for ac in req.alt_cmds[:5]:
        if not ac or ac == req.cmd:
            continue
        try:
            ar = await resolve_cmd(user_sub, source_id, ac, country=country)
        except StalkerError:
            continue
        if not ar:
            continue
        ap = ar if req.direct else proxied_channel_url(ar, secure=True)
        if ap and ap not in alt_urls:
            alt_urls.append(ap)
    is_dash = real.split("?", 1)[0].lower().endswith(".mpd")
    env = MediaEnvelope(
        id=f"stk-{source_id}-{hashlib.sha256(req.cmd.encode()).hexdigest()[:10]}",
        kind="live_tv",
        adapter="dash" if is_dash else "hls",
        title=req.title or "Channel",
        subtitle="Live TV",
        artwork=req.icon,
        src=(real if req.direct else (proxied or "")),
        durationSeconds=None,
        isLive=True,
        provider=ProviderRef(id="iptv", label="Your IPTV", logo=req.icon, origin="user"),
        reason="Live TV",
    )
    env_dict = env.model_dump()
    if req.direct and proxied:
        env_dict["proxiedUrl"] = proxied
    if alt_urls:
        env_dict["altUrls"] = alt_urls
    return VodPlayResponse(envelope=env_dict)


# --- Watch signal + recommendations (phone-remote, opt-in) --------------------
# The client only POSTs watch events when the user enabled personalization, so
# recording here IS the opt-in. Recommendations are owned-only (you can always
# play what's recommended) and phone-only — the TV keeps /v1/catalog/rails.

class WatchEventRequest(BaseModel):
    kind: str = Field(..., pattern="^(movie|series|channel)$")
    tmdb_id: int | None = None
    content_id: str | None = Field(default=None, max_length=256)  # channelId (live)
    source_id: str | None = Field(default=None, max_length=64)
    play_id: str | None = Field(default=None, max_length=128)     # streamId/episodeId (vod)
    ext: str | None = Field(default=None, max_length=8)
    name: str = Field(default="", max_length=300)
    poster: str | None = Field(default=None, max_length=2048)
    position_ms: int | None = Field(default=None, ge=0)
    duration_ms: int | None = Field(default=None, ge=0)
    completed: bool = False


class PersonalizationRequest(BaseModel):
    enabled: bool


@router.get("/personalization", dependencies=[Depends(require_iptv_permission)])
async def get_personalization(user_sub: str = Depends(get_user_sub)) -> dict:
    """Whether personalized recommendations (watch logging) are enabled."""
    return {"enabled": await watch_store.get_optin(user_sub)}


@router.put("/personalization", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def set_personalization(
    req: PersonalizationRequest,
    user_sub: str = Depends(get_user_sub),
) -> None:
    """Toggle personalization. Server-side so the TV + engine honour one flag."""
    await watch_store.set_optin(user_sub, req.enabled)


@router.post("/watch", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def record_watch(
    req: WatchEventRequest,
    user_sub: str = Depends(get_user_sub),
) -> None:
    """Log a watch event (TV or phone). Gated on the server-side opt-in so the TV
    (which can't see the phone's localStorage) is respected too. Best-effort;
    never blocks playback."""
    if not await watch_store.get_optin(user_sub):
        return  # personalization off → don't record
    await watch_store.record_event(
        user_sub, kind=req.kind, tmdb_id=req.tmdb_id, content_id=req.content_id,
        source_id=req.source_id, play_id=req.play_id, ext=req.ext,
        name=req.name, poster=req.poster, position_ms=req.position_ms,
        duration_ms=req.duration_ms, completed=req.completed,
    )


@router.get("/recommend", dependencies=[Depends(require_iptv_permission)])
async def recommend(
    source_id: str | None = None,
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """Owned-only recommendation rails for the phone remote. Each item is castable
    (channel → play_channel; movie/series → vod/play → play_envelope)."""
    return await build_recommendations(user_sub, source_id)


@router.post("/sources/{source_id}/index", dependencies=[Depends(require_iptv_permission)])
async def index_catalog(
    source_id: str,
    region: str | None = None,
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """Run one owned-catalog indexing chunk — DECOUPLED from the heavy live
    refresh (it only needs the provider's VOD API, not the 40 MB live playlist).
    Resumable: call repeatedly until {done: true}. Drives the recommendation
    rails. The cron + connect call it too.

    ``region`` (ISO-2) overrides + BACKFILLS the source's country (the TMDB-search
    language) — used to fix a source registered before localized matching, or to
    correct a mis-detected region."""
    from hearqa_ai.iptv.catalog_index import index_catalog_chunk
    creds = await _require_xtream_creds(user_sub, source_id)
    if region:
        # A region override means "re-evaluate the catalog in this language" —
        # backfill the country AND reset the cursor so titles already passed in
        # the wrong language get re-resolved (the resolver cache version bump
        # already cleared their stale negatives).
        await set_source_country(source_id, region)
        await catalog_store.put_status(user_sub, source_id, {"cursor": 0})
    result = await index_catalog_chunk(
        user_sub, source_id, creds, budget=400, deadline_seconds=40.0, region=region,
    )
    # Invalidate the cached rails so the next /recommend reflects the new index.
    await watch_store.clear_cached_recs(user_sub)
    return result


# --- Favorites ----------------------------------------------------------------

class FavoriteRequest(BaseModel):
    source_id: str = Field(..., max_length=64)
    channel_id: str = Field(..., max_length=256)
    name: str = Field("", max_length=200)
    logo: str | None = Field(default=None, max_length=2048)


class FavoriteRow(BaseModel):
    source_id: str
    channel_id: str
    name: str
    logo: str | None = None


class FavoritesResponse(BaseModel):
    favorites: list[FavoriteRow]


@router.get("/favorites", response_model=FavoritesResponse, dependencies=[Depends(require_iptv_permission)])
async def get_favorites(user_sub: str = Depends(get_user_sub)) -> FavoritesResponse:
    rows = await list_favorites(user_sub)
    return FavoritesResponse(favorites=[
        FavoriteRow(
            source_id=str(r.get("sourceId") or ""),
            channel_id=str(r.get("channelId") or ""),
            name=str(r.get("name") or ""),
            logo=r.get("logo"),
        )
        for r in rows
    ])


@router.post("/favorites", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def post_favorite(
    req: FavoriteRequest, user_sub: str = Depends(get_user_sub),
) -> None:
    await add_favorite(
        user_sub, req.source_id, req.channel_id, name=req.name, logo=req.logo,
    )


@router.delete("/favorites", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def delete_favorite(
    source_id: str, channel_id: str, user_sub: str = Depends(get_user_sub),
) -> None:
    await remove_favorite(user_sub, source_id, channel_id)


# --- Live-event reminders -----------------------------------------------------

class ReminderRequest(BaseModel):
    source_id: str = Field(..., max_length=64)
    channel_id: str = Field(..., max_length=256)
    stream_id: str | None = Field(default=None, max_length=64)
    title: str = Field("", max_length=300)
    start_epoch: int = Field(..., ge=0)
    stop_epoch: int = Field(..., ge=0)
    logo: str | None = Field(default=None, max_length=2048)


class ReminderRow(BaseModel):
    source_id: str
    channel_id: str
    stream_id: str | None = None
    title: str
    start_epoch: int
    stop_epoch: int
    logo: str | None = None


class RemindersResponse(BaseModel):
    reminders: list[ReminderRow]


@router.get("/reminders", response_model=RemindersResponse, dependencies=[Depends(require_iptv_permission)])
async def get_reminders(user_sub: str = Depends(get_user_sub)) -> RemindersResponse:
    rows = await list_reminders(user_sub)
    return RemindersResponse(reminders=[
        ReminderRow(
            source_id=str(r.get("sourceId") or ""), channel_id=str(r.get("channelId") or ""),
            stream_id=(str(r.get("streamId")) or None), title=str(r.get("title") or ""),
            start_epoch=int(r.get("startEpoch") or 0), stop_epoch=int(r.get("stopEpoch") or 0),
            logo=r.get("logo") or None,
        )
        for r in rows
    ])


@router.post("/reminders", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def post_reminder(req: ReminderRequest, user_sub: str = Depends(get_user_sub)) -> None:
    await add_reminder(
        user_sub, source_id=req.source_id, channel_id=req.channel_id, stream_id=req.stream_id,
        title=req.title, start_epoch=req.start_epoch, stop_epoch=req.stop_epoch, logo=req.logo,
    )


@router.delete("/reminders", status_code=204, dependencies=[Depends(require_iptv_permission)])
async def delete_reminder(
    channel_id: str, start_epoch: int, user_sub: str = Depends(get_user_sub),
) -> None:
    await remove_reminder(user_sub, start_epoch, channel_id)


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _jsonable(value: Any) -> Any:
    """Recursively convert DynamoDB `Decimal`s (and nested dict/list) to plain int/
    float so a stored snapshot serializes cleanly through Pydantic/JSON. Ints stay
    ints; everything else passes through untouched."""
    from decimal import Decimal
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value
