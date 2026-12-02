"""DynamoDB ops for IPTV channels + programmes.

Single-table schema (shares the main HearQA table):
    PK = IPTV#SRC#{source_id}    SK = META
    PK = IPTV#SRC#{source_id}    SK = CHAN#{tvg_id_or_index}
    PK = IPTV#USER#{user_id}     SK = SRC#{source_id}
    PK = IPTV#USER#{user_id}     SK = FAV#{source_id}#{channel_id}

EPG programmes (EPG cost migration, 2026-07) live in S3, NOT DynamoDB —
see ``epg_s3_store``: one gzip JSON blob per source at
``s3://{LIBRARY_BUCKET}/epg/{source_id}.json.gz``, written by
``write_programmes`` and read by ``load_epg_window``. They used to be
DynamoDB rows (``PK=IPTV#SRC#{id}``, ``SK=PROG#{channel_id}#{start_epoch}``)
— 43% of the whole table's item count for bulk-written/bulk-read reference
data, a poor fit for per-request billing. Cut over to S3-only 2026-07-17
after confirming byte-identical parity against production data.

Reads on the hot path:
  - load_channels(source_id)  → 1 Query on PK=IPTV#SRC#{id}, SK begins_with CHAN#
  - load_epg_window(source_id, channel_id, start, end) → 1 S3 GetObject

Writes batch in 25 (DynamoDB BatchWriteItem limit). The frontend
shouldn't see writes — refresh runs server-side.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from hearqa_ai.shared import dynamodb as ddb_shared
from hearqa_ai.iptv import epg_s3_store
from hearqa_ai.iptv.m3u_parser import IptvChannel
from hearqa_ai.iptv.xmltv_parser import XmltvProgramme
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

DDB_BATCH_LIMIT = 25

# --- Sparse GSIs for the hourly cron sweeps (cost-anomaly fix, 2026-07-15) ---
# scan_due_sources / scan_enrich_due_sources used to be full-table Scan +
# FilterExpression, called every hour by the `hearqa-iptv-refresh` /
# `hearqa-iptv-enrich` EventBridge rules. A Scan pays RCU for EVERY item in
# the whole single-table (1.3M+ items and growing daily) to find the tiny
# subset of IPTV source-META rows — cost grew with total table size, not
# with IPTV usage. GSI1/GSI2 make both sweeps real range Queries instead:
#   GSI1_PK = "IPTV_SRC_META" (sparse, only source-META rows) → GSI1_SK =
#     zero-padded lastRefreshAt. scan_due_sources queries GSI1_SK < cutoff
#     (stalest first) instead of reading the whole table.
#   GSI2_PK = "IPTV_SRC_ENRICH_DUE" (sparse, only eligible Xtream sources —
#     see _enrich_eligible) → GSI2_SK = zero-padded lastSeenAt.
#     scan_enrich_due_sources queries GSI2_SK > activeCutoff directly.
GSI1_DUE_REFRESH_PK = "IPTV_SRC_META"
GSI2_ENRICH_DUE_PK = "IPTV_SRC_ENRICH_DUE"


def _epoch_sort_key(epoch: int | None) -> str:
    """Zero-padded epoch seconds for lexicographic GSI sort-key ordering."""
    return f"{max(0, int(epoch or 0)):010d}"


def _enrich_eligible(*, kind: str | None, has_vod: bool | None, has_series: bool | None,
                      access: str | None) -> bool:
    """Same eligibility rule scan_enrich_due_sources used to apply via
    FilterExpression: active Xtream sources with VOD/series that we can
    actually reach server-side."""
    return (
        str(kind or "") == "xtream"
        and bool(has_vod or has_series)
        and str(access or "") != "client"
    )


def _table_name() -> str:
    return os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")


def src_meta_key(source_id: str) -> tuple[str, str]:
    return f"IPTV#SRC#{source_id}", "META"


def derive_provider_host(url: str | None) -> str | None:
    """The source's provider/panel host — its RESELLER key. For Xtream this is the
    panel host (the get.php host); for an M3U it's the playlist domain. Derived free
    from the URL we already store; groups sources/users by who supplies them."""
    if not url:
        return None
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").strip().lower()
        return host or None
    except Exception:
        return None


def src_chan_pk(source_id: str) -> str:
    return f"IPTV#SRC#{source_id}"


def src_chan_sk(channel_id: str, index: int) -> str:
    # Index suffix ensures uniqueness when a playlist has multiple
    # tvg-id-less entries (community lists do this for live previews).
    safe = channel_id or f"idx{index:06d}"
    return f"CHAN#{safe}"


async def upsert_source_meta(
    source_id: str,
    *,
    user_id: str,
    m3u_url: str,
    xmltv_url: str | None,
    last_refresh_at: int,
    channel_count: int,
    programme_count: int,
    epg_match_rate: float | None,
    body_hash: str,
    source_kind: str = "m3u",
    access: str | None = None,
    has_vod: bool | None = None,
    has_series: bool | None = None,
    status: str = "ready",
    country: str | None = None,
    genre_version: int = 0,
    xmltv_hash: str = "",
    has_catchup: bool | None = None,
    catchup_days: int | None = None,
) -> None:
    pk, sk = src_meta_key(source_id)
    item: dict[str, Any] = {
        "PK": pk,
        "SK": sk,
        "ownerUserId": user_id,
        # Import lifecycle: "importing" (set the instant registration starts so the
        # source appears immediately) → "ready" (catalog cached) | "error". The UI
        # polls this so a long import shows progress instead of a scary timeout.
        "status": status,
        "m3uUrl": m3u_url,
        "xmltvUrl": xmltv_url,
        # "m3u" (paste BYO) | "xtream" (provider login). Drives re-derivation of
        # URLs from stored creds on refresh and the liveness-probe skip in tune.
        "kind": source_kind,
        "lastRefreshAt": last_refresh_at,
        "channelCount": channel_count,
        "programmeCount": programme_count,
        # DynamoDB rejects Python float — convert the match-rate to Decimal.
        # (This silently broke EVERY source that had a matching XMLTV: the
        # float epg_match_rate made put_item raise, 500ing registration.)
        "epgMatchRate": Decimal(str(epg_match_rate)) if epg_match_rate is not None else None,
        "bodyHash": body_hash,
        # Genre-stamp schema version on the channel rows — lets the refresh skip
        # re-writing unchanged channels yet still re-stamp once when genres improve.
        "genreVersion": int(genre_version),
        # Capability: "server" (our datacenter can fetch → plays on any device),
        # "client" (panel edge-blocks us → only the home-network TV/phone app can
        # fetch + play it), "error". A STRING by design — never numeric, so it
        # can't trip the DDB float→Decimal trap above.
        "access": access,
        # The provider/panel host = the source's RESELLER key (free from the URL).
        # Lets the admin inventory group sources + users by who supplies them.
        "providerHost": derive_provider_host(m3u_url),
    }
    # Content capabilities (Xtream only): does this provider carry Movies / Series?
    # Drives the TV's capability-aware nav (show On-Demand sections only when real).
    # Only written when known (server-probed) — left unset for M3U / unknown so the
    # client can fall back to "kind == xtream" heuristics.
    if has_vod is not None:
        item["hasVod"] = bool(has_vod)
    if has_series is not None:
        item["hasSeries"] = bool(has_series)
    # Source-level catch-up/replay capability (any channel keeps an archive + max
    # days back) → the Source-Health card's "Catch-up: N-day replay". Recomputed from
    # the parsed channels each refresh; preserved when a refresh path doesn't carry it.
    if has_catchup is not None:
        item["hasCatchup"] = bool(has_catchup)
        item["catchupDays"] = int(catchup_days or 0)
    # Source country (ISO-2) → drives the enrichment TMDB-search LANGUAGE so a
    # localized catalog (e.g. BR/Portuguese) matches. This is a FULL put, so a
    # refresh that doesn't carry the country must PRESERVE the existing one
    # (set at connect via mark_source_importing / backfilled via set_source_country)
    # rather than silently dropping it.
    existing = await get_source_meta(source_id)
    if country:
        item["country"] = country.upper()
    elif existing and existing.get("country"):
        item["country"] = str(existing["country"])
    # PRESERVE the user-activity stamp across refreshes — it tracks USER access (for
    # the cron's dormancy gate), NOT refreshes, so a full re-put must carry it
    # forward or the cron would refresh dormant sources forever.
    if existing and existing.get("lastSeenAt") is not None:
        item["lastSeenAt"] = existing["lastSeenAt"]
    # PRESERVE the provider's concurrent-stream cap across refreshes — it's captured
    # once at connect (from Xtream user_info) and this full re-put would otherwise
    # drop it, losing the player's "you're at your stream limit" hint.
    if existing and existing.get("maxConnections") is not None:
        item["maxConnections"] = existing["maxConnections"]
    # PRESERVE the granular import phase across the full re-put (the refresh sets it
    # to "ready" right after this) so a polling client never sees it briefly vanish.
    if existing and existing.get("importPhase") is not None:
        item["importPhase"] = existing["importPhase"]
    # The GUIDE body hash — EPG freshness is keyed off this (not the channel body),
    # so a stable channel list never freezes the guide. Preserve when this refresh
    # didn't carry one (e.g. the client-access path) rather than wiping it.
    if xmltv_hash:
        item["xmltvHash"] = xmltv_hash
    elif existing and existing.get("xmltvHash"):
        item["xmltvHash"] = existing["xmltvHash"]
    # PRESERVE the subscription standing (status/expiry) captured at connect from the
    # Xtream user_info — a full re-put on refresh would otherwise drop it.
    for f in ("subStatus", "subExpiresAt"):
        if existing and existing.get(f) is not None:
            item[f] = existing[f]
    # PRESERVE the learned PLAYBACK PROFILE — the source_probe's verdict on HOW this
    # source delivers (needsProxy, container, codecs…). It is written out-of-band by
    # `set_source_playback_profile`, so this full re-put would DROP it.
    #
    # ⚠️ E DROPPAVA, com um sintoma que não acusa nada. `_refresh_one_meta` e a sonda
    # rodam na MESMA varredura, nesta ordem, então o log do cron mostrava o ciclo:
    #
    #     08-29 07:51   due=1 refreshed=1 probed=1   <- a sonda gravou
    #     08-29 16:51   due=1 refreshed=1 probed=0
    #     (horas depois, playbackProfile AUSENTE na META)
    #
    # Sem perfil o serializer lê `_pp = {}`, `prof_needs_proxy` vira False e serve a
    # URL DIRETA. Para uma fonte que redireciona para CDN com manifesto de caminhos
    # absolutos da raiz, cada segmento então devolve 404 — medido: 200 no host do
    # redirect, 404 no host original. O canal abre e não toca, sem erro nenhum.
    # Relatado como "a fonte que antes funcionava parou".
    if existing and existing.get("playbackProfile") is not None:
        item["playbackProfile"] = existing["playbackProfile"]
    # E a ÉPOCA DE QUALIDADE, pela mesma razão e com a mesma consequência: ela
    # entra no carimbo de cache do cliente (ver `_stamp_with_profile`), então
    # perdê-la num refresh faria o carimbo RETROCEDER — e uma TV que já tinha a
    # ordem nova voltaria a servir a antiga do IndexedDB, silenciosamente.
    if existing and existing.get("qualityEpoch") is not None:
        item["qualityEpoch"] = existing["qualityEpoch"]
    # PRESERVE catch-up capability when this refresh path didn't recompute it.
    if has_catchup is None and existing and existing.get("hasCatchup") is not None:
        item["hasCatchup"] = existing["hasCatchup"]
        if existing.get("catchupDays") is not None:
            item["catchupDays"] = existing["catchupDays"]
    # PRESERVE the last persisted health snapshot (the "last health check" — folded
    # from telemetry + meta, refreshed out-of-band by set_source_health) across the
    # full re-put so the card/admin keep reading it instead of recomputing.
    if existing and existing.get("health") is not None:
        item["health"] = existing["health"]

    # GSI1: sparse due-refresh index (see module header). Every source-META
    # row participates so the hourly refresh sweep can Query "stalest first"
    # instead of scanning the whole table.
    item["GSI1_PK"] = GSI1_DUE_REFRESH_PK
    item["GSI1_SK"] = _epoch_sort_key(last_refresh_at)

    # GSI2: sparse enrich-due index. Only eligible sources (active Xtream
    # with VOD/series, server-reachable) get GSI2 attributes at all — an
    # ineligible source simply never appears in the enrich sweep's Query.
    last_seen_at = item.get("lastSeenAt")
    if _enrich_eligible(kind=source_kind, has_vod=has_vod, has_series=has_series, access=access):
        item["GSI2_PK"] = GSI2_ENRICH_DUE_PK
        item["GSI2_SK"] = _epoch_sort_key(last_seen_at)

    table = await ddb_shared._table()
    await table.put_item(Item=item)


async def touch_source_seen(source_id: str, now: int) -> None:
    """Stamp `lastSeenAt` on a source META when a user actually opens it — feeds the
    cron's activity gate (scan_due_sources / scan_enrich_due_sources). Partial
    update, best-effort; a source nobody opens for the dormancy window drops out
    of the background sweeps. Also refreshes GSI2_SK (harmless no-op if this
    source isn't GSI2-eligible — a sparse GSI only projects items that carry
    BOTH its key attributes, so an absent GSI2_PK keeps it out regardless)."""
    pk, sk = src_meta_key(source_id)
    try:
        table = await ddb_shared._table()
        await table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET lastSeenAt = :now, GSI2_SK = :now_pad",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":now": int(now), ":now_pad": _epoch_sort_key(now)},
        )
    except Exception:
        pass


async def get_source_meta(source_id: str) -> dict[str, Any] | None:
    pk, sk = src_meta_key(source_id)
    table = await ddb_shared._table()
    resp = await table.get_item(Key={"PK": pk, "SK": sk})
    return resp.get("Item")


# --- Genre classification cache (GLOBAL, shared across all users) ------------
# A provider GROUP/category string → {canonical genre, is_adult}, classified once
# (by the small-N LLM in iptv/genre.py) and reused forever. Keyed by the folded
# group string so "XXX: ADULTOS" and "xxx adultos" collapse. Bump the version to
# re-classify everything (e.g. after vocabulary changes).
GENRE_CACHE_VERSION = 2  # v2: drop stale v1 entries (an early model mis-flagged
# some legit movie brands — e.g. "TELECINE" — as adult; v2 re-classifies on miss
# with the current, correct classifier). Old v1 rows age out via their 180d TTL.
_GENRE_PK = "IPTV#GENRE"
# Genre classifications auto-EXPIRE after ~180 days (DynamoDB TTL). Provider
# category strings are effectively permanent, so this is almost free — but it
# means a rare mis-classification OR a vocabulary improvement self-heals over
# time without a manual version bump (the next refresh re-classifies on miss).
_GENRE_TTL_SECONDS = 180 * 24 * 60 * 60


async def get_genre_cache(folded_keys: list[str]) -> dict[str, dict[str, Any]]:
    """Cached {genre, isAdult} for folded group/category keys. Parallel point
    reads (each source has only dozens of distinct groups, mostly cache HITS
    after the first user sees that provider). Resilient: ONE failed read just
    misses that key (it'll be re-classified) — it never fails the whole batch."""
    uniq = [k for k in dict.fromkeys(folded_keys) if k]
    if not uniq:
        return {}
    table = await ddb_shared._table()

    async def _one(k: str) -> tuple[str, dict[str, Any] | None]:
        try:
            r = await table.get_item(Key={"PK": _GENRE_PK, "SK": f"{GENRE_CACHE_VERSION}#{k}"})
            return k, r.get("Item")
        except Exception:
            return k, None

    results = await asyncio.gather(*[_one(k) for k in uniq])
    return {
        k: {"genre": str(it.get("genre") or "other"), "isAdult": bool(it.get("isAdult"))}
        for k, it in results if it
    }


async def put_genre_cache(entries: dict[str, dict[str, Any]]) -> None:
    """Persist newly classified {genre, isAdult} for folded keys (global cache),
    with a long TTL so classifications self-refresh."""
    ttl = int(time.time()) + _GENRE_TTL_SECONDS
    items = [
        {
            "PK": _GENRE_PK, "SK": f"{GENRE_CACHE_VERSION}#{k}",
            "genre": str(v.get("genre") or "other"), "isAdult": bool(v.get("isAdult")),
            "ttl": ttl,  # native DynamoDB TTL attribute
        }
        for k, v in entries.items() if k
    ]
    if items:
        await _batch_put(items)


async def mark_source_importing(
    source_id: str, *, user_id: str, m3u_url: str, xmltv_url: str | None, kind: str,
    country: str | None = None,
) -> None:
    """Stamp a source as ``importing`` the instant registration starts, so it
    appears in the user's list immediately and the UI can show progress instead
    of a scary timeout. Upserts (creates the row if new; preserves existing
    counts on a re-register). ``status`` is a DynamoDB reserved word → aliased.
    ``country`` is persisted early so the indexer (which may run before the first
    refresh completes) searches TMDB in the catalog's language."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    expr = "SET #st = :st, ownerUserId = :o, m3uUrl = :m, xmltvUrl = :x, kind = :k, GSI1_PK = :g1p, GSI1_SK = :g1s"
    vals: dict[str, Any] = {
        ":st": "importing", ":o": user_id, ":m": m3u_url, ":x": xmltv_url, ":k": kind,
        # Zero SK sorts first in the due-refresh Query — guarantees a stuck
        # "importing" row (e.g. crash before the first real refresh completes)
        # self-heals via the next cron sweep, same as the old Scan's
        # attribute_not_exists(lastRefreshAt) treated absent as most-due.
        ":g1p": GSI1_DUE_REFRESH_PK, ":g1s": _epoch_sort_key(0),
    }
    if country:
        expr += ", country = :c"
        vals[":c"] = country.upper()
    await update_item(
        pk, sk, update_expression=expr,
        expression_attribute_names={"#st": "status"},
        expression_attribute_values=vals,
    )


async def update_source_status(source_id: str, status: str) -> None:
    """Flip a source's import status (e.g. → 'error' when a refresh fails)."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    try:
        await update_item(
            pk, sk, update_expression="SET #st = :st",
            expression_attribute_names={"#st": "status"},
            expression_attribute_values={":st": status},
        )
    except Exception:
        log.warning("iptv_source_status_update_failed", source_id=source_id, status=status)


async def set_import_progress(source_id: str, phase: str, count: int | None = None) -> None:
    """Best-effort GRANULAR import progress for the registration UI: stamp the
    current phase (connecting | loading | matching | ready | error) + an optional
    channel count on the source META so the client's progress panel can show real
    state while a (possibly slow) import runs server-side. Partial update; the
    import must never block or fail on a cosmetic write."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    expr = "SET importPhase = :p"
    vals: dict[str, Any] = {":p": str(phase)}
    if count is not None:
        expr += ", channelCount = :c"
        vals[":c"] = int(count)
    try:
        await update_item(pk, sk, update_expression=expr, expression_attribute_values=vals)
    except Exception:
        pass


async def set_source_max_connections(source_id: str, max_connections: int) -> None:
    """Persist the provider's concurrent-stream cap (Xtream user_info.max_connections)
    on the source meta, so the player can turn a connection-limit failure into an
    honest 'you may be streaming on another device' hint rather than 'channel dead'."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    try:
        await update_item(
            pk, sk, update_expression="SET maxConnections = :m",
            expression_attribute_values={":m": int(max_connections)},
        )
    except Exception:
        log.warning("iptv_source_maxconn_set_failed", source_id=source_id)


async def set_source_subscription(
    source_id: str, *, status: str | None = None, expires_at: int | None = None,
) -> None:
    """Persist the Xtream subscription standing (active/trial/expired + expiry epoch)
    captured at connect from the user_info we ALREADY fetch — no new call. Lets the
    Source-Health card show 'Active · expires in N days' honestly. Partial, best-effort."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    sets: list[str] = []
    vals: dict[str, Any] = {}
    if status:
        sets.append("subStatus = :s"); vals[":s"] = str(status)[:24]
    if expires_at is not None:
        sets.append("subExpiresAt = :e"); vals[":e"] = int(expires_at)
    if not sets:
        return
    try:
        await update_item(pk, sk, update_expression="SET " + ", ".join(sets),
                          expression_attribute_values=vals)
    except Exception:
        log.warning("iptv_source_subscription_set_failed", source_id=source_id)


async def set_source_health(source_id: str, health: dict[str, Any]) -> None:
    """Stamp the persisted health snapshot (the founder's 'last health check') on the
    source META — a small folded summary {checkedAt, score, epgPct, channels, accessOk,
    vod, series, catchupDays, expiryDays, quality{...}} that the Source-Health card and
    the admin inventory READ instead of recomputing. Partial update; best-effort."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    try:
        await update_item(
            pk, sk, update_expression="SET health = :h",
            expression_attribute_values={":h": health},
        )
    except Exception:
        log.warning("iptv_source_health_set_failed", source_id=source_id)


async def bump_quality_epoch(source_id: str) -> None:
    """Avança o carimbo de qualidade da fonte — o que faz o cliente RE-BUSCAR a
    lista de canais depois de um veredito novo.

    ⚠️ SEM ISTO O APRENDIZADO É INERTE. O cliente cacheia a lista no IndexedDB
    por carimbo (`bodyHash` + `probedAt`). Se a ORDEM dos feeds muda por causa de
    um veredito mas o carimbo não, a TV continua servindo do cache a ordem antiga
    — possivelmente para sempre, já que uma fonte estável não refresca. É a mesma
    razão pela qual `probedAt` já entra no carimbo: uma re-sondagem muda COMO a
    fonte é servida sem mudar o conteúdo dela.

    Escrita rara por construção: o cliente só reporta um veredito por canal a
    cada 30 min (`WINDOW_MS` em `quality.ts`), e só chamamos aqui quando o
    veredito é NOVO para aquele canal. Partial update; best-effort."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    try:
        await update_item(
            pk, sk, update_expression="SET qualityEpoch = :q",
            expression_attribute_values={":q": int(time.time())},
        )
    except Exception:
        log.warning("iptv_quality_epoch_bump_failed", source_id=source_id)


async def set_source_playback_profile(source_id: str, profile: dict[str, Any]) -> None:
    """Stamp the learned PLAYBACK PROFILE on the source META — the source_probe's verdict
    on HOW this source's streams deliver (container, real codec, preferredFeed,
    streamingType, needsProxy, absoluteDirectOk, ...). The channel serializer READS it to
    play every channel of the source right the first time. Decimal-safe (the probe builds
    Decimal numbers); partial update; best-effort (absence → serializer behaves as today)."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    try:
        await update_item(
            pk, sk, update_expression="SET playbackProfile = :p",
            expression_attribute_values={":p": profile},
        )
    except Exception:
        log.warning("iptv_source_playback_profile_set_failed", source_id=source_id)


async def set_source_country(source_id: str, country: str) -> None:
    """Backfill/persist a source's country (ISO-2) on its meta so the enrichment
    indexer searches TMDB in the catalog's language on every later pass + the cron."""
    from hearqa_ai.shared.dynamodb import update_item
    pk, sk = src_meta_key(source_id)
    try:
        await update_item(
            pk, sk, update_expression="SET country = :c",
            expression_attribute_values={":c": country.upper()},
        )
    except Exception:
        log.warning("iptv_source_country_set_failed", source_id=source_id)


_BATCH_PUT_CONCURRENCY = 8


async def _batch_put(items: list[dict[str, Any]]) -> None:
    """BatchWriteItem in chunks of 25, run CONCURRENTLY (bounded) with per-chunk
    retry on unprocessed items. A big provider playlist is ~10k channels = ~400
    chunks; doing them sequentially took ~20s (and timed out the synchronous
    connect). Bounded parallelism cuts that to a few seconds."""
    if not items:
        return
    ddb = await ddb_shared._resource()
    table = _table_name()
    # batch_writer would simplify this but it doesn't compose well
    # with the async resource — use the raw client.
    #
    # ⚠️ Antes havia um `await client.__aenter__()` aqui, e ele existia só para
    # o `async with` que envolvia esta função. Com o recurso compartilhado o
    # cliente já vem entrado (`__aenter__` devolve o próprio objeto e é
    # idempotente — verificado), e chamá-lo daria a impressão de um ciclo de
    # vida que esta função não é mais dona.
    client = ddb.meta.client
    sem = asyncio.Semaphore(_BATCH_PUT_CONCURRENCY)

    async def _put_chunk(chunk: list[dict[str, Any]]) -> None:
        async with sem:
            request = {table: [{"PutRequest": {"Item": item}} for item in chunk]}
            for attempt in range(4):
                try:
                    resp = await client.batch_write_item(RequestItems=request)
                except ClientError as exc:
                    log.error("iptv_batch_put_failed", attempt=attempt, error=str(exc))
                    if attempt == 3:
                        raise
                    await asyncio.sleep(0.2 * (2 ** attempt))
                    continue
                unprocessed = resp.get("UnprocessedItems") or {}
                if not unprocessed:
                    break
                request = unprocessed
                await asyncio.sleep(0.1 * (2 ** attempt))
            else:
                # EXHAUSTED THE RETRIES WITH ITEMS STILL REFUSED.
                #
                # This `else` is the whole fix. Without it the loop simply
                # ended here and `request` — still holding everything
                # DynamoDB had declined — was discarded: no log, no raise,
                # no metric. A 10k-channel playlist import would report
                # success with channels quietly missing, and nothing
                # anywhere would say so.
                #
                # Raising is right rather than logging: the caller is
                # writing a user's channel list, and a partial list is
                # worse than a failed import they can retry.
                lost = sum(len(v) for v in request.values())
                log.error("iptv_batch_put_dropped", unprocessed=lost)
                raise RuntimeError(
                    f"batch_put: {lost} unprocessed items after 4 attempts"
                )

    chunks = [items[i:i + DDB_BATCH_LIMIT] for i in range(0, len(items), DDB_BATCH_LIMIT)]
    await asyncio.gather(*[_put_chunk(c) for c in chunks])


async def _batch_delete(pk: str, sks: list[str]) -> None:
    """Delete many rows (same PK) by SK, concurrently in chunks of 25."""
    if not sks:
        return
    ddb = await ddb_shared._resource()
    table = _table_name()
    client = ddb.meta.client
    sem = asyncio.Semaphore(_BATCH_PUT_CONCURRENCY)

    async def _del_chunk(chunk: list[str]) -> None:
        async with sem:
            request = {table: [{"DeleteRequest": {"Key": {"PK": pk, "SK": sk}}} for sk in chunk]}
            for attempt in range(4):
                try:
                    resp = await client.batch_write_item(RequestItems=request)
                except ClientError as exc:
                    log.error("iptv_batch_delete_failed", attempt=attempt, error=str(exc))
                    if attempt == 3:
                        raise
                    await asyncio.sleep(0.2 * (2 ** attempt))
                    continue
                unprocessed = resp.get("UnprocessedItems") or {}
                if not unprocessed:
                    break
                request = unprocessed
                await asyncio.sleep(0.1 * (2 ** attempt))
            else:
                # Same silent-drop bug as `_batch_put` above. A delete that
                # half-finishes leaves rows the caller believes are gone —
                # for a source refresh that means stale channels reappearing
                # with no explanation.
                lost = sum(len(v) for v in request.values())
                log.error("iptv_batch_delete_dropped", unprocessed=lost)
                raise RuntimeError(
                    f"batch_delete: {lost} unprocessed items after 4 attempts"
                )

    chunks = [sks[i:i + DDB_BATCH_LIMIT] for i in range(0, len(sks), DDB_BATCH_LIMIT)]
    await asyncio.gather(*[_del_chunk(c) for c in chunks])


async def write_channels(
    source_id: str, channels: Iterable[IptvChannel], *, gen: int = 0,
    genre_map: dict[str, tuple[str, bool]] | None = None,
    group_override: dict[str, str] | None = None,
) -> int:
    pk = src_chan_pk(source_id)
    gmap = genre_map or {}
    # Per-channel classification-key override (tvg_id → key) — used for channels
    # with no provider group, where the key is the channel's dominant EPG category
    # instead of its (empty) group. Falls back to the raw group when absent.
    override = group_override or {}
    items: list[dict[str, Any]] = []
    count = 0
    # Dedupe by storage key: big "m3u_plus" provider playlists repeat the same
    # tvg-id across entries (multi-quality / VOD), which would make two rows share
    # a (PK,SK) and crash BatchWriteItem ("item keys contains duplicates"). Keep
    # the first occurrence per key.
    seen_sk: set[str] = set()
    for i, ch in enumerate(channels):
        sk = src_chan_sk(ch.tvg_id, i)
        if sk in seen_sk:
            continue
        seen_sk.add(sk)
        item = {
            "PK": pk,
            "SK": sk,
            "tvgId": ch.tvg_id,
            "name": ch.name,
            "logo": ch.logo,
            "group": ch.group,
            "country": ch.country,
            "language": ch.language,
            "url": ch.url,
            "streamFormat": getattr(ch, "stream_format", "unknown") or "unknown",
        }
        # Canonical genre + adult flag (from the small-N LLM classifier, keyed by
        # the group — or, for a group-less channel, its dominant EPG category).
        # Stamped here so navigation/SafeSearch is instant later.
        _ov = override.get(ch.tvg_id)
        genre, is_adult = gmap.get(_ov if _ov else ch.group, ("other", False))
        item["genre"] = genre
        if is_adult:
            item["isAdult"] = True
        alts = list(getattr(ch, "alt_urls", []) or [])
        if alts:
            item["altUrls"] = alts  # fallback stream URLs for this channel
        # Catch-up / replay (Xtream): keep the raw stream id + archive window so a
        # past programme can be played via a timeshift URL. Only stamped when the
        # provider advertises an archive (plain M3U has none).
        if getattr(ch, "tv_archive", False) and getattr(ch, "stream_id", None):
            item["tvArchive"] = True
            item["streamId"] = ch.stream_id
            item["tvArchiveDays"] = int(getattr(ch, "tv_archive_days", 0) or 0)
        if gen:
            item["gen"] = gen        # generation stamp → prune_stale_channels removes older rows
        items.append(item)
        count += 1
    await _batch_put(items)
    return count


async def prune_stale_channels(source_id: str, gen: int) -> int:
    """Delete channel rows left from a previous refresh (different generation) —
    channels the provider dropped, or rows from an older keying scheme. Run AFTER
    write_channels so the source is never empty mid-refresh. No-op if gen==0."""
    if not gen:
        return 0
    pk = src_chan_pk(source_id)
    rows = await load_channels(source_id)
    stale = [str(r.get("SK") or "") for r in rows if int(r.get("gen") or 0) != gen and r.get("SK")]
    if stale:
        await _batch_delete(pk, stale)
    return len(stale)


async def write_programmes(
    source_id: str, programmes: Iterable[XmltvProgramme],
) -> int:
    """Writes ALL programmes for this source as one gzip JSON blob in S3
    (``epg_s3_store.write_epg_blob``) — cheaper to write/read/store than the
    old N-rows-per-source DynamoDB scheme (EPG cost migration, 2026-07;
    DynamoDB PROG# rows were 43% of the whole table's item count for
    bulk-written/bulk-read reference data, a poor fit for per-request
    billing). Each refresh overwrites the object wholesale — a
    dropped/stale programme just isn't in the next write, no TTL/eviction
    bookkeeping needed."""
    deduped: list[XmltvProgramme] = []
    count = 0
    # Same dedupe guard as channels: a guide can list two programmes with the
    # same (channel, start) — collapse to the first occurrence.
    seen_sk: set[str] = set()
    for prog in programmes:
        start_epoch = int(prog.start.timestamp())
        sk = f"{prog.channel_id}#{start_epoch:010d}"
        if sk in seen_sk:
            continue
        seen_sk.add(sk)
        deduped.append(prog)
        count += 1
    await epg_s3_store.write_epg_blob(source_id, deduped)
    log.info("iptv_programmes_written", source_id=source_id, total=count)
    return count


async def load_channels(source_id: str) -> list[dict[str, Any]]:
    """All channels for a source, sorted by SK."""
    pk = src_chan_pk(source_id)
    out: list[dict[str, Any]] = []
    last_key: dict[str, Any] | None = None
    table = await ddb_shared._table()
    while True:
        req: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :sk_prefix)",
            "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
            "ExpressionAttributeValues": {":pk": pk, ":sk_prefix": "CHAN#"},
        }
        if last_key is not None:
            req["ExclusiveStartKey"] = last_key
        resp = await table.query(**req)
        out.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
    return out


