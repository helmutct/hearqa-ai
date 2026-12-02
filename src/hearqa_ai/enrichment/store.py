"""DynamoDB store for the GLOBAL, refresh-proof enrichment graph.

Keyed by CONTENT identity (media_type + tmdb_id), never by a volatile channel/stream
id — so it's shared across all users/sources and survives channel refreshes untouched.

  TITLE#{movie|tv}#{tmdbId}  SK=META         → the enrichment (JSON blob + flat str fields)
  TITLEKEY#{hash}      SK=META               → resolution cache (raw title → tmdb_id, or a
                                               TTL'd negative so we don't re-resolve junk)
  PERSON#{pid}         SK=META               → person node (name, photo)
  PERSON#{pid}         SK=TITLE#{movie|tv}#{tmdbId}  → REVERSE edge → "all titles with this actor"
  COLLECTION#{cid}     SK=META               → franchise node
  COLLECTION#{cid}     SK=TITLE#{movie|tv}#{tmdbId}  → franchise member → "rest of the franchise"

The reverse PERSON→TITLE / COLLECTION→TITLE edges are the adjacency-list graph
pattern: one Query traverses them, no scan/join, no graph DB. Only string/int
attrs are written at top level (floats live inside the JSON blob) to avoid the
boto3 float→Decimal rejection.

IMPORTANT — the media_type namespace: TMDB numbers movies and TV shows in
INDEPENDENT sequences, so a movie and a TV show can (and often do) share the
SAME numeric id (e.g. movie 1911 = "The 13th Warrior", tv 1911 = "Bones" — two
unrelated titles). Every content-identity key in this module MUST therefore be
(media_type, tmdb_id), never the bare tmdb_id — a bare-id key silently collides
two different titles onto one row (wrong poster/genre bleed, and duplicate-
looking cards wherever both are iterated from an `ids` list built from a
mixed-kind source, e.g. the owned catalog).
"""

from __future__ import annotations

import json
import time

from hearqa_ai.enrichment.schemas import TitleEnrichment
from hearqa_ai.enrichment.title_embed import EMBED_DIMS
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import (
    get_item,
    get_items,
    put_item,
    put_items,
    query_by_pk_with_sk_prefix,
)

log = get_logger(__name__)

NEG_TTL_SECONDS = 30 * 24 * 3600  # re-try a "no match" after 30 days (TMDB grows)


def norm_media_type(media_type: str | None) -> str:
    """Canonical TMDB axis: "tv" or "movie" (never "series" — that's the provider-
    facing `kind` word; callers sometimes pass it interchangeably, so normalize)."""
    return "tv" if (media_type or "").strip().lower() in ("tv", "series") else "movie"


def title_pk(tmdb_id: int, media_type: str) -> str:
    """Public: the GLOBAL title partition key, namespaced by media_type (see module
    docstring — a movie and a TV show can share the same numeric tmdb_id)."""
    return _title_pk(tmdb_id, media_type)


def _title_pk(tmdb_id: int, media_type: str) -> str:
    return f"TITLE#{norm_media_type(media_type)}#{tmdb_id}"


def _key_pk(title_hash: str) -> str:
    return f"TITLEKEY#{title_hash}"


def _person_pk(pid: int) -> str:
    return f"PERSON#{pid}"


def _collection_pk(cid: int) -> str:
    return f"COLLECTION#{cid}"


# Resolution cache ------------------------------------------------------------

async def get_cached_resolution(title_hash: str) -> tuple[int, str] | str | None:
    """(tmdb_id, media_type) for a positive cache hit, the string ``"negative"``
    for a still-fresh no-match, or None when unknown / a stale negative."""
    row = await get_item(_key_pk(title_hash), "META")
    if not row:
        return None
    tid = int(row.get("tmdbId") or 0)
    if tid > 0:
        return tid, str(row.get("mediaType") or "movie")
    if float(row.get("expiresAt") or 0) > time.time():
        return "negative"
    return None  # expired negative → resolve again


