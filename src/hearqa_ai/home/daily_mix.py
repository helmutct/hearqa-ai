"""Daily Mix — Spotify/Apple-Music-style multiple personalized stations
(Phase 16.4).

Instead of one single "For You" station, this clusters the user's LOVED
artists (from ``taste.py``'s explicit-signal profile — favorite artists +
liked-song artists) into a handful of genre-ish groups (via each artist's
Last.fm top tag) and returns each group as its own playable "mix". Cold-start
(no taste signal yet) falls back to a curated set of generically popular
genre mixes so the rail is never empty — consistent with the "predefined
seed → recommendations grow" IA invariant used elsewhere in Home mode.

Regenerated on a DAILY cadence (cache key includes the calendar date), so a
user's set of mixes stays stable across a session/day like the real Daily
Mix, rather than reshuffling on every page visit.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import time

from hearqa_ai.home import taste
from hearqa_ai.home.providers.lastfm import artist_top_tag
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

_CACHE_PK = "HOME#DAILYMIX"
CACHE_TTL_SECONDS = 2 * 86400  # 2 days safety margin; the date in the cache
# key is what actually forces a same-day cache hit / next-day miss.

# Cap how many loved artists we spend Last.fm calls tagging per user per day —
# bounds cost; the profile itself is already capped to ~10 artists so this
# rarely binds.
_MAX_ARTISTS_TO_TAG = 10
_MAX_MIXES = 4
_MIN_ARTISTS_PER_MIX = 1

# Cold-start fallback: generically popular genre mixes (no taste signal yet).
# Mirrors the emoji/label convention of MusicSurface's static genre chips.
_COLD_START_MIXES: list[dict[str, object]] = [
    {"title": "Pop Mix", "emoji": "🎤", "seedArtists": [], "seed": "pop hits"},
    {"title": "Hip-Hop Mix", "emoji": "🎧", "seedArtists": [], "seed": "hip hop essentials"},
    {"title": "Rock Mix", "emoji": "🎸", "seedArtists": [], "seed": "rock classics"},
    {"title": "Chill Mix", "emoji": "🌙", "seedArtists": [], "seed": "chill lofi"},
]

# A few representative emoji for common tag families — falls back to a music
# note for anything not covered (still a perfectly fine card).
_TAG_EMOJI: dict[str, str] = {
    "rock": "🎸", "pop": "🎤", "hip hop": "🎧", "hip-hop": "🎧", "rap": "🎧",
    "electronic": "🎛️", "dance": "💃", "jazz": "🎷", "classical": "🎻",
    "metal": "🤘", "indie": "🌿", "folk": "🪕", "country": "🤠",
    "r&b": "💜", "soul": "💜", "reggae": "🌴", "latin": "💃",
}


def _emoji_for_tag(tag: str) -> str:
    key = tag.lower().strip()
    for k, v in _TAG_EMOJI.items():
        if k in key:
            return v
    return "🎵"


def _cache_key(user_sub: str, date_str: str) -> str:
    blob = f"{user_sub}|{date_str}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


async def _read_cache(key: str) -> list[dict[str, object]] | None:
    try:
        row = await get_item(_CACHE_PK, key)
    except Exception as exc:
        log.warning("daily_mix_cache_read_failed", error=str(exc))
        return None
    if not row or float(row.get("expiresAt") or 0) < time.time():
        return None
    mixes = row.get("mixes")
    return mixes if isinstance(mixes, list) else None


async def _write_cache(key: str, mixes: list[dict[str, object]]) -> None:
    now = int(time.time())
    try:
        await put_item(
            _CACHE_PK, key,
            {
                "mixes": mixes,
                "expiresAt": now + CACHE_TTL_SECONDS,
                "ttl": now + CACHE_TTL_SECONDS,
            },
        )
    except Exception as exc:
        log.warning("daily_mix_cache_write_failed", error=str(exc))


async def build_daily_mixes(user_sub: str) -> list[dict[str, object]]:
    """Up to ``_MAX_MIXES`` playable mixes for the user, stable for the
    calendar day (UTC). Each mix: ``{title, emoji, seed, seedArtists}`` —
    ``seed`` is a normal radio seed string the existing ``/v1/home/radio``
    already knows how to expand (an artist name or genre phrase), so the
    frontend just calls the SAME station-start flow it already uses for
    genre/mood chips. Never raises — degrades to the cold-start genre mixes."""
    date_str = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")
    ck = _cache_key(user_sub or "anon", date_str)
    cached = await _read_cache(ck)
    if cached is not None:
        log.info("daily_mix_cache_hit", user_sub=(user_sub or "")[:8], date=date_str, count=len(cached))
        return cached

    mixes = await _compute_daily_mixes(user_sub)
    # The mixes are already computed; failing to STORE them is a reason to
    # recompute tomorrow, never a reason to return nothing today. Guarded at
    # the call site as well as inside `_write_cache` because this is the
    # boundary that owes the caller a result — same shape as the station-pool
    # bug, where a write failure emptied a rail that had already succeeded.
    try:
        await _write_cache(ck, mixes)
    except Exception as exc:
        log.warning("daily_mix_cache_write_failed", error=str(exc))
    log.info("daily_mix_built", user_sub=(user_sub or "")[:8], date=date_str, count=len(mixes))
    return mixes


async def _compute_daily_mixes(user_sub: str) -> list[dict[str, object]]:
    try:
        profile = await taste.compute_taste_profile(user_sub) if user_sub else {}
    except Exception as exc:
        log.warning("daily_mix_taste_failed", error=str(exc))
        profile = {}

    love_artists: list[str] = list(profile.get("love_artists", []))[:_MAX_ARTISTS_TO_TAG]
    if len(love_artists) < 2:
        # Not enough of a taste signal to cluster meaningfully yet.
        return _COLD_START_MIXES[:_MAX_MIXES]

    try:
        tags = await asyncio.gather(*(artist_top_tag(a) for a in love_artists), return_exceptions=True)
    except Exception as exc:  # pragma: no cover — gather itself shouldn't raise
        log.warning("daily_mix_tagging_failed", error=str(exc))
        tags = [None] * len(love_artists)

    clusters: dict[str, list[str]] = {}
    untagged: list[str] = []
    for artist, tag in zip(love_artists, tags):
        if isinstance(tag, Exception) or not tag:
            untagged.append(artist)
            continue
        clusters.setdefault(tag.lower(), []).append(artist)

    # Rank clusters by size (bigger cluster = more of the user's taste, so it
    # leads); keep the tag's ORIGINAL casing from the first artist that hit it.
    display_tag: dict[str, str] = {}
    for artist, tag in zip(love_artists, tags):
        if isinstance(tag, Exception) or not tag:
            continue
        display_tag.setdefault(tag.lower(), tag)

    ranked = sorted(clusters.items(), key=lambda kv: -len(kv[1]))
    mixes: list[dict[str, object]] = []
    for tag_key, artists in ranked[:_MAX_MIXES]:
        if len(artists) < _MIN_ARTISTS_PER_MIX:
            continue
        tag_label = display_tag.get(tag_key, tag_key).title()
        mixes.append({
            "title": f"{tag_label} Mix",
            "emoji": _emoji_for_tag(tag_key),
            "seedArtists": artists,
            # The top (most-loved) artist in the cluster is the concrete
            # radio seed — a real artist name expands via Last.fm similarity
            # exactly like a manual "play more like {artist}" search.
            "seed": artists[0],
        })

    # Leftover untagged artists (no Last.fm tag found) still deserve a mix
    # rather than being silently dropped, as long as we have room.
    if untagged and len(mixes) < _MAX_MIXES:
        mixes.append({
            "title": "Mix",
            "emoji": "✨",
            "seedArtists": untagged,
            "seed": untagged[0],
        })

    if not mixes:
        return _COLD_START_MIXES[:_MAX_MIXES]
    return mixes[:_MAX_MIXES]


__all__ = ["build_daily_mixes"]