async def load_epg_window(
    source_id: str,
    channel_id: str,
    start_epoch: int,
    end_epoch: int,
) -> list[dict[str, Any]]:
    """Programmes for one channel in [start_epoch, end_epoch), served from the
    S3 guide blob (see ``epg_s3_store`` — EPG cost migration, 2026-07;
    replaced the old per-row DynamoDB PROG# scheme, cut over to production
    2026-07-17 after confirming byte-identical parity)."""
    return await epg_s3_store.read_epg_window(source_id, channel_id, start_epoch, end_epoch)


async def search_epg_titles(
    source_id: str, query: str, start_epoch: int, end_epoch: int, limit: int = 30,
) -> list[dict[str, Any]]:
    """Programmes across ALL channels of a source whose title/sub_title match
    ``query`` and overlap [start_epoch, end_epoch) — backs the Search screen's
    "Programação" results group (search across the guide, not just channel
    names)."""
    return await epg_s3_store.search_epg(source_id, query, start_epoch, end_epoch, limit)



async def scan_due_sources(
    *, now: int, max_age_seconds: int, limit: int, active_within_seconds: int | None = None,
) -> list[dict[str, Any]]:
    """Source META rows whose `lastRefreshAt` is older than ``max_age_seconds``
    (or absent) — what a server-side scheduled sweep should refresh so content
    never goes stale, even for users who don't open the app. Bounded query that
    stops once it has ``limit`` due rows; the scheduler calls repeatedly to sweep.

    GSI1 Query (cost-anomaly fix, 2026-07-15): this used to be a full-table Scan
    with FilterExpression, called every hour and paying RCU for every item in the
    whole single-table (1.3M+ items, growing daily) to find the handful of due
    IPTV sources — cost scaled with total table size, not IPTV usage. GSI1_SK
    (zero-padded lastRefreshAt) lets DynamoDB range-seek directly to the stalest
    rows via ``GSI1_SK < cutoff`` instead of reading everything.

    ACTIVITY GATE: with ``active_within_seconds`` set, skip sources nobody has
    opened recently (``lastSeenAt`` older than the window) — a dormant user's
    source self-heals on their next open instead of costing a refresh every cycle.
    Absent ``lastSeenAt`` (legacy / never-stamped) is treated as active so we never
    starve a source someone may still use; it gets stamped on its next access.
    This filter now applies only to the already-narrow "due" result set, not the
    whole table.

    ORPHAN GATE (cost-anomaly follow-up, 2026-07-15): a source with zero linked
    users (everyone who added it has since removed it) used to keep refreshing
    hourly for up to ``active_within_seconds`` (30 days) before the activity gate
    finally starved it — ``delete_user_source`` only ever drops the link row, not
    the shared META/CHAN/PROG rows. ``linkedUserCount`` is maintained by
    ``register_user_source``/``delete_user_source`` and lets us skip refreshing
    (and paying for) a source the moment it has no owners left, instead of
    waiting out the activity window. Absent (legacy rows, never counted) is
    treated as owned so we never starve a real source before it's backfilled."""
    out: list[dict[str, Any]] = []
    cutoff = now - max_age_seconds
    kwargs: dict[str, Any] = {
        "IndexName": "GSI1",
        "KeyConditionExpression": "GSI1_PK = :p AND GSI1_SK < :cut",
        "ExpressionAttributeValues": {":p": GSI1_DUE_REFRESH_PK, ":cut": _epoch_sort_key(cutoff)},
        "FilterExpression": "(attribute_not_exists(linkedUserCount) OR linkedUserCount > :zero)",
    }
    kwargs["ExpressionAttributeValues"][":zero"] = 0
    if active_within_seconds:
        kwargs["FilterExpression"] += " AND (attribute_not_exists(lastSeenAt) OR lastSeenAt > :active)"
        kwargs["ExpressionAttributeValues"][":active"] = now - active_within_seconds
    table = await ddb_shared._table()
    while len(out) < limit:
        resp = await table.query(**kwargs)
        out.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return out[:limit]


