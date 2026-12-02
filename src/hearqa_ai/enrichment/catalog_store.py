"""Per-user OWNED-catalog index — "which TMDB titles does this user have, and how
do I play their copy".

This is the bridge between the GLOBAL enrichment graph (store.py — shared, keyed
by content identity) and a SINGLE user's installed library, so we can answer
"more from this actor / franchise / like this — but ONLY titles you own" and have
each result be one tap from playing the user's own stream.

  CATALOG#USER#{uid}   SK=TMDB#{movie|tv}#{tmdbId}  → play handle for an owned title
  CATALOG#USER#{uid}   SK=STATUS#{sourceId}         → indexer cursor + counts

The owned row carries the provider play handle (sourceId + streamId/seriesId + ext)
so a graph hit resolves straight to playback. Keyed by tmdb_id (content identity),
so it survives channel refreshes — a re-indexed title re-links to the same row.
Only string/int attrs at top level (boto3 float→Decimal trap).
"""

from __future__ import annotations

import time
from typing import Any

from hearqa_ai.enrichment import store
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import (
    delete_item,
    get_item,
    get_items,
    put_item,
    query_by_pk_with_sk_prefix,
)

log = get_logger(__name__)


def _catalog_pk(user_id: str) -> str:
    return f"CATALOG#USER#{user_id}"


def _owned_sk(media_type: str, tmdb_id: int) -> str:
    # media_type is the TMDB axis ("movie"/"tv"); kind is the provider axis
    # ("movie"/"series"). They correlate but we key on the TMDB axis so an
    # intersection with the graph (which is TMDB-typed) is a direct lookup.
    return f"TMDB#{media_type}#{tmdb_id}"


def _status_sk(source_id: str) -> str:
    return f"STATUS#{source_id}"


def _libcat_sk(locale: str) -> str:
    return f"LIBCAT#{locale}"


async def get_lib_categories(user_id: str, locale: str) -> dict | None:
    """The cached AI-curated home categories for this user's library, in `locale` (or
    None). Shape written by put_lib_categories: {sig, ver, at, data (json string)}."""
    return await get_item(_catalog_pk(user_id), _libcat_sk(locale))


async def put_lib_categories(user_id: str, locale: str, attrs: dict[str, Any]) -> None:
    await put_item(_catalog_pk(user_id), _libcat_sk(locale), attrs)


def _rails_sk(cache_key: str) -> str:
    return f"RAILS#{cache_key}"


async def get_cached_rails(user_id: str, cache_key: str) -> dict | None:
    """The pre-assembled home/VOD rails for this user, keyed by locale:kind:adult (or None).
    Lets serving read ONE row instead of re-scanning a large slice of the library every load.
    Shape: {at, count, data (json string)}."""
    return await get_item(_catalog_pk(user_id), _rails_sk(cache_key))


async def put_cached_rails(user_id: str, cache_key: str, attrs: dict[str, Any]) -> None:
    await put_item(_catalog_pk(user_id), _rails_sk(cache_key), attrs)


async def list_rails_keys(user_id: str) -> list[tuple[str, int]]:
    """`[(cache_key, at)]` — as chaves de trilhos que este usuário REALMENTE tem.

    ⚠️ ENUMERAR EM VEZ DE ADIVINHAR. A chave é `locale:kind:adult`, e tentar
    prever as combinações seria 8 locales × 3 kinds × 2 = 48 por usuário. A
    medição desmonta isso: em produção existem SEIS linhas no total, e todas
    são `:all:` — porque o único cliente que pede trilhos manda `kind`
    indefinido (`DiscoverScreen.tsx`: `catalogRails(undefined, showAdult)`).
    Pré-computar `:movie:`/`:series:` seria trabalho para ninguém.

    Uma Query numa partição só, e ela responde a pergunta certa: quais chaves
    foram de fato servidas. É a mesma filosofia de `scan_due_sources` — o que
    está em uso se mantém quente, o resto se resolve sozinho no próximo acesso.
    """
    rows = await query_by_pk_with_sk_prefix(_catalog_pk(user_id), "RAILS#")
    out: list[tuple[str, int]] = []
    for r in rows:
        sk = str(r.get("SK") or "")
        if not sk.startswith("RAILS#"):
            continue
        try:
            at = int(r.get("at") or 0)
        except (TypeError, ValueError):
            at = 0
        out.append((sk[len("RAILS#"):], at))
    return out