async def cache_resolution(title_hash: str, tmdb_id: int, media_type: str) -> None:
    await put_item(_key_pk(title_hash), "META", {"tmdbId": int(tmdb_id), "mediaType": media_type})


async def cache_negative(title_hash: str) -> None:
    exp = int(time.time()) + NEG_TTL_SECONDS
    await put_item(_key_pk(title_hash), "META", {
        "tmdbId": 0, "expiresAt": exp,
        "ttl": exp,  # native DynamoDB TTL attribute
    })


# Enrichment ------------------------------------------------------------------

def _row_to_enrichment(row: dict | None) -> TitleEnrichment | None:
    if not row or not row.get("data"):
        return None
    try:
        return TitleEnrichment.model_validate_json(str(row["data"]))
    except Exception:
        return None


async def get_enrichment(tmdb_id: int, media_type: str, lang: str) -> TitleEnrichment | None:
    """The enrichment in EXACTLY this language (SK = META#{lang}), or None. The
    per-language SK is what lets a pt-BR and an en-US view of the same title
    coexist instead of overwriting each other — the strict match here is also why
    `enrich()` re-fetches TMDB for a language it hasn't cached yet."""
    return _row_to_enrichment(await get_item(_title_pk(tmdb_id, media_type), f"META#{lang}"))


async def get_any_enrichment(tmdb_id: int, media_type: str) -> TitleEnrichment | None:
    """Best-effort: this title in ANY cached language (preferring none in
    particular). For id-only readers — the owned-graph `/title/{id}` endpoint and
    the recommendation seed lookup — that have no region context and only need the
    similar-ids / seed title, not a specific language. ``media_type`` disambiguates
    the TMDB movie/tv id collision (see module docstring) — always pass it."""
    rows = await query_by_pk_with_sk_prefix(_title_pk(tmdb_id, media_type), "META")
    for r in rows:
        enr = _row_to_enrichment(r)
        if enr:
            return enr
    return None


async def write_title_facets(enr: TitleEnrichment) -> None:
    """Language-agnostic browse FACETS at the bare ``TITLE#{type}#id / "META"`` SK. The
    owned-graph batch readers (catalog_service.build_rails, catalog_store.owned_by_ids)
    look titles up by EXACT (TITLE#{type}#id, "META") — they can't prefix-match the
    per-language ``META#{lang}`` rows — so this flat row is what puts poster/year/genres
    + ★rating + age badge onto the Home cards without deserializing the blob. Last-write-
    wins across languages; all these facets are language-stable (genre NAMES localize,
    but the card only needs them for grouping). Written on every enrich + warmed on a
    cold rail read."""
    await put_item(_title_pk(enr.tmdb_id, enr.media_type), "META", {
        "title": enr.title,
        "year": enr.year or "",
        "mediaType": enr.media_type,
        "poster": enr.poster or "",
        "genres": ",".join(enr.genres) if enr.genres else "",
        # Parallel to `genres` (same order) — stable TMDB ids so genre biasing is
        # language-independent (the localized name is only for display).
        "genreIds": ",".join(str(i) for i in enr.genre_ids) if enr.genre_ids else "",
        "ratingStr": ("%.1f" % enr.rating) if enr.rating is not None else "",
        "ageRating": enr.age_rating or "",
        # Language-stable similarity SIGNALS so "More like this" (enrichment/similar.py)
        # can score a candidate from this one cheap flat row — no per-title blob read.
        # Keywords are TMDB's English tags (stable across the user's UI language); the
        # collection id ties franchise siblings. Backfilled on warm reads + by the indexer.
        "keywords": "|".join(enr.keywords) if enr.keywords else "",
        "collectionId": str(enr.collection_id) if enr.collection_id else "",
        # Quality signals for rail ITEM ranking (best/most-known first). popularity is a
        # STRING (boto3 float→Decimal trap); voteCount is the confidence for a Bayesian
        # weighted rating so a 9.0/12-votes doesn't outrank an 8.1/40k-votes.
        "popularity": ("%.3f" % enr.popularity) if enr.popularity is not None else "",
        "voteCount": int(enr.vote_count) if enr.vote_count is not None else 0,
        # Original language (ISO-639-1, e.g. "pt"/"ja"/"it") — a STABLE signal (unlike the
        # localized country names) for the "content in your language" / national-cinema rail.
        "origLang": enr.original_language or "",
    })