async def scan_enrich_due_sources(
    *, now: int, limit: int, active_within_seconds: int,
) -> list[dict[str, Any]]:
    """Xtream sources with VOD/series that the background POSTER-enrichment sweep should
    advance — active (opened within the window) + server-reachable. Applies only the cheap
    source-META filters; the per-source completeness check (`enrichComplete`, which lives in
    the separate CATALOG STATUS row) is done by the caller.

    GSI2 Query (cost-anomaly fix, 2026-07-15): this used to be a full-table Scan with
    FilterExpression, called every hour. GSI2 is sparse — only eligible sources (Xtream,
    has VOD/series, not client-blocked — see ``_enrich_eligible``) carry GSI2 attributes
    at all, so ``GSI2_PK = :p AND GSI2_SK > :active`` folds BOTH the eligibility check and
    the activity gate into one cheap range Query, no FilterExpression needed.

    ORPHAN GATE (cost-anomaly follow-up, 2026-07-15): same ``linkedUserCount``
    check as ``scan_due_sources`` — a source with no linked users shouldn't keep
    driving the (expensive, LLM-touching) enrichment sweep just because it's
    still active/reachable. Absent is treated as owned (legacy rows)."""
    out: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "IndexName": "GSI2",
        "KeyConditionExpression": "GSI2_PK = :p AND GSI2_SK > :active",
        "FilterExpression": "(attribute_not_exists(linkedUserCount) OR linkedUserCount > :zero)",
        "ExpressionAttributeValues": {
            ":p": GSI2_ENRICH_DUE_PK, ":active": _epoch_sort_key(now - active_within_seconds),
            ":zero": 0,
        },
    }
    table = await ddb_shared._table()
    while len(out) < limit:
        resp = await table.query(**kwargs)
        out.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return out[:limit]