# --- Owned rows --------------------------------------------------------------

async def put_owned(
    user_id: str,
    *,
    tmdb_id: int,
    media_type: str,
    kind: str,
    source_id: str,
    play_id: str,
    name: str,
    icon: str | None,
    ext: str | None,
    gen: int,
    is_adult: bool = False,
) -> None:
    """Record (or refresh) one owned title. ``gen`` stamps the indexing pass that
    last saw it, so a later prune can drop titles the provider removed. ``is_adult``
    (from the provider's category) lets the Home rails honour the browse SafeSearch
    setting — the same signal the Movies/Series browse pages use."""
    await put_item(_catalog_pk(user_id), _owned_sk(media_type, tmdb_id), {
        "tmdbId": int(tmdb_id),
        "mediaType": media_type,
        "kind": kind,
        "sourceId": source_id,
        "playId": play_id,
        "name": name,
        "icon": icon or "",
        "ext": ext or "",
        "gen": int(gen),
        "addedAt": int(time.time()),
        "isAdult": bool(is_adult),
    })
    _invalidate_owned(user_id)


def _owned_to_handle(r: dict) -> dict:
    """The play handle + light metadata for an owned row."""
    return {
        "tmdb_id": int(r.get("tmdbId") or 0),
        "media_type": str(r.get("mediaType") or "movie"),
        "kind": str(r.get("kind") or "movie"),
        "source_id": str(r.get("sourceId") or ""),
        "play_id": str(r.get("playId") or ""),
        "name": str(r.get("name") or ""),
        "icon": str(r.get("icon") or "") or None,
        "ext": str(r.get("ext") or "") or None,
        "is_adult": bool(r.get("isAdult") or False),
    }


async def get_owned_map(user_id: str) -> dict[tuple[int, str], dict]:
    """Every owned title as ``{(tmdb_id, media_type): handle}`` — the set we intersect
    the global graph against. Bounded (a user's library), and the caller caches it per
    request so a detail page's three related rails share one read. Keyed by
    (tmdb_id, media_type) — NOT the bare tmdb_id — because TMDB numbers movies and TV
    shows independently, so a movie and a show can share the same numeric id (see
    enrichment/store.py's module docstring); a bare-id key would silently drop one of
    the two from the map."""
    rows = await query_by_pk_with_sk_prefix(_catalog_pk(user_id), "TMDB#")
    out: dict[tuple[int, str], dict] = {}
    for r in rows:
        tid = int(r.get("tmdbId") or 0)
        if tid > 0:
            h = _owned_to_handle(r)
            out[(tid, h["media_type"])] = h
    return out


# In-memory owned-catalog cache — a user's library (up to thousands of rows) is read on
# every VOD-browse category switch (_hydrate_vod_identity) AND every rails compute. It's
# quasi-static within a session, so cache it in the warm container for a short TTL: rapid
# category-hopping / repeated loads reuse ONE read instead of re-scanning the partition each
# time. Invalidated on any owned write (put_owned/prune_stale); the TTL is the cross-process
# backstop (the indexer runs in a different invocation). Keyed by (user, kind).
_owned_cache: dict[tuple[str, str | None], tuple[float, list[dict]]] = {}
_OWNED_CACHE_TTL = 45.0


def _invalidate_owned(user_id: str) -> None:
    for k in [k for k in _owned_cache if k[0] == user_id]:
        _owned_cache.pop(k, None)


async def list_owned(user_id: str, kind: str | None = None) -> list[dict]:
    """All owned titles (optionally filtered to movie/series), newest first —
    the raw material for the Movies/Series 'your library' + Home rails. Cached in-memory
    per (user, kind) for a short TTL (see _owned_cache) so back-to-back reads are one query."""
    ck = (user_id, kind)
    hit = _owned_cache.get(ck)
    if hit is not None and (time.monotonic() - hit[0]) < _OWNED_CACHE_TTL:
        return hit[1]
    rows = await query_by_pk_with_sk_prefix(_catalog_pk(user_id), "TMDB#")
    out = [_owned_to_handle(r) | {"added_at": int(r.get("addedAt") or 0)} for r in rows]
    if kind:
        out = [o for o in out if o["kind"] == kind]
    out.sort(key=lambda o: o.get("added_at") or 0, reverse=True)
    _owned_cache[ck] = (time.monotonic(), out)
    return out


