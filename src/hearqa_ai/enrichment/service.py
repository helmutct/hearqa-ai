"""Enrichment orchestrator — lazy + globally cached.

`enrich(raw_title, …)` is the one entry point. It (1) checks the resolution
cache, (2) resolves the title→tmdb_id once (Tier 0/1/2), (3) returns the GLOBAL
enrichment if another user/source already fetched it, else (4) fetches TMDB once
and stores it + the graph edges. So a given title costs a real lookup at most
ONCE across the whole platform, and the result survives every channel refresh.
"""

from __future__ import annotations

import hashlib

from hearqa_ai.enrichment import cinematic_profile, matcher, store, title_embed, tmdb_api
from hearqa_ai.enrichment.normalize import dedupe_key
from hearqa_ai.enrichment.schemas import TitleEnrichment
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Bump when the resolver LOGIC changes so the global resolution cache (incl.
# poisoned negatives) is invalidated and titles re-resolve. v2 = localized
# (per-region-language) matching — previously everything searched en-US, so a
# non-English catalog cached thousands of false negatives that must be cleared.
# v5 = key by dedupe_key (strips quality/codec/language tags but KEEPS numbers) so
# quality variants ("X 1080p"/"X HDTV x264") share ONE resolution + one TMDB search,
# while sequels ("X" vs "X Part II") stay distinct — consistent with the VOD-dedupe layer.
_RESOLVER_VERSION = "v5"

# Country (ISO-2) → TMDB language tag, so a catalog's titles are searched in the
# language they're actually written in. Default en-US.
_REGION_LANG = {
    "BR": "pt-BR", "PT": "pt-PT", "ES": "es-ES", "MX": "es-MX", "AR": "es-AR",
    "CO": "es-CO", "CL": "es-CL", "FR": "fr-FR", "DE": "de-DE", "AT": "de-DE",
    "IT": "it-IT", "US": "en-US", "GB": "en-GB", "IE": "en-IE", "IN": "hi-IN",
    "JP": "ja-JP", "KR": "ko-KR", "CN": "zh-CN", "TW": "zh-TW", "TR": "tr-TR",
    "NL": "nl-NL", "PL": "pl-PL", "RU": "ru-RU", "SE": "sv-SE", "NO": "nb-NO",
    "DK": "da-DK", "FI": "fi-FI", "GR": "el-GR", "RO": "ro-RO",
}


def language_for_region(region: str | None) -> str:
    return _REGION_LANG.get((region or "").upper(), "en-US")


def _hash(raw: str) -> str:
    # dedupe_key strips quality/codec/language tags but keeps numbers/years, so
    # quality variants collapse to one key while sequels stay distinct. Fall back to
    # the plain-normalized title if dedupe_key strips everything (an all-tags string).
    key = dedupe_key(raw or "") or " ".join((raw or "").lower().split())
    return hashlib.sha256(f"{_RESOLVER_VERSION}:{key}".encode()).hexdigest()


async def resolve_and_cache(
    raw_title: str,
    *,
    year: str | None = None,
    kind: str | None = None,
    source_tmdb_id: int | None = None,
    region: str | None = None,
) -> tuple[int, str] | None:
    """Resolve a raw title → (tmdb_id, media_type), GLOBALLY cached — the cheap
    half of enrichment (no TMDB details fetch). A title another user already
    resolved is a single DDB read; a junk/no-match is cached negative so it isn't
    re-searched. This is the per-title workhorse for the owned-catalog indexer,
    which needs only the id mapping, not the full metadata blob.

    ``region`` (the source's country) selects the TMDB search language so a
    localized catalog matches. The resolution cache is keyed by title only (the
    mapping is language-independent once resolved), so cross-user cache hits
    still work."""
    if not (raw_title or "").strip():
        return None
    title_hash = _hash(raw_title)
    cached = await store.get_cached_resolution(title_hash)
    if cached == "negative":
        return None
    if isinstance(cached, tuple):
        return cached
    resolved = await matcher.resolve(
        raw_title, year=year, kind=kind, source_tmdb_id=source_tmdb_id,
        language=language_for_region(region),
    )
    if not resolved:
        await store.cache_negative(title_hash)  # don't re-resolve junk every time
        return None
    tmdb_id, media_type = resolved
    await store.cache_resolution(title_hash, tmdb_id, media_type)
    return tmdb_id, media_type


async def enrich(
    raw_title: str,
    *,
    year: str | None = None,
    kind: str | None = None,
    source_tmdb_id: int | None = None,
    region: str = "US",
    skip_embed: bool = False,
) -> TitleEnrichment | None:
    """Enrichment for a title, or None (an honest no-match — never a wrong one).

    ``region`` defaults to a NEUTRAL "US" (→ en-US), not "BR": a caller that omits
    the source's real country must not get Portuguese matching by default (that was
    an overfit to the first registered source). Callers with a known country pass it.

    ``skip_embed=True`` writes the POSTER/facet (TMDB-only — fast + free) but DEFERS the
    Bedrock cinematic profile + Titan embed (which only power 'More like this', not the
    card). Used by the background poster-coverage sweep so a full catalog fills its
    posters cheaply; the embed backfills lazily on first open (ensure_title_embed runs
    on the cache-hit path too)."""
    resolved = await resolve_and_cache(
        raw_title, year=year, kind=kind, source_tmdb_id=source_tmdb_id, region=region,
    )
    if not resolved:
        return None
    tmdb_id, media_type = resolved
    lang = language_for_region(region)

    # Global enrichment cache, PER LANGUAGE (another user/source may have fetched
    # this title in this language already).
    enr = await store.get_enrichment(tmdb_id, media_type, lang)
    if enr and skip_embed:
        return enr                    # poster already cached; embed deferred to lazy open
    if enr:
        # Backfill the content embedding on the cache-HIT path too. Titles enriched
        # before embeddings existed are cached, so the fresh-fetch embed below never runs
        # for them → they carry no similarity vector forever, and "More like this" can't
        # rank by style (the obscure/old-title gap). ensure_title_embed is idempotent
        # (skips when the vector is present + text unchanged), so this is a cheap no-op
        # once a title is embedded; the first view of a stale title lazily backfills it
        # AND generates its cinematic profile.
        await ensure_title_embed(enr)
        return enr

    # Fetch TMDB once for this language + persist (enrichment + graph edges). Pure
    # TMDB — no LLM here (the only AI is the title→id matcher fallback above, whose
    # cache is language-independent, so localization adds zero AI calls).
    enr = await tmdb_api.fetch_details(tmdb_id, media_type, region, lang)
    if not enr:
        return None
    await store.save_enrichment(enr, _hash(raw_title), lang)   # writes the POSTER/facet
    if not skip_embed:
        await ensure_title_embed(enr)                          # Bedrock — deferred for the sweep
    log.info("enrich_fetched", tmdb_id=tmdb_id, media_type=media_type, title=enr.title[:40])
    return enr


async def ensure_title_embed(enr: TitleEnrichment) -> None:
    """Resolve the cinematic profile (cached; the LLM 'understanding-of-cinema' layer —
    movement/mood/style the broad genre misses), fold it into the content-embed text, and
    (re)write the vector ONLY when that text changed. Idempotent + best-effort. This is the
    single place that composes profile + embed + store, so `title_embed` and
    `cinematic_profile` stay decoupled (they'd otherwise import-cycle through the store).
    Called on every enrich (fresh + cache-hit) and by the catalog indexer's backfill."""
    try:
        profile = await cinematic_profile.get_or_make(enr)
        ptext = cinematic_profile.profile_embed_text(profile)
        text = title_embed.build_embed_text(enr, ptext)
        if not text:
            return
        th = title_embed.text_hash(text)
        existing = await store.get_title_embed(enr.tmdb_id, enr.media_type)
        if existing is not None and existing[1] == th:
            return  # vector already reflects this exact text (+ profile) — skip
        attrs = await title_embed.embed_vector(text, th)
        if attrs:
            await store.put_title_embed(enr.tmdb_id, enr.media_type, attrs)
    except Exception:
        log.warning("title_embed_seam_failed", tmdb_id=enr.tmdb_id, exc_info=True)