async def list_user_sources(user_id: str) -> list[dict[str, Any]]:
    """Sources owned by a user."""
    table = await ddb_shared._table()
    resp = await table.query(
        KeyConditionExpression="#pk = :pk AND begins_with(#sk, :sk_prefix)",
        ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
        ExpressionAttributeValues={
            ":pk": f"IPTV#USER#{user_id}", ":sk_prefix": "SRC#",
        },
    )
    return resp.get("Items", [])


async def get_user_source_link(user_id: str, source_id: str) -> dict[str, Any] | None:
    """The user→source link row, or None. Cheap ownership check (1 GetItem) — gates
    per-source writes (e.g. quality telemetry) so a user can only report on a source
    they actually have."""
    table = await ddb_shared._table()
    resp = await table.get_item(Key={"PK": f"IPTV#USER#{user_id}", "SK": f"SRC#{source_id}"})
    return resp.get("Item")


async def scan_all_source_links() -> list[dict[str, Any]]:
    """ADMIN-only: every user→source link row across the table (SK begins_with SRC#),
    for counting users-per-source + reseller rollups. A table scan — call ONLY from the
    cached admin rollup builder (TTL'd), never on a user-facing path."""
    out: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "FilterExpression": "begins_with(SK, :sk) AND begins_with(PK, :pk)",
        "ExpressionAttributeValues": {":sk": "SRC#", ":pk": "IPTV#USER#"},
    }
    table = await ddb_shared._table()
    while True:
        resp = await table.scan(**kwargs)
        out.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return out


