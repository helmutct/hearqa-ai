"""DynamoDB store for My List — one row per saved title under the user's account.

  MYLIST#USER#{canonical_user_id}   SK=ITEM#{itemId}   → a saved title

`itemId` is `tmdb-{tmdbId}` when we have a TMDB id (so the same film saved from two
providers de-dupes), else `src-{sourceId}-{playId}`. Only int/str attrs at top level
(the float→Decimal write trap). Keyed by the CANONICAL sub so the list is unified
across Google + email/password sign-in.
"""

from __future__ import annotations

import time
from typing import Any

from hearqa_ai.enrichment.store import norm_media_type, read_title_facets
from hearqa_ai.shared.dynamodb import delete_item, put_item, query_by_pk_with_sk_prefix, update_item

_MAX_ITEMS = 500  # generous cap; a query returns newest-first by addedAt (sorted here)


def _pk(user_id: str) -> str:
    return f"MYLIST#USER#{user_id}"


def _sk(item_id: str) -> str:
    return f"ITEM#{item_id}"


def compute_item_id(tmdb_id: int | None, source_id: str | None, play_id: str | None) -> str:
    if tmdb_id:
        return f"tmdb-{int(tmdb_id)}"
    return f"src-{source_id or 'x'}-{play_id or 'x'}"


def _row_to_item(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "item_id": str(r.get("itemId") or ""),
        "tmdb_id": int(r.get("tmdbId") or 0) or None,
        "title": str(r.get("title") or ""),
        "poster": str(r.get("poster") or "") or None,
        "kind": str(r.get("kind") or "movie"),
        "source_id": str(r.get("sourceId") or "") or None,
        "play_id": str(r.get("playId") or "") or None,
        "ext": str(r.get("ext") or "") or None,
        "year": str(r.get("year") or "") or None,
        "added_at": int(r.get("addedAt") or 0),
    }


async def add(user_id: str, req: dict[str, Any]) -> dict[str, Any]:
    """Upsert a saved title; returns the stored record (with item_id + added_at)."""
    item_id = compute_item_id(req.get("tmdb_id"), req.get("source_id"), req.get("play_id"))
    added_at = int(time.time())
    await put_item(_pk(user_id), _sk(item_id), {
        "itemId": item_id,
        "tmdbId": int(req["tmdb_id"]) if req.get("tmdb_id") else 0,
        "title": req.get("title") or "",
        "poster": req.get("poster") or "",
        "kind": req.get("kind") or "movie",
        "sourceId": req.get("source_id") or "",
        "playId": req.get("play_id") or "",
        "ext": req.get("ext") or "",
        "year": req.get("year") or "",
        "addedAt": added_at,
    })
    return {**_row_to_item({
        "itemId": item_id, "tmdbId": req.get("tmdb_id") or 0, "title": req.get("title"),
        "poster": req.get("poster"), "kind": req.get("kind"), "sourceId": req.get("source_id"),
        "playId": req.get("play_id"), "ext": req.get("ext"), "year": req.get("year"),
        "addedAt": added_at,
    })}


async def remove(user_id: str, item_id: str) -> None:
    await delete_item(_pk(user_id), _sk(item_id))


async def set_resolved_tmdb(user_id: str, item_id: str, tmdb_id: int, poster: str | None) -> None:
    """Attach a resolved tmdb_id (and a poster, if the row had none) onto an existing
    row WITHOUT changing its SK/item_id — so a title added with no TMDB match (itemId
    ``src-…``) still becomes join-able by the read-time enrichment merge, while the
    client's delete key stays valid."""
    names: dict[str, str] = {"#t": "tmdbId"}
    values: dict[str, Any] = {":t": int(tmdb_id)}
    sets = ["#t = :t"]
    if poster:
        names["#p"] = "poster"
        values[":p"] = poster
        sets.append("#p = :p")
    try:
        await update_item(
            _pk(user_id), _sk(item_id),
            update_expression="SET " + ", ".join(sets),
            expression_attribute_names=names,
            expression_attribute_values=values,
        )
    except Exception:
        pass


async def list_for_user(user_id: str) -> list[dict[str, Any]]:
    rows = await query_by_pk_with_sk_prefix(_pk(user_id), "ITEM#")
    items = [_row_to_item(r) for r in rows]
    items.sort(key=lambda x: x.get("added_at") or 0, reverse=True)  # newest first
    items = items[:_MAX_ITEMS]
    # JOIN the GLOBAL enrichment (poster / ★rating / genres / age badge / year) onto each
    # row that has a tmdb_id. My-List rows are a frozen add-time SNAPSHOT (often no poster,
    # never a rating) and were never part of any enrich sweep — so without this join the
    # list shows stale placeholders for days. One batched DDB read; a title the global
    # cache doesn't have yet just keeps its snapshot. Keyed by (tmdb_id, media_type) — NOT
    # the bare tmdb_id — because TMDB numbers movies and TV shows independently, so a
    # saved movie and a saved show can share the same numeric id (see
    # enrichment/store.py's module docstring); `kind` ("movie"/"series") is this row's
    # TMDB axis via norm_media_type().
    facets = await read_title_facets([
        (it["tmdb_id"], norm_media_type(it.get("kind"))) for it in items if it.get("tmdb_id")
    ])
    if facets:
        for it in items:
            if not it.get("tmdb_id"):
                continue
            f = facets.get((it["tmdb_id"], norm_media_type(it.get("kind"))))
            if not f:
                continue
            if not it.get("poster") and f.get("poster"):
                it["poster"] = str(f["poster"])
            if not it.get("year") and f.get("year"):
                it["year"] = str(f["year"])
            rating_str = str(f.get("ratingStr") or "")
            if rating_str:
                try:
                    it["rating"] = float(rating_str)
                except ValueError:
                    pass
            genres = str(f.get("genres") or "")
            if genres:
                it["genres"] = [g for g in genres.split(",") if g]
            age = str(f.get("ageRating") or "")
            if age:
                it["age_rating"] = age
    return items
