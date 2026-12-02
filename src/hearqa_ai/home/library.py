"""User music library — liked songs + saved playlists (Phase 5).

User-owned, single-writer rows co-located with ``play_history`` under the SAME
canonical-sub partition so a user's entire music state lives together and unifies
across Google + email sign-in and across devices (the ``python_canonical_sub_fix``
contract). Build the PK from ``get_user_sub``'s canonical value, never a raw token.

Single-table design (shares the HearQA table):

    PK = MUSIC#USER#{user_sub}
      SK = LIKED#{trackKey}                         → a liked track
      SK = PLAYLIST#{playlistId}                    → playlist meta
      SK = PLAYLIST#{playlistId}#TRACK#{seq:05d}    → an ordered playlist track

Each track row stores the ``MediaEnvelope`` as a JSON **string** (``env``) — NOT a
nested map — so boto3 never sees the envelope's float ``durationSeconds`` and the
``dynamodb_float_decimal_trap`` can't bite. We reconstruct with
``MediaEnvelope.model_validate_json``. Plain ints (epoch ms) are the only numbers
written directly.

All these SK prefixes are SOLE-OWNER by Python (no Java writer), so ``put_item`` /
``delete_item`` are safe under the ``shared/dynamodb`` write-discipline contract.

Every read degrades to empty on error; writes raise so the endpoint can surface a
clean failure (the library is not on the hot playback path — unlike play_history,
a failed like SHOULD tell the user it didn't save).
"""

from __future__ import annotations

import re
import time
import uuid

from pydantic import BaseModel

from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import (
    delete_item,
    get_item,
    put_item,
    put_items,
    query_by_pk_with_sk_prefix,
)

log = get_logger(__name__)

# Bounds — keep a user's whole library cheap to read in one query and cap abuse.
MAX_LIKED = 2000
MAX_PLAYLIST_TRACKS = 1000
_MAX_ADD_BATCH = 200


def _pk(user_sub: str) -> str:
    return f"MUSIC#USER#{user_sub}"


def track_key(env: MediaEnvelope) -> str:
    """Cross-provider dedup key — mirrors ``recentTracksStore.ts`` ``trackKey``:
    normalized ``title|artist`` with bracket-noise dropped and only letters +
    digits kept (accents preserved). The SAME track from two providers (YouTube
    vs Spotify) collapses to one liked entry."""

    def norm(s: str | None) -> str:
        s = (s or "").lower()
        s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)  # drop "(official video)" / "[lyrics]"
        s = re.sub(r"[\W_]+", " ", s, flags=re.UNICODE)  # keep unicode letters + digits
        return s.strip()

    return f"{norm(env.title)}|{norm(env.subtitle)}"


class PlaylistMeta(BaseModel):
    playlistId: str
    name: str
    trackCount: int = 0
    createdAt: int = 0
    updatedAt: int = 0


def _row_to_env(row: dict) -> MediaEnvelope | None:
    raw = row.get("env")
    if not raw:
        return None
    try:
        return MediaEnvelope.model_validate_json(raw)
    except Exception:  # a malformed/old blob must never break the whole list
        return None


# ── Artist → track content graph (Wave 4) ─────────────────────────────────────
# A GLOBAL adjacency graph mirroring the enrichment PERSON#→TITLE# reverse edges,
# so "more from this artist" / "artists like X" can Query tracks by artist
# without re-parsing titles or re-hitting Last.fm each read. Content-keyed (by
# track identity), never user-keyed — so it's a growing content catalog, not
# aggregate user behaviour. Maintained on LIKE (the durable taste signal, not the
# high-volume play path). Best-effort: graph upkeep never breaks a like.


def _artist_slug(name: str) -> str:
    """PK-safe slug for an artist name (lowercased, non-alphanumerics → hyphen)."""
    return re.sub(r"[\W_]+", "-", (name or "").lower(), flags=re.UNICODE).strip("-")


def _artist_pk(slug: str) -> str:
    return f"ARTIST#{slug}"