async def scan_all_source_metas() -> list[dict[str, Any]]:
    """ADMIN-only: every source META row (SK = META under IPTV#SRC#). For the cached
    admin quality/reseller inventory. A table scan — cached caller only."""
    out: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "FilterExpression": "SK = :meta AND begins_with(PK, :p)",
        "ExpressionAttributeValues": {":meta": "META", ":p": "IPTV#SRC#"},
    }
    table = await ddb_shared._table()
    while True:
        resp = await table.scan(**kwargs)
        out.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return out


async def register_user_source(
    user_id: str,
    source_id: str,
    *,
    label: str,
    m3u_url: str | None = None,
    xmltv_url: str | None = None,
    kind: str = "m3u",
) -> None:
    """Link a source to a user. Stores the M3U/XMLTV URLs + addedAt on the
    link row so the per-account source LIST can be rebuilt (and re-registered)
    without an extra META read. Idempotent: re-adding the same source by the
    same user just refreshes the link (addedAt preserved on first add via a
    read-before-write would add a round-trip; we accept addedAt = latest-add,
    which is fine for ordering 'most recent first')."""
    item: dict[str, Any] = {
        "PK": f"IPTV#USER#{user_id}",
        "SK": f"SRC#{source_id}",
        "sourceId": source_id,
        "label": label,
        "kind": kind,
        "addedAt": int(time.time()),
    }
    if m3u_url is not None:
        item["m3uUrl"] = m3u_url
    if xmltv_url is not None:
        item["xmltvUrl"] = xmltv_url
    table = await ddb_shared._table()
    existing = await table.get_item(Key={"PK": f"IPTV#USER#{user_id}", "SK": f"SRC#{source_id}"})
    await table.put_item(Item=item)
    if "Item" not in existing:
        # New owner — bump the shared source's linkedUserCount so the due-scan
        # (scan_due_sources / scan_enrich_due_sources) can tell "still owned by
        # someone" from "orphaned" and stop refreshing the instant the last owner
        # leaves, instead of the up-to-30-day activity-gate decay (cost-anomaly
        # follow-up, 2026-07-15). Re-adds by the same user are a no-op here.
        try:
            await table.update_item(
                Key={"PK": f"IPTV#SRC#{source_id}", "SK": "META"},
                UpdateExpression="ADD linkedUserCount :one",
                ExpressionAttributeValues={":one": 1},
            )
        except ClientError:
            log.warning("iptv_link_count_incr_failed", source_id=source_id)


