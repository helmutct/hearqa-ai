"""Compact music taste profile — built from EXPLICIT signals only.

The played≠liked rule: a user's durable taste comes from what they LIKED and
marked NOT-FOR-ME, never from raw plays — playing Brazilian MPB for friends must
not pollute a rock fan's recommendations. This produces a small profile
``{love_artists, avoid_artists, recent_likes}`` from the liked/disliked rows
(``library.py``), used to seed For-You, bias the radio, and ground the music
agent's prompt. Deliberately compact (a few hundred tokens) so it's cheap to feed
an LLM. Empty on cold-start → callers fall back to curated/popular.
"""

from __future__ import annotations

import re

from hearqa_ai.home import library
from hearqa_ai.home.discovery import identity
# `artist_of` MUDOU DE CASA e é reexportado aqui.
#
# Ele é puro — lê título e canal, via `identity` — mas morava em `taste`, que
# importa `library` e portanto é L2. Quando `station_pool` (L0) precisou dele
# para contar artistas, a catraca de camadas acusou L0 -> L2, corretamente: a
# dependência era real, mesmo com o import dentro da função.
#
# Um utilitário puro pertence embaixo, onde os dois lados alcançam. O nome
# segue exportado daqui para não mexer nos nove chamadores existentes.
from hearqa_ai.home.discovery.identity import artist_of
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)



def _top_artists(envs: list[MediaEnvelope], limit: int) -> list[str]:
    """Artists ranked by count (then recency — ``envs`` is newest-first)."""
    counts: dict[str, int] = {}
    display: dict[str, str] = {}
    first_idx: dict[str, int] = {}
    for idx, e in enumerate(envs):
        a = artist_of(e)
        if len(a) < 2:
            continue
        k = a.lower()
        counts[k] = counts.get(k, 0) + 1
        if k not in display:
            display[k] = a
            first_idx[k] = idx
    ranked = sorted(counts, key=lambda k: (-counts[k], first_idx[k]))
    return [display[k] for k in ranked[:limit]]


async def compute_taste_profile(user_sub: str) -> dict:
    """Compact taste profile from EXPLICIT signals — likes + dislikes + the user's
    stated music preferences (favorite artists/genres). ``{}`` on cold-start."""
    if not user_sub:
        return {}
    try:
        liked = await library.list_liked(user_sub)        # newest-first
        disliked = await library.list_disliked(user_sub)
    except Exception as exc:
        log.warning("taste_profile_failed", error=str(exc))
        return {}
    # Stated music prefs (favorite artists/genres) — explicit, so they lead.
    pref_artists: list[str] = []
    pref_genres: list[str] = []
    try:
        from hearqa_ai.prefs import store as prefs_store

        prefs = await prefs_store.get_content_prefs(user_sub)
        pref_artists = [a for a in (prefs.get("musicArtists") or []) if a]
        pref_genres = [g for g in (prefs.get("musicGenres") or []) if g]
    except Exception:  # prefs are a bonus signal — never block the profile
        pass

    profile: dict = {}
    # Favorite artists (stated) lead, then liked-derived artists. Deduped (ci).
    love = list(dict.fromkeys(pref_artists + _top_artists(liked, 8)))[:10]
    if love:
        profile["love_artists"] = love
    if pref_genres:
        profile["love_genres"] = pref_genres[:8]
    avoid = _top_artists(disliked, 12)
    if avoid:
        profile["avoid_artists"] = avoid
    if liked:
        profile["recent_likes"] = [f"{artist_of(e)} - {e.title}"[:80] for e in liked[:3]]
    return profile


def taste_seeds(profile: dict, limit: int = 4) -> list[str]:
    """Recommendation seeds from the profile — loved artists first, then genres."""
    seeds = list(profile.get("love_artists", [])) + list(profile.get("love_genres", []))
    return seeds[:limit]


def avoid_artist_keys(profile: dict) -> set[str]:
    """Disliked artists, folded so a dislike actually blocks them.

    Bare `.lower()` was not enough: a user who disliked "Beyoncé" kept being
    served uploads credited "Beyonce", because the two never compared equal.
    A dislike that silently does not apply is worse than no dislike at all —
    the user told us and nothing happened.

    `identity.artist_key` also strips channel branding, so disliking an artist
    blocks their VEVO and `- Topic` uploads too.
    """
    return {identity.artist_key(a) for a in profile.get("avoid_artists", []) if a}


def prompt_block(profile: dict) -> str:
    """Render the profile as a tiny plain-text block for the music agent's prompt.
    Empty string when there's nothing to say (keeps the prompt lean)."""
    if not profile:
        return ""
    lines = []
    if profile.get("love_artists"):
        lines.append("Likes: " + ", ".join(profile["love_artists"]))
    if profile.get("love_genres"):
        lines.append("Favorite genres: " + ", ".join(profile["love_genres"]))
    if profile.get("avoid_artists"):
        lines.append("Avoids (don't recommend these): " + ", ".join(profile["avoid_artists"]))
    return "\n".join(lines)


__all__ = [
    "artist_of",
    "avoid_artist_keys",
    "compute_taste_profile",
    "prompt_block",
    "taste_seeds",
]