async def _write_artist_edges(env: MediaEnvelope) -> None:
    from hearqa_ai.home.taste import artist_of  # lazy: taste imports library

    artist = artist_of(env)
    slug = _artist_slug(artist)
    if len(artist) < 2 or not slug:
        return
    key = track_key(env)
    try:
        await put_items([
            {"PK": _artist_pk(slug), "SK": "META", "name": artist},
            {
                "PK": _artist_pk(slug),
                "SK": f"TRACK#{key}",
                "trackKey": key,
                "envId": env.id or "",
                "title": env.title or "",
                "artist": artist,
                "env": env.model_dump_json(),
            },
        ])
    except Exception:
        log.warning("artist_edge_write_failed", slug=slug[:40], exc_info=True)


async def tracks_by_artist(artist: str) -> list[MediaEnvelope]:
    """Every track in the global graph by this artist (for 'more from X')."""
    slug = _artist_slug(artist)
    if not slug:
        return []
    try:
        rows = await query_by_pk_with_sk_prefix(_artist_pk(slug), "TRACK#")
    except Exception:
        return []
    return [e for e in (_row_to_env(r) for r in rows) if e]


# ── Liked songs ──────────────────────────────────────────────────────────────


async def list_liked(user_sub: str) -> list[MediaEnvelope]:
    """All liked tracks, newest-first. Degrades to [] on any storage error."""
    if not user_sub:
        return []
    try:
        # Strongly consistent: the heart toggles then immediately re-reads this
        # list, and an eventually-consistent read would miss the just-written row
        # and revert the UI. The user's own LIKED# partition is tiny, so a
        # consistent read is cheap.
        rows = await query_by_pk_with_sk_prefix(
            _pk(user_sub), "LIKED#", limit=MAX_LIKED, consistent=True
        )
    except Exception as exc:
        log.warning("liked_list_failed", error=str(exc))
        return []
    pairs: list[tuple[int, MediaEnvelope]] = []
    for r in rows:
        env = _row_to_env(r)
        if env:
            pairs.append((int(r.get("addedAt", 0) or 0), env))
    pairs.sort(key=lambda t: t[0], reverse=True)
    return [e for _, e in pairs]


async def is_liked(user_sub: str, env: MediaEnvelope) -> bool:
    if not user_sub or not env:
        return False
    # Consistent so a rapid double-toggle reads its own prior write (correct flip).
    row = await get_item(_pk(user_sub), f"LIKED#{track_key(env)}", consistent=True)
    return row is not None


async def like_track(user_sub: str, env: MediaEnvelope) -> bool:
    """Idempotent like (one row per normalized track). Returns True (now liked)."""
    if not user_sub or not env or not env.id:
        return False
    key = track_key(env)
    now = int(time.time() * 1000)
    await put_item(
        _pk(user_sub),
        f"LIKED#{key}",
        {
            "trackKey": key,
            "envId": env.id,
            "addedAt": now,
            "env": env.model_dump_json(),
        },
    )
    await _write_artist_edges(env)  # global artist→track graph (best-effort)
    log.info("track_liked", user_sub=user_sub[:8], key=key[:40])
    return True


async def unlike_track(user_sub: str, env: MediaEnvelope) -> bool:
    if not user_sub or not env:
        return False
    await delete_item(_pk(user_sub), f"LIKED#{track_key(env)}")
    return False


async def toggle_like(user_sub: str, env: MediaEnvelope) -> bool:
    """Flip the like state; returns the NEW state (True = now liked)."""
    if await is_liked(user_sub, env):
        await unlike_track(user_sub, env)
        return False
    return await like_track(user_sub, env)


# ── Disliked songs ("Not for me") — the explicit NEGATIVE taste signal ─────────
# Mirrors likes (SK = DISLIKED#{trackKey}). Feeds the taste profile's `avoid` list
# so recommendations/stations stop surfacing the artist; liking the same track
# later supersedes it (toggle_like removes it from the love side, not here — they
# are independent rows, and the UI flips one at a time).


