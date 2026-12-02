"""Owned-catalog indexer — resolve a user's VOD/series library to TMDB ids.

Runs as a BOUNDED, RESUMABLE chunk so a 3000-title catalog indexes across several
refreshes without ever blocking a request or burning the platform AI budget:

  - A cursor (per source, in CATALOG STATUS) marks how far the current pass got.
  - Each call processes the next ``budget`` titles, capped by a wall-clock
    ``deadline`` too — whichever comes first. The cursor persists; the next
    refresh continues. When the cursor reaches the end, stale rows (titles the
    provider dropped) are pruned and the cursor resets for the next full pass.
  - Resolution reuses the GLOBAL cache (``service.resolve_and_cache``): a title
    another user already resolved is a single DDB read; provider tmdb ids (in the
    stream list) are exact + free; only the genuinely-unknown tail hits TMDB
    search / the AI matcher. Bounded concurrency keeps TMDB well under its rate.

Best-effort throughout: any failure logs + returns progress, never raises into
the refresh path.
"""

from __future__ import annotations

import asyncio
import time

from hearqa_ai.enrichment import catalog_store, service, store
from hearqa_ai.iptv.cache import get_source_meta
from hearqa_ai.iptv.genre import classify_groups
from hearqa_ai.iptv.vod_dedupe import dedupe_vod_items
from hearqa_ai.iptv.xtream import (
    XtreamCreds,
    fetch_series,
    fetch_series_categories,
    fetch_vod_categories,
    fetch_vod_streams,
    parse_vod_items,
)
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_RESOLVE_CONCURRENCY = 6
# Defaults: a snappy chunk on connect, a bigger one on the cron refresh.
DEFAULT_BUDGET = 150
DEFAULT_DEADLINE_SECONDS = 8.0
# Bumped whenever the ORDER of `_owned_titles` changes (the cursor is an index into
# that list). A mismatch resets the cursor so the new ordering takes effect for
# every existing source on its next pass. v2 = movies+series INTERLEAVED (was: all
# movies, then all series — which starved series behind a huge movie catalog).
_LAYOUT_VERSION = 2
# Per-chunk cap on the PROACTIVE ENRICHMENT backfill — bounds the TMDB details +
# Nova-Micro cinematic-profile + Titan embed calls a single chunk can fire. Kept
# conservative (cost + provider pacing); the wall-clock sub-deadline usually bites
# first, and the cron drains the rest across passes. Popular titles are cache hits.
_ENRICH_CHUNK_CAP = 12
_ENRICH_CONCURRENCY = 3  # gentler than resolve (each enrich = TMDB + LLM + embed)
# PRIORITIZED-EAGER + LAZY-TAIL: eagerly enrich only the most-recently-added slice the
# Home/VOD rails actually read (`catalog_service._CATEGORY_SLICE=300`, + buffer), capped
# per USER. The long tail beyond this enriches LAZILY when a title is opened
# (`service.enrich` on a cache-miss). On a huge catalog (e.g. 18k titles) this bounds
# onboarding Bedrock volume to ~this many titles (~$0.05) instead of the whole library
# (~$1 + hours) WITHOUT thinning the rails — they only ever show the recent slice.
_EAGER_ENRICH_TARGET = 500
# BACKGROUND full-catalog poster sweep (skip_embed=True → TMDB-only, no Bedrock): can go
# wider + more concurrent than the interactive head because each enrich is a cheap, free
# TMDB details fetch, not an LLM call.
_BG_ENRICH_CHUNK_CAP = 60
_BG_ENRICH_CONCURRENCY = 8


