"""Resolve a raw title → a TMDB (id, media_type), or None.

Tiered, cheapest + most deterministic first, and CONFIDENCE-GATED so a miss is
preferred over a wrong match:
  0. The source already gave a tmdb_id (good Xtream) → trust it.
  1. Normalize + TMDB search; accept only on a strong title (+ year) match.
  2. AI clean the messy string, retry the search — gated to the hard tail only.
"""

from __future__ import annotations

from hearqa_ai.enrichment import tmdb_api
from hearqa_ai.enrichment.ai_match import ai_judge
from hearqa_ai.enrichment.normalize import (
    light_clean,
    looks_like_channel,
    normalize_title,
    title_similarity,
)
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Accept a search hit only above this title similarity; a present year must match
# within ±1. Tuned to avoid false positives (the costly failure mode).
_MIN_SIMILARITY = 0.82


def _confident(clean_title: str, year: str | None, hit: dict) -> bool:
    # Compare against BOTH the localized title (returned when we search in the
    # catalog's language) AND the original title. A Brazilian provider title
    # ("A Origem") matches the localized TMDB title; an English-named entry
    # matches via original_title. Either ≥ threshold is a confident match.
    candidates = [
        hit.get("title") or hit.get("name") or "",
        hit.get("original_title") or hit.get("original_name") or "",
    ]
    if max((title_similarity(clean_title, c) for c in candidates if c), default=0.0) < _MIN_SIMILARITY:
        return False
    if year:
        date = hit.get("release_date") or hit.get("first_air_date") or ""
        hit_year = date[:4]
        if hit_year and abs(int(year) - int(hit_year)) > 1:
            return False
    return True


async def _best(clean: str, year: str | None, kind: str | None, language: str) -> dict | None:
    results = await tmdb_api.search(clean, year=year, kind=kind, language=language)
    return results[0] if results else None


async def resolve(
    raw_title: str,
    *,
    year: str | None = None,
    kind: str | None = None,
    source_tmdb_id: int | None = None,
    language: str = "en-US",
) -> tuple[int, str] | None:
    """(tmdb_id, media_type) or None. None = leave UNMATCHED (never a wrong match).

    ``language`` (derived from the source's country) makes localized catalogs —
    e.g. a Brazilian line whose titles are in Portuguese — match their TMDB
    entries, instead of only titles whose name happens to look English."""
    # Tier 0 — the source already resolved it.
    if source_tmdb_id:
        return source_tmdb_id, (kind if kind in ("movie", "tv") else "movie")

    # Live channels aren't titles — don't even search.
    if looks_like_channel(raw_title):
        return None

    clean, found_year = normalize_title(raw_title)

    # Tier 1 — deterministic fast path (the cheap, common case): a strong
    # title+year match on the cleaned query is accepted with no LLM call.
    if clean and len(clean) >= 2:
        hit = await _best(clean, found_year or year, kind, language)
        if hit and _confident(clean, found_year or year, hit):
            return hit["id"], hit["media_type"]

    # Tier 2 — LLM JUDGE over candidates (the robust tail). Search with a GENTLE
    # clean of the RAW title (numbers/years kept) so localized / tagline / sequel
    # / number titles surface candidates the deterministic path destroyed, then
    # let the LLM pick the right one (or none). This replaces brittle
    # regex-cleanup + similarity-threshold heuristics.
    query = light_clean(raw_title) or clean
    if not query or len(query) < 2:
        return None
    candidates = await tmdb_api.search(query, year=None, kind=kind, language=language)
    chosen = await ai_judge(raw_title, candidates)
    if chosen:
        for c in candidates:
            if int(c.get("id") or 0) == chosen:
                mt = c.get("media_type") or (kind if kind in ("movie", "tv") else "movie")
                log.info("enrich_resolved_via_judge", raw=raw_title[:50], tmdb_id=chosen)
                return chosen, mt
    return None