async def list_disliked(user_sub: str) -> list[MediaEnvelope]:
    if not user_sub:
        return []
    try:
        rows = await query_by_pk_with_sk_prefix(
            _pk(user_sub), "DISLIKED#", limit=MAX_LIKED, consistent=True
        )
    except Exception as exc:
        log.warning("disliked_list_failed", error=str(exc))
        return []
    pairs: list[tuple[int, MediaEnvelope]] = []
    for r in rows:
        env = _row_to_env(r)
        if env:
            pairs.append((int(r.get("addedAt", 0) or 0), env))
    pairs.sort(key=lambda t: t[0], reverse=True)
    return [e for _, e in pairs]


async def dislike_track(user_sub: str, env: MediaEnvelope) -> bool:
    """Mark a track 'not for me' (idempotent). Returns True (now disliked)."""
    if not user_sub or not env or not env.id:
        return False
    key = track_key(env)
    now = int(time.time() * 1000)
    await put_item(
        _pk(user_sub),
        f"DISLIKED#{key}",
        {"trackKey": key, "envId": env.id, "addedAt": now, "env": env.model_dump_json()},
    )
    # A dislike supersedes any prior like of the same track.
    try:
        await delete_item(_pk(user_sub), f"LIKED#{key}")
    except Exception:  # best-effort
        pass
    log.info("track_disliked", user_sub=user_sub[:8], key=key[:40])
    return True


async def undislike_track(user_sub: str, env: MediaEnvelope) -> bool:
    """Undo a 'not for me' (the user changed their mind)."""
    if not user_sub or not env:
        return False
    await delete_item(_pk(user_sub), f"DISLIKED#{track_key(env)}")
    return False


# ── Playlists ────────────────────────────────────────────────────────────────


def _new_playlist_id() -> str:
    return uuid.uuid4().hex[:16]


async def _put_tracks(
    user_sub: str, playlist_id: str, items: list[MediaEnvelope], *, start_seq: int
) -> None:
    now = int(time.time() * 1000)
    rows: list[dict] = []
    for i, env in enumerate(items):
        if env is None or not env.id:
            continue
        seq = start_seq + i
        rows.append(
            {
                "PK": _pk(user_sub),
                "SK": f"PLAYLIST#{playlist_id}#TRACK#{seq:05d}",
                "envId": env.id,
                "addedAt": now,
                "env": env.model_dump_json(),
            }
        )
    if rows:
        await put_items(rows)


async def list_playlists(user_sub: str) -> list[PlaylistMeta]:
    """Playlist metas (no tracks), most-recently-updated first."""
    if not user_sub:
        return []
    try:
        # Consistent so a freshly-created/deleted playlist shows up on the
        # immediate re-fetch (the UI refreshes right after create/delete).
        rows = await query_by_pk_with_sk_prefix(_pk(user_sub), "PLAYLIST#", consistent=True)
    except Exception as exc:
        log.warning("playlists_list_failed", error=str(exc))
        return []
    metas: list[PlaylistMeta] = []
    for r in rows:
        sk = r.get("SK", "")
        if "#TRACK#" in sk:  # meta rows only
            continue
        metas.append(
            PlaylistMeta(
                playlistId=r.get("playlistId") or sk.split("#", 1)[-1],
                name=r.get("name", "Playlist"),
                trackCount=int(r.get("trackCount", 0) or 0),
                createdAt=int(r.get("createdAt", 0) or 0),
                updatedAt=int(r.get("updatedAt", 0) or 0),
            )
        )
    metas.sort(key=lambda m: m.updatedAt, reverse=True)
    return metas


async def create_playlist(
    user_sub: str, name: str, items: list[MediaEnvelope] | None
) -> PlaylistMeta:
    """Create a playlist (optionally seeded with tracks — e.g. 'save this queue')."""
    pid = _new_playlist_id()
    now = int(time.time() * 1000)
    clean = [e for e in (items or []) if e and e.id][:MAX_PLAYLIST_TRACKS]
    safe_name = (name or "My playlist").strip()[:120] or "My playlist"
    await put_item(
        _pk(user_sub),
        f"PLAYLIST#{pid}",
        {
            "playlistId": pid,
            "name": safe_name,
            "trackCount": len(clean),
            "createdAt": now,
            "updatedAt": now,
        },
    )
    if clean:
        await _put_tracks(user_sub, pid, clean, start_seq=0)
    log.info("playlist_created", user_sub=user_sub[:8], pid=pid, tracks=len(clean))
    return PlaylistMeta(
        playlistId=pid, name=safe_name, trackCount=len(clean), createdAt=now, updatedAt=now
    )