async def save_enrichment(enr: TitleEnrichment, title_hash: str, lang: str) -> None:
    # 1. Canonical enrichment — full object as a JSON string (floats safe inside),
    #    plus a few flat STRING fields for future browse/filter. Keyed per-LANGUAGE
    #    (SK = META#{lang}) so localized + English variants don't clobber each other.
    await put_item(_title_pk(enr.tmdb_id, enr.media_type), f"META#{lang}", {
        "data": enr.model_dump_json(),
        "title": enr.title,
        "year": enr.year or "",
        "mediaType": enr.media_type,
        "ratingStr": ("%.1f" % enr.rating) if enr.rating is not None else "",
        # Flat poster + genres so browse/discovery rails read them without
        # deserializing the full JSON blob.
        "poster": enr.poster or "",
        "genres": ",".join(enr.genres) if enr.genres else "",
    })
    # 1b. Language-agnostic browse FACETS at the bare "META" SK (see write_title_facets).
    await write_title_facets(enr)
    # 2. Resolution cache so the same raw title re-links instantly after a refresh.
    await cache_resolution(title_hash, enr.tmdb_id, enr.media_type)
    # 3. Graph edges (batch): person nodes + REVERSE person→title + collection.
    items: list[dict] = []
    for c in enr.cast:
        items.append({"PK": _person_pk(c.person_id), "SK": "META", "name": c.name, "profile": c.profile or ""})
        items.append({
            "PK": _person_pk(c.person_id), "SK": f"TITLE#{norm_media_type(enr.media_type)}#{enr.tmdb_id}",
            "tmdbId": enr.tmdb_id, "title": enr.title, "year": enr.year or "",
            "character": c.character or "", "mediaType": enr.media_type, "poster": enr.poster or "",
        })
    if enr.collection_id:
        items.append({"PK": _collection_pk(enr.collection_id), "SK": "META", "name": enr.collection_name or ""})
        items.append({
            "PK": _collection_pk(enr.collection_id), "SK": f"TITLE#{norm_media_type(enr.media_type)}#{enr.tmdb_id}",
            "tmdbId": enr.tmdb_id, "title": enr.title, "year": enr.year or "", "poster": enr.poster or "",
            "mediaType": enr.media_type,
        })
    if items:
        await put_items(items)


# Content embeddings (global, by tmdb_id) — Wave 3 phase 1 -------------------
# TITLE#{tmdbId} / SK=EMBED → the title's content vector (JSON string) for
# content-based taste recs. One vector per title, shared platform-wide. Written
# at enrich time + backfilled by the catalog indexer; read in batch at rec-build.

async def get_title_embed(tmdb_id: int, media_type: str) -> tuple[list[float], str] | None:
    """``(vector, text_hash)`` for a title, or None (cold / corrupt / wrong-dim).
    Lets the writer skip a re-embed when the text hasn't changed."""
    row = await get_item(_title_pk(tmdb_id, media_type), "EMBED")
    if not row:
        return None
    try:
        if int(row.get("dims") or 0) != EMBED_DIMS:
            return None
        vec = [float(x) for x in json.loads(row.get("vec") or "[]")]
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not vec:
        return None
    return vec, str(row.get("textHash") or "")


async def put_title_embed(tmdb_id: int, media_type: str, attrs: dict) -> None:
    """Write the EMBED row (single-writer global title node)."""
    await put_item(_title_pk(tmdb_id, media_type), "EMBED", attrs)


# Cinematic profile (global, by tmdb_id) — the LLM "understanding-of-cinema" layer.
# TITLE#{type}#{tmdbId} / SK=CINE → {data: json, ver: int}. Movement / mood / theme / style
# tags the broad TMDB genre can't express; computed once per title (Nova Micro), shared
# platform-wide, fed into the content embedding. Best-effort, versioned.