def src_fav_sk(source_id: str, channel_id: str) -> str:
    return f"FAV#{source_id}#{channel_id}"


async def add_favorite(
    user_id: str, source_id: str, channel_id: str, *, name: str, logo: str | None,
) -> None:
    """Star a channel for the user (idempotent upsert on PK=IPTV#USER#{uid})."""
    item: dict[str, Any] = {
        "PK": f"IPTV#USER#{user_id}",
        "SK": src_fav_sk(source_id, channel_id),
        "sourceId": source_id,
        "channelId": channel_id,
        "name": name,
        "logo": logo,
        "addedAt": int(time.time()),
    }
    table = await ddb_shared._table()
    await table.put_item(Item=item)


async def remove_favorite(user_id: str, source_id: str, channel_id: str) -> None:
    table = await ddb_shared._table()
    await table.delete_item(
        Key={"PK": f"IPTV#USER#{user_id}", "SK": src_fav_sk(source_id, channel_id)}
    )


async def list_favorites(user_id: str) -> list[dict[str, Any]]:
    """The user's starred channels (newest first)."""
    table = await ddb_shared._table()
    resp = await table.query(
        KeyConditionExpression="#pk = :pk AND begins_with(#sk, :sk_prefix)",
        ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
        ExpressionAttributeValues={
            ":pk": f"IPTV#USER#{user_id}", ":sk_prefix": "FAV#",
        },
    )
    rows = resp.get("Items", [])
    rows.sort(key=lambda r: int(r.get("addedAt") or 0), reverse=True)
    return rows