async def get_playlist(
    user_sub: str, playlist_id: str
) -> tuple[PlaylistMeta | None, list[MediaEnvelope]]:
    """A playlist's meta + ordered tracks. (None, []) when it doesn't exist."""
    meta_row = await get_item(_pk(user_sub), f"PLAYLIST#{playlist_id}", consistent=True)
    if not meta_row:
        return None, []
    # Consistent: "play playlist" can fire right after "save as playlist", so the
    # tracks must be readable immediately.
    track_rows = await query_by_pk_with_sk_prefix(
        _pk(user_sub), f"PLAYLIST#{playlist_id}#TRACK#", consistent=True
    )
    envs = [e for e in (_row_to_env(r) for r in track_rows) if e]
    meta = PlaylistMeta(
        playlistId=playlist_id,
        name=meta_row.get("name", "Playlist"),
        trackCount=len(envs),
        createdAt=int(meta_row.get("createdAt", 0) or 0),
        updatedAt=int(meta_row.get("updatedAt", 0) or 0),
    )
    return meta, envs


async def add_to_playlist(
    user_sub: str, playlist_id: str, items: list[MediaEnvelope]
) -> PlaylistMeta | None:
    """Append tracks to an existing playlist. None when the playlist is missing."""
    meta_row = await get_item(_pk(user_sub), f"PLAYLIST#{playlist_id}", consistent=True)
    if not meta_row:
        return None
    # Consistent so the next sequence number is correct on rapid successive adds
    # (a stale count would collide SKs and silently drop tracks).
    existing = await query_by_pk_with_sk_prefix(
        _pk(user_sub), f"PLAYLIST#{playlist_id}#TRACK#", consistent=True
    )
    start_seq = len(existing)
    clean = [e for e in (items or []) if e and e.id][:_MAX_ADD_BATCH]
    room = MAX_PLAYLIST_TRACKS - start_seq
    if room <= 0:
        clean = []
    elif len(clean) > room:
        clean = clean[:room]
    await _put_tracks(user_sub, playlist_id, clean, start_seq=start_seq)
    now = int(time.time() * 1000)
    new_count = start_seq + len(clean)
    await put_item(
        _pk(user_sub),
        f"PLAYLIST#{playlist_id}",
        {
            "playlistId": playlist_id,
            "name": meta_row.get("name", "Playlist"),
            "trackCount": new_count,
            "createdAt": int(meta_row.get("createdAt", 0) or 0),
            "updatedAt": now,
        },
    )
    return PlaylistMeta(
        playlistId=playlist_id,
        name=meta_row.get("name", "Playlist"),
        trackCount=new_count,
        createdAt=int(meta_row.get("createdAt", 0) or 0),
        updatedAt=now,
    )


async def delete_playlist(user_sub: str, playlist_id: str) -> None:
    """Delete the meta row + every track row. Idempotent (missing = no-op)."""
    await delete_item(_pk(user_sub), f"PLAYLIST#{playlist_id}")
    track_rows = await query_by_pk_with_sk_prefix(
        _pk(user_sub), f"PLAYLIST#{playlist_id}#TRACK#"
    )
    for r in track_rows:
        await delete_item(_pk(user_sub), r["SK"])
    log.info("playlist_deleted", user_sub=user_sub[:8], pid=playlist_id)


__all__ = [
    "MAX_LIKED",
    "MAX_PLAYLIST_TRACKS",
    "PlaylistMeta",
    "add_to_playlist",
    "create_playlist",
    "delete_playlist",
    "dislike_track",
    "get_playlist",
    "is_liked",
    "like_track",
    "list_disliked",
    "list_liked",
    "list_playlists",
    "toggle_like",
    "track_key",
    "tracks_by_artist",
    "undislike_track",
    "unlike_track",
]