async def _backfill_enrichment(
    user_id: str, region: str | None, started: float, deadline_seconds: float,
    *,
    head_target: int | None = _EAGER_ENRICH_TARGET,
    chunk_cap: int = _ENRICH_CHUNK_CAP,
    enrich_cursor: int = 0,
    skip_embed: bool = False,
    concurrency: int = _ENRICH_CONCURRENCY,
) -> tuple[int, int, bool, int]:
    """Enrich cold owned titles (TMDB details + facet/poster; embed too unless skip_embed).
    Returns ``(enriched_count, new_enrich_cursor, wrapped, owned_total)``.

    - INTERACTIVE head (``head_target`` set, the connect default): enriches the cold titles in
      the recent HEAD only (what the rails read), with the Bedrock embed — a small bounded
      set. `enrich_cursor`/wrapped are ignored (returned as-is).
    - BACKGROUND full sweep (``head_target=None``): pages the WHOLE catalog by `enrich_cursor`
      in windows of `chunk_cap`, `skip_embed=True` (poster only, no Bedrock), so a huge library
      fills every poster cheaply. `wrapped` = a full pass completed (cursor back to 0).
    - Idempotent + globally amortized: skips any title already enriched anywhere (facet row
      present). Bounded by `chunk_cap`, `concurrency`, and the shared wall-clock deadline.
    - Best-effort: one failing/unmatchable title never fails the pass."""
    try:
        owned = await catalog_store.list_owned(user_id)  # newest-first (added_at desc)
    except Exception:
        return 0, enrich_cursor, False, 0
    owned_total = len(owned)
    wrapped = False
    if head_target is None:
        # Full sweep: a fixed-size window from the cursor, so every cold title in it is
        # enriched (window == cap) and none is skipped; advance past the window.
        if enrich_cursor >= owned_total:
            enrich_cursor = 0
        window = owned[enrich_cursor: enrich_cursor + chunk_cap]
        new_cursor = enrich_cursor + len(window)
        if new_cursor >= owned_total:
            new_cursor, wrapped = 0, True
    else:
        window = owned[:head_target]
        new_cursor = enrich_cursor
    if not window:
        return 0, new_cursor, wrapped, owned_total
    try:
        facets = await store.get_items([(store.title_pk(o['tmdb_id'], o['media_type']), "META") for o in window])
    except Exception:
        return 0, new_cursor, wrapped, owned_total
    cold = [o for o in window if (store.title_pk(o['tmdb_id'], o['media_type']), "META") not in facets][:chunk_cap]
    if not cold:
        return 0, new_cursor, wrapped, owned_total

    # enrich() needs a concrete region → TMDB language. A country-LESS source gets a
    # NEUTRAL default (US → en-US), never Portuguese (overfit to the first source).
    lang_region = region or "US"
    sem = asyncio.Semaphore(concurrency)
    count = {"v": 0}

    async def _one(o: dict) -> None:
        if time.monotonic() - started > deadline_seconds:
            return
        async with sem:
            if time.monotonic() - started > deadline_seconds:
                return
            try:
                enr = await service.enrich(
                    o.get("name") or "", year=None,
                    kind=o.get("media_type") or "movie",
                    source_tmdb_id=int(o["tmdb_id"]), region=lang_region,
                    skip_embed=skip_embed,
                )
                if enr:
                    count["v"] += 1
            except Exception:
                return

    await asyncio.gather(*[_one(o) for o in cold])
    return count["v"], new_cursor, wrapped, owned_total


def _interleave(movies: list[dict], series: list[dict]) -> list[dict]:
    """Proportional round-robin merge of the two kinds so BOTH index from cursor 0.

    The old ``movies + series`` concatenation put every movie ahead of every series,
    so on a large catalog (e.g. 18k titles) the bounded, resumable cursor spent all
    its passes on movies and NEVER reached the series tail — the home showed zero
    series. Interleaving by fractional progress means a source that is 70% movies /
    30% series yields ~that ratio at every cursor position, so series appear as soon
    as the first chunks resolve. Deterministic (both input lists are stable-ordered
    from the provider), so the cursor stays a valid index across passes."""
    nm, ns = len(movies), len(series)
    if not ns:
        return movies
    if not nm:
        return series
    out: list[dict] = []
    im = is_ = 0
    while im < nm or is_ < ns:
        # Pick whichever kind is furthest BEHIND its proportional position.
        if is_ >= ns or (im < nm and (im / nm) <= (is_ / ns)):
            out.append(movies[im]); im += 1
        else:
            out.append(series[is_]); is_ += 1
    return out


