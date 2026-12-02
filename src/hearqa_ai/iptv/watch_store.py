"""Per-user watch signal (opt-in) — the cross-device "what you watched" that powers
the phone's recommendations. Viewing happens on the TV, so the TV emits here too;
without this, phone recs would be blind to TV watches.

Rows under ``WATCH#USER#{uid}``:
  SK = EV#{ts}#{id}        → a watch event (TTL ~120d); recent-N read drives taste
  SK = RESUME#{kind}#{id}  → latest position per title (Continue watching)
  SK = RECS                → cached recommendation payload (short TTL)

Opt-in: callers only write when the user enabled personalization. Best-effort —
a storage failure must never affect playback. Only string/int attrs at top level
(boto3 float→Decimal trap); positions are ints (ms).
"""

from __future__ import annotations

import time
from typing import Any

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import delete_item, get_item, put_item, query_by_pk_with_sk_prefix

log = get_logger(__name__)

EV_TTL_SECONDS = 120 * 24 * 3600
RECS_TTL_SECONDS = 60 * 60          # recompute the AI-curated rails hourly
_RESUME_MIN_MS = 30_000             # ignore the first 30s — not worth resuming
_WATCHED_RATIO = 0.9               # ≥90% = finished → drop from Continue


def _pk(user_id: str) -> str:
    return f"WATCH#USER#{user_id}"


# --- Opt-in (server-side, single source of truth for TV + phone + engine) ----

async def get_optin(user_id: str) -> bool:
    """Has the user enabled personalization? Server-side so the TV (which can't
    see the phone's localStorage) and the engine respect one flag."""
    row = await get_item(_pk(user_id), "SETTINGS")
    return bool(row and row.get("recsEnabled"))


async def set_optin(user_id: str, enabled: bool) -> None:
    await put_item(_pk(user_id), "SETTINGS", {"recsEnabled": bool(enabled)})


# --- Events + resume ---------------------------------------------------------

async def record_event(
    user_id: str,
    *,
    kind: str,                       # "movie" | "series" | "channel"
    tmdb_id: int | None,
    content_id: str | None,          # channelId (live) — the replay handle for live
    source_id: str | None,
    play_id: str | None,             # streamId/episodeId (vod) — the replay handle
    ext: str | None,
    name: str,
    poster: str | None,
    position_ms: int | None,
    duration_ms: int | None,
    completed: bool,
) -> None:
    """Log one watch event (+ upsert the resume row for VOD). Best-effort."""
    ts = int(time.time() * 1000)
    safe_id = str(tmdb_id or play_id or content_id or "x")
    try:
        await put_item(_pk(user_id), f"EV#{ts:013d}#{safe_id}", {
            "kind": kind,
            "tmdbId": int(tmdb_id) if tmdb_id else 0,
            "contentId": content_id or "",
            "sourceId": source_id or "",
            "playId": play_id or "",
            "ext": ext or "",
            "name": name or "",
            "poster": poster or "",
            "watchedSeconds": int((position_ms or 0) / 1000),
            "completed": bool(completed),
            "ts": ts,
            "ttl": int(time.time()) + EV_TTL_SECONDS,  # native DynamoDB TTL attribute
        })
        # Continue-watching: VOD only (live has no position). Keyed by content
        # identity so the same title re-links after a refresh.
        if kind in ("movie", "series") and (play_id or tmdb_id):
            rid = str(tmdb_id or play_id)
            await put_item(_pk(user_id), f"RESUME#{kind}#{rid}", {
                "kind": kind,
                "tmdbId": int(tmdb_id) if tmdb_id else 0,
                "sourceId": source_id or "",
                "playId": play_id or "",
                "ext": ext or "",
                "name": name or "",
                "poster": poster or "",
                "positionMs": int(position_ms or 0),
                "durationMs": int(duration_ms or 0),
                "completed": bool(completed),
                "ts": ts,
            })
    except Exception:
        log.warning("watch_record_failed", user_id=user_id[:8], exc_info=True)


async def recent_events(user_id: str, limit: int = 40) -> list[dict[str, Any]]:
    """Most-recent watch events (newest first) — the taste signal."""
    rows = await query_by_pk_with_sk_prefix(_pk(user_id), "EV#", scan_forward=False, limit=limit)
    return rows


async def resume_items(user_id: str) -> list[dict[str, Any]]:
    """In-progress VOD (Continue watching), newest first — finished/too-early dropped."""
    rows = await query_by_pk_with_sk_prefix(_pk(user_id), "RESUME#")
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.get("completed"):
            continue
        pos = int(r.get("positionMs") or 0)
        dur = int(r.get("durationMs") or 0)
        if pos < _RESUME_MIN_MS:
            continue
        if dur > 0 and pos / dur >= _WATCHED_RATIO:
            continue
        out.append(r)
    out.sort(key=lambda r: int(r.get("ts") or 0), reverse=True)
    return out


# --- Cached recommendations --------------------------------------------------

async def get_cached_recs(user_id: str) -> dict | None:
    row = await get_item(_pk(user_id), "RECS")
    if not row:
        return None
    if int(row.get("expiresAt") or 0) < int(time.time()):
        return None
    data = row.get("data")
    if not data:
        return None
    try:
        import json
        return json.loads(str(data))
    except Exception:
        return None


async def put_cached_recs(user_id: str, payload: dict) -> None:
    import json
    exp = int(time.time()) + RECS_TTL_SECONDS
    try:
        await put_item(_pk(user_id), "RECS", {
            "data": json.dumps(payload), "expiresAt": exp, "ttl": exp,
        })
    except Exception:
        log.warning("watch_cache_recs_failed", user_id=user_id[:8], exc_info=True)


async def clear_cached_recs(user_id: str) -> None:
    """Invalidate the cached rails (e.g. after indexing new owned titles)."""
    try:
        await delete_item(_pk(user_id), "RECS")
    except Exception:
        pass


__all__ = [
    "clear_cached_recs",
    "get_cached_recs",
    "get_optin",
    "put_cached_recs",
    "recent_events",
    "record_event",
    "resume_items",
    "set_optin",
]