# --- Intersection with the global graph (owned-only related rails) -----------

def _related_row(handle: dict, *, title: str, year: str | None, poster: str | None,
                 character: str | None = None, rating: float | None = None,
                 age_rating: str | None = None) -> dict:
    """The unified 'owned related title' shape — graph metadata for display +
    the play handle so a tap plays the user's own copy."""
    return {
        "tmdb_id": handle["tmdb_id"],
        "media_type": handle["media_type"],
        "title": title or handle["name"],
        "year": year,
        "poster": poster or handle["icon"],
        "rating": rating,
        "age_rating": age_rating,
        "character": character,
        "kind": handle["kind"],
        "source_id": handle["source_id"],
        "play_id": handle["play_id"],
        "ext": handle["ext"],
    }


def _rating(value: object) -> float | None:
    try:
        return float(value) if value else None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


async def owned_related(user_id: str, graph_titles: list[dict], owned: dict[tuple[int, str], dict] | None = None) -> list[dict]:
    """Filter a graph edge list (titles_by_person / franchise — each already
    carrying title/year/poster/media_type) to the ones the user owns, augmenting
    with the play handle. ``owned`` may be passed in to share one read across rails."""
    owned = owned if owned is not None else await get_owned_map(user_id)
    out: list[dict] = []
    for g in graph_titles:
        tid = int(g.get("tmdb_id") or 0)
        mt = store.norm_media_type(g.get("media_type"))
        h = owned.get((tid, mt))
        if not h:
            continue
        out.append(_related_row(
            h, title=str(g.get("title") or ""), year=g.get("year"),
            poster=g.get("poster"), character=g.get("character"),
        ))
    return out


async def owned_by_ids(user_id: str, tmdb_ids: list[int], media_type: str, owned: dict[tuple[int, str], dict] | None = None) -> list[dict]:
    """Filter a bare tmdb-id list (a title's `similar` — always ONE media type, since
    TMDB's /movie/{id}/similar and /tv/{id}/similar never mix) to owned titles, reading
    flat title/year/poster from the global TITLE# rows in one batch. ``media_type`` is
    the SEED title's type (all `similar` candidates share it) — required to disambiguate
    the movie/tv id-collision (see enrichment/store.py's module docstring)."""
    owned = owned if owned is not None else await get_owned_map(user_id)
    mt = store.norm_media_type(media_type)
    hit = [int(t) for t in tmdb_ids if (int(t), mt) in owned]
    if not hit:
        return []
    metas = await get_items([(store.title_pk(t, mt), "META") for t in hit])
    out: list[dict] = []
    for t in hit:
        h = owned[(t, mt)]
        m = metas.get((store.title_pk(t, mt), "META")) or {}
        out.append(_related_row(
            h, title=str(m.get("title") or ""), year=str(m.get("year") or "") or None,
            poster=str(m.get("poster") or "") or None,
            rating=_rating(m.get("ratingStr")), age_rating=str(m.get("ageRating") or "") or None,
        ))
    return out


# --- Indexer status (cursor) -------------------------------------------------

async def get_status(user_id: str, source_id: str) -> dict | None:
    row = await get_item(_catalog_pk(user_id), _status_sk(source_id))
    return row or None


async def put_status(user_id: str, source_id: str, status: dict[str, Any]) -> None:
    # Status values are plain ints/strings — all DDB-safe (no floats).
    await put_item(_catalog_pk(user_id), _status_sk(source_id), dict(status))


# --- Prune -------------------------------------------------------------------

async def prune_stale(user_id: str, source_id: str, current_gen: int) -> int:
    """Delete owned rows from THIS source whose generation predates the just-
    completed pass — i.e. titles the provider no longer carries. Rows overwritten
    by another source (different sourceId) are left alone."""
    rows = await query_by_pk_with_sk_prefix(_catalog_pk(user_id), "TMDB#")
    pruned = 0
    for r in rows:
        if str(r.get("sourceId") or "") == source_id and int(r.get("gen") or 0) < current_gen:
            await delete_item(_catalog_pk(user_id), str(r.get("SK") or ""))
            pruned += 1
    if pruned:
        _invalidate_owned(user_id)
    return pruned


__all__ = [
    "get_owned_map",
    "get_status",
    "list_owned",
    "owned_by_ids",
    "owned_related",
    "prune_stale",
    "put_owned",
    "put_status",
]