async def _adult_category_ids(creds: XtreamCreds) -> set[str]:
    """The set of provider category ids (movies + series) that are adult — via the SAME AI
    classifier (`classify_groups`, any language, cached) the Movies/Series browse pages use.
    Stamped onto the owned rows so the Home rails honour the browse SafeSearch setting.
    Best-effort: an empty set (categories/classify unavailable) just means nothing is
    flagged (fail-open to the existing behaviour)."""
    try:
        vod_cats, series_cats = await asyncio.gather(
            fetch_vod_categories(creds), fetch_series_categories(creds),
        )
    except Exception:
        return set()
    cats = [*(vod_cats or []), *(series_cats or [])]
    try:
        verdicts = await classify_groups(
            [str(c.get("category_name") or "") for c in cats if c.get("category_id")])
    except Exception:
        verdicts = {}
    out: set[str] = set()
    for c in cats:
        cid = str(c.get("category_id") or "")
        if cid and verdicts.get(str(c.get("category_name") or ""), ("", False))[1]:
            out.add(cid)
    return out


async def _owned_titles(creds: XtreamCreds) -> list[dict]:
    """The combined movie + series list (stable, INTERLEAVED order for the cursor).
    Both calls hit the 6h in-memory VOD cache after the first fetch per container."""
    movies_raw, series_raw = await asyncio.gather(
        fetch_vod_streams(creds), fetch_series(creds),
    )
    # Dedupe so a movie with 3 provider copies is resolved ONCE, not 3×.
    movies = dedupe_vod_items(parse_vod_items(movies_raw, is_series=False))
    series = dedupe_vod_items(parse_vod_items(series_raw, is_series=True))
    # Interleave (not concatenate) so series aren't starved behind the movie catalog.
    return _interleave(movies, series)