async def get_cine_row(tmdb_id: int, media_type: str) -> dict | None:
    """Raw CINE row for a title (or None). Version-checking + parse live in
    enrichment/cinematic_profile to keep this store layer schema-agnostic."""
    return await get_item(_title_pk(tmdb_id, media_type), "CINE")


async def get_cine_rows(ids: list[tuple[int, str]] | set[tuple[int, str]]) -> dict[tuple[int, str], dict]:
    """Batch-read raw CINE rows for a set of (tmdb_id, media_type) ids (mirrors
    `get_title_embeds`). Returns `{(tid, media_type): attrs}` for ids that have a row;
    the caller version-checks + parses (keeps this layer schema-agnostic). `get_items`
    auto-chunks at 100. Best-effort → {} on error."""
    uniq = {(int(t), norm_media_type(mt)) for t, mt in ids if t}
    if not uniq:
        return {}
    try:
        rows = await get_items([(_title_pk(t, mt), "CINE") for t, mt in uniq])
    except Exception:
        return {}
    out: dict[tuple[int, str], dict] = {}
    for t, mt in uniq:
        row = rows.get((_title_pk(t, mt), "CINE"))
        if row:
            out[(t, mt)] = row
    return out


async def put_cine_row(tmdb_id: int, media_type: str, attrs: dict) -> None:
    await put_item(_title_pk(tmdb_id, media_type), "CINE", attrs)


async def get_title_embeds(ids: list[tuple[int, str]] | set[tuple[int, str]]) -> dict[tuple[int, str], list[float]]:
    """Batch-read content vectors for a set of (tmdb_id, media_type) ids (mirrors
    `_metas`). Missing / corrupt / wrong-dim vectors are silently skipped."""
    uniq = {(int(t), norm_media_type(mt)) for t, mt in ids if t}
    if not uniq:
        return {}
    rows = await get_items([(_title_pk(t, mt), "EMBED") for t, mt in uniq])
    out: dict[tuple[int, str], list[float]] = {}
    for t, mt in uniq:
        row = rows.get((_title_pk(t, mt), "EMBED"))
        if not row:
            continue
        try:
            if int(row.get("dims") or 0) != EMBED_DIMS:
                continue
            vec = [float(x) for x in json.loads(row.get("vec") or "[]")]
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if vec:
            out[(t, mt)] = vec
    return out