# --- Live-event reminders -----------------------------------------------------
# Per-user "remind me when this programme airs" rows. SK is time-ordered so a
# user's reminders list comes back chronologically, and the Java reminder poller
# (which sends the at-air-time push) can range-filter by the padded start epoch.
# Auto-expire ~1h after the programme ends via DynamoDB TTL (ttlSeconds).

def src_rem_sk(start_epoch: int, channel_id: str) -> str:
    return f"REM#{int(start_epoch):010d}#{channel_id}"


# A SINGLE "due index" partition holds every pending reminder, keyed by padded
# start epoch so the Java reminder poller can range-QUERY the next minute's
# reminders (one query) instead of SCANNING the whole single table every minute.
# The poller deletes each index row as it fires it (idempotency); the per-user
# row + TTL handle CRUD + cleanup.
_REM_DUE_PK = "REMINDERS#PENDING"


def rem_due_sk(start_epoch: int, user_id: str, channel_id: str) -> str:
    return f"{int(start_epoch):010d}#{user_id}#{channel_id}"


async def add_reminder(
    user_id: str, *, source_id: str, channel_id: str, stream_id: str | None,
    title: str, start_epoch: int, stop_epoch: int, logo: str | None,
) -> None:
    ttl = int(stop_epoch) + 3600  # DynamoDB TTL: drop ~1h after it ends
    per_user: dict[str, Any] = {
        "PK": f"IPTV#USER#{user_id}",
        "SK": src_rem_sk(start_epoch, channel_id),
        "sourceId": source_id,
        "channelId": channel_id,
        "streamId": stream_id or "",
        "title": title,
        "startEpoch": int(start_epoch),
        "stopEpoch": int(stop_epoch),
        "logo": logo or "",
        "addedAt": int(time.time()),
        "ttl": ttl,  # native DynamoDB TTL attribute
    }
    due_index: dict[str, Any] = {
        "PK": _REM_DUE_PK,
        "SK": rem_due_sk(start_epoch, user_id, channel_id),
        "userId": user_id,
        "title": title,
        "startEpoch": int(start_epoch),
        "stopEpoch": int(stop_epoch),
        "ttl": ttl,  # native DynamoDB TTL attribute
    }
    table = await ddb_shared._table()
    await table.put_item(Item=per_user)
    await table.put_item(Item=due_index)