async def index_catalog_chunk(
    user_id: str,
    source_id: str,
    creds: XtreamCreds,
    *,
    budget: int = DEFAULT_BUDGET,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    region: str | None = None,
    full_enrich: bool = False,
) -> dict:
    """Resolve + persist the next chunk of this user's owned catalog. Returns a
    small progress dict; never raises.

    ``full_enrich=True`` (the background sweep) enriches the WHOLE catalog's posters over
    time via a paged enrich cursor + skip_embed (cheap TMDB-only), instead of only the
    recent 500-title head — so no title stays a black placeholder. Interactive callers
    (connect/force-refresh/manual) keep ``full_enrich=False`` = the fast capped head.

    ``region`` (the source's country) drives the TMDB search LANGUAGE so a
    localized catalog (e.g. a Brazilian line with Portuguese titles) matches.
    Falls back to the country stored on the source meta."""
    started = time.monotonic()
    if not region:
        try:
            meta = await get_source_meta(source_id)
            region = str((meta or {}).get("country") or "") or None
        except Exception:
            region = None
    # ⚠️ OS DOIS RETORNOS ABAIXO PRECISAM DIZER `enrich_complete`, E A FALTA
    # DELA FAZIA O CRON GIRAR EM FALSO POR 25 SEGUNDOS.
    #
    # O laço de `/internal/enrich-due` (`router.py`) sai por:
    #
    #     if res.get("done") and res.get("enrich_complete"):
    #         break
    #
    # Sem a chave, `.get` devolve `None`, o `break` nunca dispara, e o `while`
    # roda até o `src_deadline` de 25 s rebuscando a MESMA lista de VOD a cada
    # volta. O retorno normal (no fim desta função) sempre a inclui — só estes
    # dois atalhos não incluíam.
    #
    # ⚠️ E ISSO CASTIGAVA JUSTAMENTE A FONTE PEQUENA. Uma fonte live-only ou
    # sem VOD é exatamente a que cai aqui: ela consumia 25 s dos 75 s da
    # varredura para não fazer nada, e com três dessas o orçamento inteiro
    # acabava antes de alcançar as fontes que REALMENTE precisavam enriquecer.
    #
    # `True` é a resposta honesta nos dois casos: não há nada aqui para
    # enriquecer, então insistir nesta fonte agora não muda nada. A distinção
    # entre "falhou ao buscar" e "catálogo vazio" fica no log, não no laço — a
    # próxima varredura (3 h) tenta de novo de qualquer forma.
    try:
        combined = await _owned_titles(creds)
    except Exception:
        log.warning("catalog_index_fetch_failed", source_id=source_id, exc_info=True)
        return {"total": 0, "cursor": 0, "matched": 0, "done": True,
                "enrich_complete": True}

    total = len(combined)
    if total == 0:
        return {"total": 0, "cursor": 0, "matched": 0, "done": True,
                "enrich_complete": True}

    # Provider adult categories → each owned row gets an isAdult flag so the Home rails can
    # honour the browse SafeSearch setting (best-effort; empty = nothing flagged).
    adult_cids = await _adult_category_ids(creds)

    status = await catalog_store.get_status(user_id, source_id) or {}
    # The cursor is an index into `_owned_titles`' order. If that order changed
    # (layout bump), the old cursor points at the wrong titles — restart the pass so
    # the new (interleaved) order takes effect. Owned rows stay put until the fresh
    # pass completes + prunes, so nothing disappears mid-migration.
    if int(status.get("layout") or 1) != _LAYOUT_VERSION:
        status = {}
    cursor = int(status.get("cursor") or 0)
    if cursor >= total:
        cursor = 0
    # A new pass (cursor at 0) gets a fresh generation stamp for the prune sweep.
    gen = int(time.time()) if cursor == 0 else int(status.get("gen") or int(time.time()))

    end = min(cursor + max(1, budget), total)
    chunk = combined[cursor:end]

    sem = asyncio.Semaphore(_RESOLVE_CONCURRENCY)
    deadline_hit = {"v": False}

    async def _process(item: dict) -> bool | None:
        # None  = SKIPPED (deadline hit before we got to it) → cursor must NOT pass it.
        # False = processed, no TMDB match. True = processed + matched.
        # The None/False distinction is load-bearing: `processed` below counts only
        # non-None results, so a chunk cut short by the wall-clock resumes exactly at
        # the first un-processed title instead of skipping the rest of the chunk.
        if deadline_hit["v"]:
            return None
        async with sem:
            if time.monotonic() - started > deadline_seconds:
                deadline_hit["v"] = True
                return None
            kind = item.get("kind") or "movie"            # provider axis
            media_kind = "tv" if kind == "series" else "movie"  # TMDB axis hint
            try:
                resolved = await service.resolve_and_cache(
                    item.get("name") or "",
                    kind=media_kind,
                    source_tmdb_id=item.get("tmdb_id"),
                    region=region,
                )
            except Exception:
                return False
            if not resolved:
                return False
            tmdb_id, media_type = resolved
            await catalog_store.put_owned(
                user_id,
                tmdb_id=tmdb_id, media_type=media_type, kind=kind,
                source_id=source_id, play_id=str(item.get("id") or ""),
                name=item.get("name") or "", icon=item.get("icon"),
                ext=item.get("ext"), gen=gen,
                is_adult=str(item.get("category_id") or "") in adult_cids,
            )
            return True

    results = await asyncio.gather(*[_process(it) for it in chunk])
    matched = sum(1 for r in results if r)

    # PROACTIVE, PRIORITIZED enrichment: enrich the cold titles in the user's most-recent
    # rail slice (what the Home/VOD rails read), capped per user — NOT the whole library.
    # The tail enriches lazily on first view. Shares the chunk deadline (never delays cursor
    # advance); cron drains the recent head across passes; already-enriched titles are
    # skipped (globally amortized). Best-effort.
    enriched = 0
    enrich_cursor = int(status.get("enrichCursor") or 0)
    enrich_extra: dict = {}
    try:
        if full_enrich:
            # BACKGROUND: page the whole catalog's posters (TMDB-only, no Bedrock).
            enriched, enrich_cursor, wrapped, owned_total = await _backfill_enrichment(
                user_id, region, started, deadline_seconds,
                head_target=None, chunk_cap=_BG_ENRICH_CHUNK_CAP,
                enrich_cursor=enrich_cursor, skip_embed=True, concurrency=_BG_ENRICH_CONCURRENCY,
            )
            enrich_extra["enrichCursor"] = enrich_cursor
            if wrapped:  # a full pass completed → recompute authoritative coverage (once/pass)
                try:
                    owned_all = await catalog_store.list_owned(user_id)
                    ids = [(int(o["tmdb_id"]), o["media_type"]) for o in owned_all if o.get("tmdb_id")]
                    ec = await store.count_enriched(ids)
                    enrich_extra.update({
                        "enrichedCount": ec, "ownedCount": len(ids),
                        "enrichComplete": len(ids) > 0 and ec >= len(ids),
                    })
                except Exception:
                    pass
        else:
            # INTERACTIVE: the recent head only, with the embed (small bounded set).
            enriched, _, _, _ = await _backfill_enrichment(user_id, region, started, deadline_seconds)
    except Exception:
        log.warning("catalog_index_enrich_backfill_failed", source_id=source_id, exc_info=True)

    # Advance the cursor to where the deadline actually stopped us, so we resume
    # exactly there rather than skipping the un-processed tail of the chunk.
    processed = len(chunk) if not deadline_hit["v"] else sum(1 for r in results if r is not None)
    new_cursor = cursor + (len(chunk) if not deadline_hit["v"] else processed)
    done = new_cursor >= total

    prior_matched = int(status.get("matchedRunning") or 0) if cursor > 0 else 0
    prior_enriched = int(status.get("enrichedRunning") or 0) if cursor > 0 else 0
    new_status: dict = {
        "cursor": 0 if done else new_cursor,
        "gen": gen,
        "total": total,
        "matchedRunning": prior_matched + matched,
        # Hint only (under-counts titles enriched by other users; re-walks re-count) —
        # Source Health computes the authoritative coverage from the global facet rows.
        "enrichedRunning": prior_enriched + enriched,
        "lastIndexedAt": int(time.time()),
        "layout": _LAYOUT_VERSION,
        # Carry forward the background poster-sweep progress (put_status replaces the row).
        "enrichCursor": enrich_cursor,
    }
    for k in ("enrichedCount", "ownedCount", "enrichComplete", "lastEnrichAt"):
        if k in status:
            new_status[k] = status[k]
    if matched > 0:                       # new titles resolved → the sweep must re-check coverage
        new_status["enrichComplete"] = False
    new_status.update(enrich_extra)       # a just-computed wrap coverage (may re-set complete=True)
    if full_enrich:
        new_status["lastEnrichAt"] = int(time.time())
    await catalog_store.put_status(user_id, source_id, new_status)

    pruned = 0
    if done:
        try:
            pruned = await catalog_store.prune_stale(user_id, source_id, gen)
        except Exception:
            log.warning("catalog_index_prune_failed", source_id=source_id, exc_info=True)

    log.info(
        "catalog_index_chunk", source_id=source_id, total=total,
        cursor=new_cursor, matched=matched, enriched=enriched, done=done, pruned=pruned,
        enrich_cursor=enrich_cursor, enrich_complete=bool(new_status.get("enrichComplete")),
    )
    return {
        "total": total, "cursor": 0 if done else new_cursor, "matched": matched,
        "done": done, "enriched": enriched,
        "enrich_complete": bool(new_status.get("enrichComplete")),
    }


async def index_catalog_safe(
    user_id: str, source_id: str, creds: XtreamCreds, *, budget: int, deadline_seconds: float,
    region: str | None = None,
) -> None:
    """Fire-and-forget wrapper used from the refresh path — swallows everything so
    indexing can never affect connect/refresh."""
    try:
        await index_catalog_chunk(
            user_id, source_id, creds, budget=budget, deadline_seconds=deadline_seconds, region=region,
        )
    except Exception:
        log.warning("catalog_index_failed", source_id=source_id, exc_info=True)