async def read_title_facets(ids: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
    """Batch-read the flat browse FACET row (``TITLE#{type}#{id}/META``) for each
    (tmdb_id, media_type) → {(tmdb_id, media_type): {poster, year, genres, ratingStr,
    ageRating, ...}}. The primitive for JOINING the global enrichment onto surfaces that
    only store an add-time snapshot (My List). One batched read (auto-chunks at 100); ids
    with no facet are simply absent. Best-effort → {} on error."""
    uniq = {(int(t), norm_media_type(mt)) for t, mt in ids if t}
    if not uniq:
        return {}
    try:
        rows = await get_items([(_title_pk(t, mt), "META") for t, mt in uniq])
    except Exception:
        return {}
    out: dict[tuple[int, str], dict] = {}
    for t, mt in uniq:
        row = rows.get((_title_pk(t, mt), "META"))
        if row:
            out[(t, mt)] = row
    return out


async def count_enriched(ids: list[tuple[int, str]]) -> int:
    """How many of these (tmdb_id, media_type) titles are ENRICHED (a flat facet row
    `TITLE#{type}#{id}/META` exists) — the authoritative, cross-user coverage count for
    the Source-Health signal. One batched read (auto-chunks at 100), bounded by library
    size. Best-effort → 0 on error."""
    uniq = {(int(t), norm_media_type(mt)) for t, mt in ids if t}
    if not uniq:
        return 0
    try:
        rows = await get_items([(_title_pk(t, mt), "META") for t, mt in uniq])
    except Exception:
        return 0
    return sum(1 for t, mt in uniq if (_title_pk(t, mt), "META") in rows)


# IMDb rating cache (global, by imdb_id) ------------------------------------
# Real IMDb ratings from OMDb are GLOBAL + stable, so cache them by imdb_id
# forever (one fetch per title for the whole platform). Negatives are cached too
# (checked=1, empty value) so a title with no IMDb rating isn't re-fetched on
# every detail view — important against OMDb's shared 1000/day cap.

async def get_imdb_rating(imdb_id: str) -> tuple[bool, float | None]:
    """``(checked, rating)`` — checked=True means we've looked it up (rating may be
    None = no IMDb rating); checked=False means a cold cache (caller should fetch)."""
    row = await get_item(f"IMDB#{imdb_id}", "META")
    if not row or not row.get("checked"):
        return False, None
    raw = str(row.get("imdbStr") or "")
    if not raw:
        return True, None
    try:
        return True, float(raw)
    except (ValueError, TypeError):
        return True, None


async def put_imdb_rating(imdb_id: str, rating: float | None) -> None:
    await put_item(f"IMDB#{imdb_id}", "META", {
        "imdbStr": ("%.1f" % rating) if rating is not None else "",
        "checked": 1,
    })


# Graph queries ---------------------------------------------------------------

def _edge_to_dict(r: dict) -> dict:
    return {
        "tmdb_id": int(r.get("tmdbId") or 0),
        "title": str(r.get("title") or ""),
        "year": str(r.get("year") or "") or None,
        "media_type": str(r.get("mediaType") or "movie"),
        "character": str(r.get("character") or "") or None,
        "poster": str(r.get("poster") or "") or None,
    }


async def titles_by_person(person_id: int) -> list[dict]:
    """Every title (in the global graph) featuring this person — the foundation
    for a future 'all movies with actor X'."""
    rows = await query_by_pk_with_sk_prefix(_person_pk(person_id), "TITLE#")
    out = [_edge_to_dict(r) for r in rows]
    out.sort(key=lambda x: x.get("year") or "", reverse=True)
    return out


async def franchise(collection_id: int) -> list[dict]:
    rows = await query_by_pk_with_sk_prefix(_collection_pk(collection_id), "TITLE#")
    out = [_edge_to_dict(r) for r in rows]
    out.sort(key=lambda x: x.get("year") or "")
    return out


async def get_person(person_id: int, lang: str = "en-US") -> dict | None:
    """Actor-page detail. The BIOGRAPHY is language-specific, so the localized
    detail is cached per-language at ``DETAIL#{lang}``; the base ``META`` node
    (written by the graph edges — name/profile, language-agnostic) is the
    fallback. Reading the per-lang row first means a PT bio is never served to a
    JA user (and vice-versa)."""
    row = await get_item(_person_pk(person_id), f"DETAIL#{lang}")
    if not row:
        base = await get_item(_person_pk(person_id), "META")
        if not base:
            return None
        # Base graph node has name/profile but no localized bio → force a re-fetch.
        return {
            "person_id": person_id,
            "name": str(base.get("name") or ""),
            "profile": str(base.get("profile") or "") or None,
            "biography": None,
            "known_for": str(base.get("knownFor") or "") or None,
        }
    return {
        "person_id": person_id,
        "name": str(row.get("name") or ""),
        "profile": str(row.get("profile") or "") or None,
        "biography": str(row.get("biography") or "") or None,
        "known_for": str(row.get("knownFor") or "") or None,
    }


async def save_person_detail(detail: dict, lang: str = "en-US") -> None:
    """Cache the fetched actor-page detail per-LANGUAGE (``DETAIL#{lang}``) — the
    localized bio lives here; the graph edges keep writing the language-agnostic
    ``META`` node independently."""
    pid = int(detail.get("person_id") or 0)
    if pid <= 0:
        return
    await put_item(_person_pk(pid), f"DETAIL#{lang}", {
        "name": detail.get("name") or "",
        "profile": detail.get("profile") or "",
        "biography": detail.get("biography") or "",
        "knownFor": detail.get("known_for") or "",
    })