async def remove_reminder(user_id: str, start_epoch: int, channel_id: str) -> None:
    table = await ddb_shared._table()
    await table.delete_item(
        Key={"PK": f"IPTV#USER#{user_id}", "SK": src_rem_sk(start_epoch, channel_id)}
    )
    await table.delete_item(
        Key={"PK": _REM_DUE_PK, "SK": rem_due_sk(start_epoch, user_id, channel_id)}
    )


async def list_reminders(user_id: str) -> list[dict[str, Any]]:
    """The user's upcoming reminders (soonest first), dropping any that already
    ended (TTL clears them eventually; this hides them immediately)."""
    table = await ddb_shared._table()
    resp = await table.query(
        KeyConditionExpression="#pk = :pk AND begins_with(#sk, :sk_prefix)",
        ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
        ExpressionAttributeValues={":pk": f"IPTV#USER#{user_id}", ":sk_prefix": "REM#"},
    )
    now = int(time.time())
    rows = [r for r in resp.get("Items", []) if int(r.get("stopEpoch") or 0) > now - 1800]
    rows.sort(key=lambda r: int(r.get("startEpoch") or 0))
    return rows


async def delete_user_source(user_id: str, source_id: str) -> None:
    """Unlink a source from a user (delete the SRC# link row ONLY).

    The shared ``IPTV#SRC#{source_id}`` META/CHAN/PROG rows are deterministic
    by URL hash and may be shared by other users, so we never delete them here.
    We do decrement ``linkedUserCount`` so the due-scan stops refreshing (and
    the enrich-sweep stops touching) this source the moment its last owner
    leaves — orphan META/CHAN/PROG rows still just age out via TTL / a future
    GC sweep, but they stop costing anything the instant they're unowned.

    The decrement is guarded (``linkedUserCount > 0``) so it can never go
    negative: a source whose counter predates this instrumentation (absent
    attribute, e.g. legacy links never counted) just leaves the attribute
    absent rather than swinging to -1 — absent is treated as "owned" by the
    due-scan filters, so we never wrongly starve a source that still has real
    owners just because one removal raced ahead of a backfill. Run
    ``scripts/backfill_linked_user_count.py`` once to seed accurate counts for
    pre-existing links; after that, every add/remove keeps the counter exact."""
    table = await ddb_shared._table()
    existing = await table.get_item(Key={"PK": f"IPTV#USER#{user_id}", "SK": f"SRC#{source_id}"})
    await table.delete_item(
        Key={"PK": f"IPTV#USER#{user_id}", "SK": f"SRC#{source_id}"}
    )
    if "Item" in existing:
        try:
            await table.update_item(
                Key={"PK": f"IPTV#SRC#{source_id}", "SK": "META"},
                UpdateExpression="ADD linkedUserCount :neg",
                ConditionExpression="attribute_exists(PK) AND linkedUserCount > :zero",
                ExpressionAttributeValues={":neg": -1, ":zero": 0},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                log.warning("iptv_link_count_decr_failed", source_id=source_id)
