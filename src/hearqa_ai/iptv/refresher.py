"""IPTV source refresher.

Fetches an M3U + optional XMLTV, parses both, writes to DynamoDB.
Idempotent — hashes the body and skips parse on no-change. Designed to
be invoked:
  - On-demand via POST /v1/iptv/sources/{id}/refresh
  - From EventBridge cron (6h for M3U, 24h for XMLTV) — wiring lands in
    terraform; this module is the worker either way.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import zlib
from dataclasses import dataclass
from io import BytesIO

from hearqa_ai.iptv import egress
from hearqa_ai.iptv.cache import (
    get_source_meta,
    prune_stale_channels,
    set_import_progress,
    upsert_source_meta,
    write_channels,
    write_programmes,
)
from hearqa_ai.iptv.charset import decode_feed, xml_to_utf8
from hearqa_ai.iptv.epg_llm_match import llm_match
from hearqa_ai.iptv.epg_match import EpgIndex
from hearqa_ai.iptv.m3u_parser import merge_variants, parse_m3u
from hearqa_ai.iptv.xmltv_parser import (
    XmltvProgramme,
    iter_channels,
    iter_programmes,
)
from hearqa_ai.iptv.xtream import PASSWORD_MASK
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Cap the M3U body. A paid Xtream "m3u_plus" playlist bundles the full VOD +
# series catalog as entries, so real providers run large (40 MB+ seen in the
# wild) — far past iptv-org's ~3 MB. Cap generously so legitimate provider
# playlists load; the MAX_CHANNELS write-cap below still bounds the work.
M3U_MAX_BYTES = 80 * 1024 * 1024
# XMLTV files run much larger. 250 MB is the Lambda /tmp limit; we
# stream, never load whole.
XMLTV_MAX_BYTES = 250 * 1024 * 1024
# Hard cap on channels written synchronously so a pathological aggregate
# playlist can't push registration past the API gateway timeout.
MAX_CHANNELS = 10_000
# EPG LLM long-tail matcher (Phase 3): only fires when the deterministic tiers
# (exact/norm/fuzzy) leave a real gap, so it stays cheap + rare. Gated AND the
# refresh body-hash skip already prevents re-runs on unchanged sources.
EPG_LLM_MATCH_ENABLED = True
EPG_LLM_COVERAGE_TARGET = 0.85   # below this → try the LLM tail
EPG_LLM_MIN_RESIDUAL = 3         # don't bother for a tiny gap


@dataclass
class RefreshResult:
    channel_count: int
    programme_count: int
    epg_match_rate: float | None
    skipped: bool
    body_hash: str
    # Capability: "server" (we fetched the catalog), "client" (panel edge-blocks
    # us → the home-network TV/phone app must fetch + ingest it), "error".
    access: str = egress.ACCESS_SERVER


async def refresh_source(
    source_id: str,
    *,
    user_id: str,
    m3u_url: str,
    xmltv_url: str | None,
    previous_hash: str | None = None,
    source_kind: str = "m3u",
    scrub_secret: str | None = None,
    country: str | None = None,
    has_vod: bool | None = None,
    has_series: bool | None = None,
) -> RefreshResult:
    """Fetch + parse + cache. Returns counts + match rate so the caller
    can surface diagnostics.

    ``source_kind``: "m3u" (BYO paste) or "xtream" (provider login); persisted
    on META so consumers can re-derive URLs / skip the liveness probe.
    ``scrub_secret``: when set (Xtream password), this exact substring is masked
    out of every stored URL (channel stream URLs + the META m3u/xmltv URLs) with
    ``xtream.PASSWORD_MASK`` so the password is never persisted at rest; consumers
    re-inject it from the KMS-encrypted creds at play time.
    ``country``: dica ISO-3166 alpha-2 da fonte, guardada com ela. Painéis
    atrás de Cloudflare / cerca geográfica bloqueiam o IP deste servidor; nesse
    caso a fonte vira `client` e o aparelho do usuário busca (``iptv/egress.py``).
    """
    log.info("iptv_refresh_start", source_id=source_id, kind=source_kind)
    # Never persist credentialed URLs at rest — mask the Xtream password. Computed
    # up front so the client-capability early-returns below can persist them too.
    stored_m3u = m3u_url.replace(scrub_secret, PASSWORD_MASK) if scrub_secret else m3u_url
    stored_xmltv = (
        xmltv_url.replace(scrub_secret, PASSWORD_MASK) if (scrub_secret and xmltv_url) else xmltv_url
    )

    # Fetch + classify the panel's reachability in one shot. With no proxy, an
    # edge block deterministically classifies as "client".
    m3u_body, access = await egress.fetch_classified(
        m3u_url, M3U_MAX_BYTES, timeout=30.0, country=country,
    )
    if m3u_body is None:
        if access == egress.ACCESS_CLIENT:
            # Cloudflare/geo-blocked panel — our datacenter can't fetch it, only
            # the user's home-network device can. NEVER clobber a catalog the
            # client already ingested; just ensure the source row exists + carries
            # access="client" so the TV/phone app knows to fetch + ingest.
            existing = await get_source_meta(source_id)
            if existing and int(existing.get("channelCount") or 0) > 0:
                log.info("iptv_refresh_client_skip", source_id=source_id)
                return RefreshResult(
                    channel_count=0, programme_count=0, epg_match_rate=None,
                    skipped=True, body_hash=str(existing.get("bodyHash") or ""),
                    access=egress.ACCESS_CLIENT,
                )
            await upsert_source_meta(
                source_id, user_id=user_id, m3u_url=stored_m3u, xmltv_url=stored_xmltv,
                last_refresh_at=int(time.time()), channel_count=0, programme_count=0,
                epg_match_rate=None, body_hash="", source_kind=source_kind,
                access=egress.ACCESS_CLIENT,
            )
            return RefreshResult(
                channel_count=0, programme_count=0, epg_match_rate=None,
                skipped=False, body_hash="", access=egress.ACCESS_CLIENT,
            )
        # access == "error" — a genuine failure (dead host / not a playlist).
        raise ValueError("could not load the channel list from that source")

    body_hash = hashlib.sha256(m3u_body).hexdigest()

    # Fetch the XMLTV guide UP FRONT — EPG freshness is keyed off the GUIDE, not the
    # channel list. Best-effort: a bad/offline guide must not fail the source
    # (channels still play, just without now/next). 20s (not 60s) so a slow/huge
    # XMLTV degrades to no-EPG instead of 504ing the request.
    xml_body: bytes | None = None
    if xmltv_url:
        try:
            xml_body = await egress.fetch_capped(
                xmltv_url, XMLTV_MAX_BYTES, timeout=20.0, country=country,
            )
        except Exception:
            log.warning("iptv_xmltv_fetch_failed", source_id=source_id, exc_info=True)
            xml_body = None
    xmltv_hash = hashlib.sha256(xml_body).hexdigest() if xml_body else ""

    # Skip the whole parse/cache ONLY when NOTHING changed — the channel body AND the
    # GUIDE are both byte-identical AND the genre schema is current. Keying EPG
    # freshness off the GUIDE hash (not the channel-body hash) is THE fix: a stable
    # M3U body must NOT freeze the guide — the guide turns over (new programmes) even
    # when the channel list doesn't, so EPG must re-match whenever the guide changes.
    if previous_hash and previous_hash == body_hash:
        from hearqa_ai.iptv.genre import GENRE_SCHEMA_VERSION
        existing = await get_source_meta(source_id)
        if (
            existing
            and int(existing.get("genreVersion") or 0) >= GENRE_SCHEMA_VERSION
            and str(existing.get("xmltvHash") or "") == xmltv_hash
        ):
            log.info("iptv_refresh_skipped", source_id=source_id, reason="m3u+guide-unchanged")
            return RefreshResult(
                channel_count=0, programme_count=0,
                epg_match_rate=None, skipped=True, body_hash=body_hash,
                access=access,
            )
        log.info("iptv_refresh_restamp", source_id=source_id, reason="guide-or-genre-changed")

    return await _parse_and_cache(
        source_id,
        user_id=user_id,
        m3u_body=m3u_body,
        xml_body=xml_body,
        has_xmltv=bool(xmltv_url),
        stored_m3u=stored_m3u,
        stored_xmltv=stored_xmltv,
        source_kind=source_kind,
        scrub_secret=scrub_secret,
        access=access,
        body_hash=body_hash,
        xmltv_hash=xmltv_hash,
        has_vod=has_vod,
        has_series=has_series,
    )


async def ingest_catalog(
    source_id: str,
    *,
    user_id: str,
    m3u_body: bytes,
    xml_body: bytes | None,
    stored_m3u: str,
    stored_xmltv: str | None,
    source_kind: str = "xtream",
    scrub_secret: str | None = None,
    access: str = egress.ACCESS_CLIENT,
) -> RefreshResult:
    """Parse + cache a catalog UPLOADED by a home-network client.

    For Cloudflare/geo-blocked panels (``access="client"``) our datacenter can't
    fetch the catalog — only the user's own TV/phone app on their home network
    can. It fetches the raw M3U (+ optional XMLTV) and POSTs the bytes here; we
    run the SAME parse → dedupe → EPG-match → cache pipeline as a server refresh,
    so the guide quality is identical regardless of who fetched it. The masked
    ``stored_*`` URLs (password scrubbed) come from the caller / source META.
    """
    body_hash = hashlib.sha256(m3u_body).hexdigest()
    return await _parse_and_cache(
        source_id,
        user_id=user_id,
        m3u_body=m3u_body,
        xml_body=xml_body,
        has_xmltv=xml_body is not None,
        stored_m3u=stored_m3u,
        stored_xmltv=stored_xmltv,
        source_kind=source_kind,
        scrub_secret=scrub_secret,
        access=access,
        body_hash=body_hash,
    )


async def refresh_xtream_live(
    source_id: str,
    *,
    user_id: str,
    creds,
    m3u_url: str,
    xmltv_url: str | None,
    scrub_secret: str | None,
    has_vod: bool | None = None,
    has_series: bool | None = None,
    country: str | None = None,
    output: str = "m3u8",
) -> RefreshResult:
    """Refresh an Xtream source's LIVE channels via the STRUCTURED player_api
    (``get_live_streams``) instead of the giant ``get.php?type=m3u_plus`` (which
    bundles the whole VOD catalog → tens of MB, slow, live+VOD mixed). This is
    fast (~100 KB), clean (live-only), and tvg-id = epg_channel_id so the guide
    matches ~100%. VOD/Series come from player_api separately (the owned index).
    """
    from hearqa_ai.iptv.xtream import (
        PASSWORD_MASK as _MASK,
    )
    from hearqa_ai.iptv.xtream import (
        build_live_channels,
        fetch_live_categories,
        fetch_live_streams,
    )
    log.info("iptv_refresh_xtream_live_start", source_id=source_id)
    # EM PARALELO: nenhuma alimenta a outra — `build_live_channels` consome as
    # duas — e ambas são um GET contra o mesmo painel. Serializadas, o usuário
    # que está cadastrando espera por nada.
    #
    # Medido contra um provedor real: 1038 ms sequencial contra 455 ms em
    # paralelo, com dados idênticos (55 categorias, 3.400 canais). O argumento é
    # a FORMA — duas chamadas independentes em série — e não o número, que varia
    # com a latência de cada provedor.
    #
    # `asyncio.gather` propaga a primeira exceção, então os `except` que já
    # envolvem esta função pegam exatamente como antes.
    cats, streams = await asyncio.gather(
        fetch_live_categories(creds, country=country),
        fetch_live_streams(creds, country=country),
    )
    channels = build_live_channels(streams, cats, creds, output=output)
    if not channels:
        # No live streams returned (empty/blocked) — surface as a load failure so
        # the caller shows a clean retryable message, not a 0-channel source.
        raise ValueError("xtream live stream list was empty")
    # AUTO-HEAL: guard against a TRANSIENT partial fetch clobbering a good catalog.
    # If a source that had hundreds of channels suddenly returns <40% of them, treat
    # it as a suspect fetch — raise so the existing rows are KEPT (lastRefreshAt not
    # advanced) and the next sweep retries. A genuine provider cut keeps failing →
    # visible in logs for a human glance, rather than silently wiping the library.
    _prev = await get_source_meta(source_id)
    _prev_count = int(_prev.get("channelCount") or 0) if _prev else 0
    if _prev_count > 200 and len(channels) < _prev_count * 0.4:
        raise ValueError(
            f"suspect partial fetch ({len(channels)} vs {_prev_count}); keeping existing channels"
        )
    body_hash = hashlib.sha256(
        json.dumps(sorted(c.url for c in channels)).encode("utf-8")
    ).hexdigest()
    stored_m3u = m3u_url.replace(scrub_secret, _MASK) if scrub_secret else m3u_url
    stored_xmltv = (
        xmltv_url.replace(scrub_secret, _MASK) if (scrub_secret and xmltv_url) else xmltv_url
    )
    # EPG (best-effort) — same xmltv.php the M3U path uses.
    xml_body: bytes | None = None
    if xmltv_url:
        try:
            xml_body = await egress.fetch_capped(
                xmltv_url, XMLTV_MAX_BYTES, timeout=20.0, country=country,
            )
        except Exception:
            log.warning("iptv_xtream_live_xmltv_failed", source_id=source_id, exc_info=True)
            xml_body = None
    xmltv_hash = hashlib.sha256(xml_body).hexdigest() if xml_body else ""
    return await _cache_channels(
        source_id, user_id=user_id, channels=channels, xml_body=xml_body,
        has_xmltv=bool(xmltv_url), stored_m3u=stored_m3u, stored_xmltv=stored_xmltv,
        source_kind="xtream", scrub_secret=scrub_secret, access=egress.ACCESS_SERVER,
        body_hash=body_hash, xmltv_hash=xmltv_hash, has_vod=has_vod, has_series=has_series, country=country,
    )


async def refresh_stalker(
    source_id: str,
    *,
    user_id: str,
    creds,  # StalkerCreds
    country: str | None = None,
) -> RefreshResult:
    """Refresh a Stalker/Ministra portal's LIVE channels. Opens an authenticated
    session (handshake + endpoint discovery), pulls the channel list + genres, and
    caches them with the raw per-channel ``cmd`` as the url — turned into a real,
    short-lived stream URL at PLAY time via the resolve-live endpoint (the portal's
    ephemeral-link model). No standalone XMLTV in v1 (portal EPG is a follow-up), so
    the guide is empty for now; channels still play. The MAC rides in headers/cookies
    (never in a URL), so stored cmds carry no secret — nothing to mask."""
    from hearqa_ai.iptv.stalker import (
        build_channels as _build_stalker_channels,
    )
    from hearqa_ai.iptv.stalker import (
        fetch_all_channels,
        fetch_genres,
        open_session,
    )
    log.info("iptv_refresh_stalker_start", source_id=source_id)
    await set_import_progress(source_id, "loading")
    session = await open_session(creds, country=country)
    rows = await fetch_all_channels(session)
    genres = await fetch_genres(session)
    channels = _build_stalker_channels(rows, genres)
    if not channels:
        raise ValueError("stalker portal returned no channels")
    # Same partial-fetch guard as Xtream — don't let a transient short pull clobber
    # a good catalog.
    _prev = await get_source_meta(source_id)
    _prev_count = int(_prev.get("channelCount") or 0) if _prev else 0
    if _prev_count > 200 and len(channels) < _prev_count * 0.4:
        raise ValueError(
            f"suspect partial fetch ({len(channels)} vs {_prev_count}); keeping existing channels"
        )
    body_hash = hashlib.sha256(
        json.dumps(sorted((c.url or "") for c in channels)).encode("utf-8")
    ).hexdigest()
    return await _cache_channels(
        source_id, user_id=user_id, channels=channels, xml_body=None,
        has_xmltv=False, stored_m3u=creds.portal_url, stored_xmltv=None,
        source_kind="stalker", scrub_secret=None, access=egress.ACCESS_SERVER,
        body_hash=body_hash, has_vod=False, has_series=False, country=country,
    )


async def _parse_and_cache(
    source_id: str,
    *,
    user_id: str,
    m3u_body: bytes,
    xml_body: bytes | None,
    has_xmltv: bool,
    stored_m3u: str,
    stored_xmltv: str | None,
    source_kind: str,
    scrub_secret: str | None,
    access: str,
    body_hash: str,
    xmltv_hash: str = "",
    has_vod: bool | None = None,
    has_series: bool | None = None,
) -> RefreshResult:
    """Parse an already-fetched/uploaded M3U (+ optional raw XMLTV bytes) and
    write the cache. Shared by ``refresh_source`` (server-fetched) and
    ``ingest_catalog`` (client-uploaded) so EPG matching is identical on both."""
    # Merge duplicate entries into one channel each, carrying the extra URLs as
    # fallbacks (reliability for weak sources) — also collapses the list + makes
    # storage keys unique.
    channels = merge_variants(parse_m3u(decode_feed(m3u_body)))
    return await _cache_channels(
        source_id, user_id=user_id, channels=channels, xml_body=xml_body,
        has_xmltv=has_xmltv, stored_m3u=stored_m3u, stored_xmltv=stored_xmltv,
        source_kind=source_kind, scrub_secret=scrub_secret, access=access,
        body_hash=body_hash, xmltv_hash=xmltv_hash, has_vod=has_vod, has_series=has_series,
    )


def _dominant_epg_categories(
    xml_body: bytes, stored_xmltv: str | None, channels: list, nogroup_tvgs: set[str],
) -> dict[str, str]:
    """For channels with NO provider group, derive a classification key from their
    EPG: the channel's DOMINANT programme `<category>` (a free signal — better than
    flat 'other' for no-group sources). Returns {tvg_id: dominant_category}. Fully
    self-contained + best-effort (a local parse, never mutates the caller's body);
    only called when no-group channels exist, so grouped sources pay nothing.

    The category string is fed through the SAME global genre classifier as groups,
    so e.g. a 24/7 "Filmes" channel with no group still lands under Movies."""
    from collections import Counter

    body = xml_to_utf8(_maybe_gunzip(xml_body, stored_xmltv or "", XMLTV_MAX_BYTES))
    index = EpgIndex()
    for ec in iter_channels(BytesIO(body)):
        index.add(ec.channel_id, ec.display_name)
    if not index:
        seen: set[str] = set()
        for prog in iter_programmes(BytesIO(body)):
            if prog.channel_id and prog.channel_id not in seen:
                seen.add(prog.channel_id)
                index.add(prog.channel_id)
    # Map each no-group channel to its EPG channel id (same tiered match as the
    # main pass), then count categories of that EPG channel's programmes.
    epg_to_nogroup: dict[str, list[str]] = {}
    for c in channels:
        if not c.tvg_id or c.tvg_id not in nogroup_tvgs:
            continue
        epg_id, method = index.resolve_tiered(c.tvg_id, c.name, enable_fuzzy=True)
        if epg_id and method:
            epg_to_nogroup.setdefault(epg_id, []).append(c.tvg_id)
    if not epg_to_nogroup:
        return {}
    counts: dict[str, Counter] = {}
    for prog in iter_programmes(BytesIO(body)):
        cat = (prog.category or "").strip()
        if not cat:
            continue
        for tvg in epg_to_nogroup.get(prog.channel_id, ()):  # type: ignore[arg-type]
            counts.setdefault(tvg, Counter())[cat] += 1
    return {tvg: c.most_common(1)[0][0] for tvg, c in counts.items() if c}


async def _cache_channels(
    source_id: str,
    *,
    user_id: str,
    channels: list,
    xml_body: bytes | None,
    has_xmltv: bool,
    stored_m3u: str,
    stored_xmltv: str | None,
    source_kind: str,
    scrub_secret: str | None,
    access: str,
    body_hash: str,
    xmltv_hash: str = "",
    has_vod: bool | None = None,
    has_series: bool | None = None,
    country: str | None = None,
) -> RefreshResult:
    """Write an already-built channel list (+ EPG match + meta). Shared by the
    M3U parse path (``_parse_and_cache``) and the Xtream player_api live path
    (``refresh_xtream_live``) so caching/EPG is identical for both."""
    # Best-UX bound for very large lists — cap the write, keep the first slice.
    if len(channels) > MAX_CHANNELS:
        log.warning("iptv_channels_capped", source_id=source_id, found=len(channels), cap=MAX_CHANNELS)
        channels = channels[:MAX_CHANNELS]
    # Mask the provider password out of every stream URL before it touches
    # DynamoDB (Xtream embeds the password in the stream path); consumers
    # re-inject it from the KMS-encrypted creds at play time. Match logic below
    # uses tvg-id/name, not the URL, so masking is transparent to it.
    if scrub_secret:
        from dataclasses import replace as _dc_replace
        channels = [
            _dc_replace(
                c,
                url=c.url.replace(scrub_secret, PASSWORD_MASK) if c.url else c.url,
                alt_urls=[u.replace(scrub_secret, PASSWORD_MASK) for u in c.alt_urls],
            )
            for c in channels
        ]
    from hearqa_ai.iptv.genre import GENRE_SCHEMA_VERSION
    # COST: a source's CHANNEL LIST is effectively permanent (the provider's
    # structure rarely changes); only the EPG (programmes) turns over. So when the
    # channel body-hash is unchanged AND the rows already carry the current genre
    # schema, SKIP re-writing the (thousands of) channel rows + the LLM genre pass —
    # but STILL refresh the EPG below. This makes the recurring/cron refresh nearly
    # free at scale. A content change OR a genre-schema bump forces a full re-write.
    existing = await get_source_meta(source_id)
    channels_unchanged = (
        existing is not None
        and bool(body_hash)
        and str(existing.get("bodyHash") or "") == body_hash
        and int(existing.get("genreVersion") or 0) >= GENRE_SCHEMA_VERSION
    )
    # 0 = every group resolved. Set in the else-branch; the skip-branch never
    # re-classified, so the source keeps whatever stamp it already had.
    unresolved = 0
    if channels_unchanged:
        channel_count = int(existing.get("channelCount") or len(channels))
        log.info("iptv_channels_unchanged_skip_write", source_id=source_id, channels=channel_count)
    else:
        # Generation-stamp this write so we can prune rows left by a previous refresh
        # (channels the provider dropped, or an older keying scheme). ms-precision.
        gen = int(time.time() * 1000)
        # For channels with NO provider group, derive a classification key from
        # their dominant EPG category — so no-group sources still get real genres
        # (not flat "other"). Gated on no-group channels existing, so grouped
        # sources are unaffected. Best-effort.
        nogroup_tvgs = {
            c.tvg_id for c in channels
            if c.tvg_id and not (getattr(c, "group", "") or "").strip()
        }
        dominant_cat: dict[str, str] = {}
        if nogroup_tvgs and xml_body is not None:
            try:
                dominant_cat = _dominant_epg_categories(xml_body, stored_xmltv, channels, nogroup_tvgs)
            except Exception:
                log.warning("iptv_epg_genre_derive_failed", source_id=source_id, exc_info=True)
                dominant_cat = {}

        def _classify_key(c) -> str:
            g = (getattr(c, "group", "") or "").strip()
            return g if g else dominant_cat.get(c.tvg_id, "")

        # Classify the source's DISTINCT keys (group, or dominant EPG category for
        # group-less channels) → canonical genre + is_adult (small-N LLM, globally
        # cached) and stamp each channel. A failure leaves channels as "other".
        # ⚠️ `unresolved` GOVERNS THE STAMP BELOW, and that is the whole point.
        # Classification runs once and is then skipped for as long as the
        # `genreVersion` stamp is current (see the `channels_unchanged` check
        # above). Stamping after a Bedrock outage would freeze this source's
        # channels as "other" permanently — invisible to the sports rail, and
        # re-testable only by a manual version bump. That is precisely how the
        # TELECINE mis-flag became a v2/v3 bump instead of a fixed bug.
        try:
            from hearqa_ai.iptv.genre import classify_groups_checked
            genre_map, unresolved = await classify_groups_checked(
                [_classify_key(c) for c in channels]
            )
        except Exception:
            log.warning("iptv_genre_classify_failed", source_id=source_id, exc_info=True)
            genre_map = {}
            unresolved = -1  # total failure: also incomplete, also must not stamp
        # Tell write_channels which channels classify by their EPG category instead
        # of their (empty) group.
        group_override = {tvg: dominant_cat[tvg] for tvg in nogroup_tvgs if tvg in dominant_cat}
        channel_count = await write_channels(
            source_id, channels, gen=gen, genre_map=genre_map, group_override=group_override,
        )
        try:
            await prune_stale_channels(source_id, gen)
        except Exception:
            log.warning("iptv_prune_stale_failed", source_id=source_id, exc_info=True)

    # Channels are written + counted — surface the count to the registration UI and
    # move to the "matching the guide" phase (a no-op finalize for no-EPG sources).
    await set_import_progress(source_id, "matching", channel_count)

    # COST: re-writing thousands of programme rows every refresh is the dominant DDB
    # cost. When the GUIDE body is byte-identical to last time AND we already hold its
    # programmes, skip the re-parse + re-write and keep the existing rows (their TTL
    # still covers the window) — EPG only re-writes when the guide actually changed.
    existing_xmltv_hash = str((existing or {}).get("xmltvHash") or "")
    existing_prog_count = int((existing or {}).get("programmeCount") or 0)
    guide_unchanged = bool(xmltv_hash) and xmltv_hash == existing_xmltv_hash and existing_prog_count > 0

    programme_count = 0
    # Channels that actually got >=1 programme written — the HONEST coverage numerator
    # (NOT "channels matched to an EPG id", which falsely read ~100% when only a small
    # fraction of channels carry ANY programmes — the rest of the playlist has no
    # provider guide at all, which is normal for 24h/FAST/duplicate channels).
    chans_with_progs: set[str] = set()
    epg_mapped_tvgs: set[str] = set()
    if guide_unchanged:
        log.info("iptv_epg_guide_unchanged_skip", source_id=source_id, programmes=existing_prog_count)
        programme_count = existing_prog_count
    elif xml_body is not None:
        # The whole EPG step is best-effort — a malformed guide degrades to
        # "no now/next", never fails the source.
        try:
            # Most country EPGs are published gzipped (.xml.gz) with no
            # Content-Encoding header, so decompress here (bomb-guarded by cap).
            xml_body = _maybe_gunzip(xml_body, stored_xmltv or "", XMLTV_MAX_BYTES)
            # Recover the real charset (many BR/PT/ES EPGs are latin-1 mislabeled
            # as utf-8) + normalize the XML declaration so the streaming parser
            # reads accented titles correctly instead of emitting "Cr�tico".
            xml_body = xml_to_utf8(xml_body)

            # Index the EPG's channels, then resolve each playlist channel to its
            # EPG channel by EXACT id → normalized id/name → fuzzy → (gated) LLM.
            # Programmes are re-keyed under the PLAYLIST's tvg-id so the frontend's
            # exact lookup attaches the guide across id-format mismatches.
            index = EpgIndex()
            epg_channels: list[tuple[str, str]] = []  # (id, display_name) for LLM tier
            for ec in iter_channels(BytesIO(xml_body)):
                index.add(ec.channel_id, ec.display_name)
                if ec.channel_id:
                    epg_channels.append((ec.channel_id, ec.display_name or ec.channel_id))
            # Some EPGs omit <channel> defs and only carry <programme> rows —
            # derive the id set from the programmes themselves.
            if not index:
                seen: set[str] = set()
                for prog in iter_programmes(BytesIO(xml_body)):
                    if prog.channel_id and prog.channel_id not in seen:
                        seen.add(prog.channel_id)
                        index.add(prog.channel_id)
                        epg_channels.append((prog.channel_id, prog.channel_id))

            epg_to_tvg: dict[str, list[str]] = {}
            tier_counts = {"exact": 0, "norm": 0, "contains": 0, "fuzzy": 0, "llm": 0}
            residual: list[tuple[str, str]] = []  # (tvg_id, name) still unmatched
            with_tvg = [c for c in channels if c.tvg_id]
            for c in with_tvg:
                epg_id, method = index.resolve_tiered(c.tvg_id, c.name, enable_fuzzy=True)
                if epg_id and method:
                    epg_to_tvg.setdefault(epg_id, []).append(c.tvg_id)
                    tier_counts[method] += 1
                else:
                    residual.append((c.tvg_id, c.name or c.tvg_id))

            # LLM tail: fire whenever a non-trivial residual remains. The cost
            # defense is the 40-channel/200-candidate cap inside llm_match + the
            # per-source body-hash skip (this whole block doesn't re-run on an
            # unchanged guide) — NOT a coverage threshold, which created a dead zone
            # at exactly 85% where residual channels were silently dropped.
            if (
                EPG_LLM_MATCH_ENABLED
                and len(residual) >= EPG_LLM_MIN_RESIDUAL
            ):
                llm_map = await llm_match(residual, epg_channels, index.exact)
                for tvg, epg_id in llm_map.items():
                    epg_to_tvg.setdefault(epg_id, []).append(tvg)
                    tier_counts["llm"] += 1
            # Capture matched tvg-ids NOW (before the programme write) so coverage
            # survives even if the guide momentarily has no current programmes.
            epg_mapped_tvgs = {t for lst in epg_to_tvg.values() for t in lst}
            log.info(
                "iptv_epg_match_tiers", source_id=source_id,
                exact=tier_counts["exact"], norm=tier_counts["norm"],
                contains=tier_counts["contains"], fuzzy=tier_counts["fuzzy"],
                llm=tier_counts["llm"], mapped=len(epg_mapped_tvgs),
                unmatched=len(residual) - tier_counts["llm"],
            )

            # Skip already-ended programmes (stop > 1 day ago): a STALE EPG then
            # writes ~nothing, making programme_count≈0 a clear "guide out of
            # date" signal rather than storing invisible expired rows.
            _stale_before = int(time.time()) - 86400

            def gen():
                for prog in iter_programmes(BytesIO(xml_body)):
                    targets = epg_to_tvg.get(prog.channel_id)
                    if not targets:
                        continue
                    if prog.stop and prog.stop.timestamp() < _stale_before:
                        continue
                    for tvg in targets:
                        chans_with_progs.add(tvg)
                        yield XmltvProgramme(
                            channel_id=tvg,
                            start=prog.start,
                            stop=prog.stop,
                            title=prog.title,
                            description=prog.description,
                            category=prog.category,
                            sub_title=prog.sub_title,
                        )

            programme_count = await write_programmes(source_id, gen())
        except Exception:
            log.warning("iptv_xmltv_parse_failed", source_id=source_id, exc_info=True)
            programme_count = 0

    epg_match_rate: float | None = None
    if guide_unchanged:
        # Preserve the honest coverage we computed last time (no re-parse this round).
        try:
            _prev_rate = (existing or {}).get("epgMatchRate")
            epg_match_rate = float(_prev_rate) if _prev_rate is not None else None
        except (TypeError, ValueError):
            epg_match_rate = None
    elif has_xmltv and channel_count:
        # HONEST coverage: the fraction of ALL channels that actually have a guide
        # (>=1 programme written), not "fraction of tvg-id'd channels matched". On a
        # typical IPTV line only ~10-15% of channels carry any provider EPG, so the
        # old metric falsely reported ~100% while most of the guide looked empty.
        epg_match_rate = round(len(chans_with_progs) / channel_count, 4)

    # Source-level catch-up capability (cheap aggregate of the channels we just
    # parsed) → the Source-Health card's "Catch-up: N-day replay". Plain M3U has none.
    has_catchup = False
    catchup_days = 0
    for c in channels:
        if getattr(c, "tv_archive", False):
            has_catchup = True
            catchup_days = max(catchup_days, int(getattr(c, "tv_archive_days", 0) or 0))

    # ⚠️ WITHHOLD THE STAMP WHEN CLASSIFICATION WAS INCOMPLETE. `genreVersion` is
    # the marker that makes the next refresh SKIP classifying (see
    # `channels_unchanged` above and the body-hash skip near the top). Stamping
    # after a partial/failed LLM pass would make a transient outage permanent:
    # the affected channels stay "other", vanish from the sports rail, and only a
    # manual version bump would ever re-ask. Writing 0 leaves the source BEHIND
    # the current schema, so the very next refresh re-classifies it — self-healing
    # instead of a hand-repaired incident.
    #
    # And it KEEPS the previous stamp rather than writing 0: this run being
    # incomplete says nothing about an earlier complete one. Overwriting a good
    # stamp with 0 would force a needless full re-classification of a source that
    # was already correct — turning one outage into wasted LLM spend for every
    # source refreshed during it.
    if unresolved:
        log.warning(
            "iptv_genre_stamp_withheld", source_id=source_id, unresolved=unresolved,
        )
    prior_stamp = int((existing or {}).get("genreVersion") or 0)
    genre_stamp = min(prior_stamp, GENRE_SCHEMA_VERSION) if unresolved else GENRE_SCHEMA_VERSION

    now = int(time.time())
    await upsert_source_meta(
        source_id,
        user_id=user_id,
        m3u_url=stored_m3u,
        xmltv_url=stored_xmltv,
        last_refresh_at=now,
        channel_count=channel_count,
        programme_count=programme_count,
        epg_match_rate=epg_match_rate,
        body_hash=body_hash,
        source_kind=source_kind,
        access=access,
        has_vod=has_vod,
        has_series=has_series,
        country=country,
        genre_version=genre_stamp,
        xmltv_hash=xmltv_hash,
        has_catchup=has_catchup,
        catchup_days=catchup_days,
    )
    # Import finished → the registration UI flips to the success summary.
    await set_import_progress(source_id, "ready", channel_count)

    # CLASSIFICAR OS TÍTULOS DO GUIA AQUI, ONDE ELES CHEGAM — não quando um
    # usuário abre a tela.
    #
    # O classificador de esportes (`live_now`) é o único sítio de LLM cuja
    # entrada NÃO é estável por fonte: gênero de grupo e descrição de canal são
    # strings do provedor, mas isto lê TÍTULOS DE PROGRAMA, e o guia rola
    # continuamente (ver o comentário de `refresh_source`: "the guide turns
    # over (new programmes)"). Programas novos aparecem para sempre.
    #
    # Só que quem BUSCA e GRAVA esses programas é este refresh, a cada 3 h — e
    # `classify_titles` tinha um único chamador: a requisição do usuário. O
    # trabalho estava do lado errado da linha. Aqui, o LLM roda quando o
    # CONTEÚDO é novo; lá, rodava quando alguém abria o app.
    #
    # `live_now_for_source` faz exatamente a seleção certa (canais de esporte,
    # janela de 9 h, guarda determinística de eco do nome do canal) e já grava
    # o blob por fonte. Reusá-la evita duplicar essa seleção — duplicada, as
    # duas cópias derivariam e as chaves de cache deixariam de casar, que é o
    # jeito silencioso de este trabalho parar de servir para nada.
    #
    # ⚠️ SÓ QUANDO O GUIA MUDOU. Com `guide_unchanged`, o bloco de EPG acima
    # nem roda: reclassificar ali seria pagar de novo por um guia idêntico.
    #
    # ⚠️ NUNCA ENVOLVER EM `wait_for`. O trabalho é limitado ANTES de começar
    # (a própria seleção de `_compute_source`: `_MAX_SPORTS_CHANNELS` e a
    # janela de tempo), porque um prazo aqui descartaria classificações já
    # pagas ao LLM e nada seria gravado — a armadilha que este repositório já
    # registra como "um prazo descarta o trabalho que ele cronometra".
    #
    # ⚠️ NUNCA `create_task`. O Lambda congela quando a resposta é liberada, e
    # `tests/shared/test_deferred_work.py` já documenta cinco casos assim.
    # Awaited e best-effort: uma falha aqui não pode derrubar um import que
    # deu certo — o usuário só perderia o trilho de esportes até a próxima
    # varredura, e `_compute_source` já descarta o que não foi classificado.
    if programme_count and not guide_unchanged:
        try:
            from hearqa_ai.iptv.live_now import live_now_for_source

            eventos = await live_now_for_source(source_id, int(time.time()))
            log.info("iptv_livenow_warmed", source_id=source_id, events=len(eventos))
        except Exception:
            log.warning("iptv_livenow_warm_failed", source_id=source_id, exc_info=True)

    log.info(
        "iptv_refresh_done",
        source_id=source_id,
        channels=channel_count,
        programmes=programme_count,
        match_rate=epg_match_rate,
    )
    return RefreshResult(
        channel_count=channel_count,
        programme_count=programme_count,
        epg_match_rate=epg_match_rate,
        skipped=False,
        body_hash=body_hash,
        access=access,
    )


def _maybe_gunzip(body: bytes, url: str, max_out: int) -> bytes:
    """Decompress a gzip EPG body (``.xml.gz``) with a hard OUTPUT cap.

    Detects gzip by magic bytes (``1f 8b``) or a ``.gz`` URL. The output cap is
    a decompression-bomb guard — a tiny .gz that expands past ``max_out`` is
    rejected rather than allowed to OOM the Lambda. Non-gzip bodies pass
    through unchanged."""
    is_gz = body[:2] == b"\x1f\x8b" or url.split("?", 1)[0].lower().endswith(".gz")
    if not is_gz:
        return body
    # wbits 16+MAX_WBITS = gzip header. decompress(..., max_length) bounds each
    # call's output so we can stop the moment we exceed the cap.
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    out += decomp.decompress(body, max_out + 1)
    while decomp.unconsumed_tail and len(out) <= max_out:
        out += decomp.decompress(decomp.unconsumed_tail, max_out + 1 - len(out))
    if len(out) > max_out:
        raise ValueError(f"gzip output exceeded {max_out} bytes")
    out += decomp.flush()
    return bytes(out)
