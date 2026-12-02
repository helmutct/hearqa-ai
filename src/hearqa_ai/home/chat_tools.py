"""Adi chat tools — agentic capabilities the chat LLM can call.

Beyond ``search_user_docs`` (``live_ai/tools.py``), these let Adi answer
**live** questions instead of hallucinating from training data:

- ``play_media`` — start playback in the Home player for ANY phrasing the
  frontend "play X" regex misses ("put on something jazzy").

Executors call the in-process services directly (no HTTP). Each returns the
uniform ``{"content": str, "is_error": bool, "action": dict | None}`` shape
the shared answer engine dispatches; ``action`` is a side-channel the chat
SSE forwards to the frontend (e.g. a media envelope to play).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from hearqa_ai.home.discovery.search import find_all
from hearqa_ai.home.providers.lastfm import similar_seeds
from hearqa_ai.home.providers.tmdb import where_to_watch
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

PLAY_MEDIA_TOOL_NAME = "play_media"
PLAY_GENRE_STATION_TOOL_NAME = "play_genre_station"
RECOMMEND_MEDIA_TOOL_NAME = "recommend_media"
RECOMMEND_SIMILAR_TOOL_NAME = "recommend_similar"
WHERE_TO_WATCH_TOOL_NAME = "where_to_watch"
WHATS_ON_NOW_TOOL_NAME = "whats_on_now"
WATCH_GAME_TOOL_NAME = "watch_game"
FIND_VOD_TOOL_NAME = "find_vod"
# Music-player control tools (the Music page conversational surface). These act
# on the LOCAL browser player via frontend actions, not the TV socket.
ENQUEUE_MEDIA_TOOL_NAME = "enqueue_media"
PLAY_NEXT_MEDIA_TOOL_NAME = "play_next_media"
SKIP_TRACK_TOOL_NAME = "skip_track"
PAUSE_RESUME_TOOL_NAME = "pause_resume"
FAVORITE_TRACK_TOOL_NAME = "favorite_track"

_MEDIA_KINDS = {"music", "movie", "tv", "live_tv", "sports", "podcast", "audiobook"}


PLAY_MEDIA_TOOL: dict[str, object] = {
    "name": PLAY_MEDIA_TOOL_NAME,
    "description": (
        "Immediately START PLAYBACK of ONE specific thing in the user's Home "
        "player. Call this ONLY when the user gives an explicit play/start "
        "command — e.g. 'play X', 'put on X', 'watch X', 'tune to X', 'listen "
        "to X'. Do NOT call this when the user asks for recommendations, "
        "suggestions, ideas, options, or 'something like X' — use "
        "`recommend_media` for those (it returns choosable cards WITHOUT "
        "auto-playing). When in doubt between playing and recommending, "
        "recommend; never start playback the user didn't explicitly ask for. "
        "Sources: the user's OWN library FIRST — their registered live-TV "
        "channels AND their VOD movie library (their films, e.g. 'Street "
        "Fighter') — then FREE + LEGAL catalog (YouTube, public-domain "
        "films/audiobooks via Internet Archive / LibriVox, Creative-Commons "
        "music). "
        "RESOLVE BEFORE YOU CALL: `query` must be the REAL thing the user wants, "
        "not their raw words. If they quoted a LYRIC, identify the song and pass "
        "'Artist - Title'. If the name is mis-heard / misspelled / over-accented, "
        "correct it to the most likely real title and pass that. Pass a clean "
        "'Artist - Song' (or just an ARTIST). For a GENRE / STYLE / MOOD / DECADE "
        "('play some jazz', 'put on rock', 'something chill', 'toca sertanejo') use "
        "`play_genre_station` instead — that builds a proper on-genre station; "
        "play_media on a bare genre word would resolve a single odd clip. "
        "Returns the item that started playing. If `found` is false, say you "
        "couldn't find it (plainly, in the user's language) and offer the closest "
        "thing (the `nearest` field) — do NOT claim something is playing, do NOT "
        "invent a title."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "The RESOLVED thing to play as a search query: a clean "
                    "'Artist - Song', or just an ARTIST. A GENRE / STYLE / MOOD / "
                    "DECADE goes to play_genre_station, NEVER here. Resolve lyrics "
                    "to the song and fix mis-heard titles BEFORE filling this — "
                    "never the user's raw mangled words or a lyric line."
                ),
            },
            "kind": {
                "type": "string",
                "enum": sorted(_MEDIA_KINDS),
                "description": "Optional media-type hint.",
            },
        },
        "required": ["query"],
    },
}


PLAY_GENRE_STATION_TOOL: dict[str, object] = {
    "name": PLAY_GENRE_STATION_TOOL_NAME,
    "description": (
        "START a continuous GENRE / STYLE / MOOD / DECADE radio station in the "
        "Home player. Call THIS — never play_media — when the user asks for a "
        "KIND of music rather than one specific song or artist: 'play some jazz', "
        "'put on rock', 'I want sertanejo', 'play 80s music', 'something chill', "
        "'toca funk', 'pon reggaetón', 'música clássica', 'lofi to study'. The "
        "station is seeded from the genre's TOP ARTISTS, so it stays on-genre and "
        "endless (this is exactly what the predefined genre buttons do — match "
        "their quality). "
        "`genre` MUST be a CLEAN canonical style/genre/mood/decade TAG: 'jazz', "
        "'rock', 'hip hop', 'electronic', 'sertanejo', 'bossa nova', 'k-pop', "
        "'80s', 'lofi', 'chillout'. Normalise/translate the user's words to the "
        "canonical English-or-native style name; strip filler ('some', 'music', "
        "'songs', 'to study'); NEVER pass a full sentence or a song title. "
        "For a specific ARTIST ('play Radiohead') or SONG ('play Bohemian "
        "Rhapsody') use play_media instead. If a request mixes era+genre+language "
        "('80s english rock'), pass the most specific single tag that captures it "
        "(e.g. 'rock') — the station seeds from there."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "genre": {
                "type": "string",
                "description": "The clean canonical genre/style/mood/decade tag to start a station for.",
            },
        },
        "required": ["genre"],
    },
}


RECOMMEND_MEDIA_TOOL: dict[str, object] = {
    "name": RECOMMEND_MEDIA_TOOL_NAME,
    "description": (
        "Return a short list of things the user COULD play, as choosable cards "
        "— WITHOUT starting playback. Call this whenever the user asks for "
        "recommendations, suggestions, ideas, options, or 'something like X' "
        "('recommend horror movies', 'what should I watch tonight', 'suggest "
        "something relaxing', 'any good jazz?', 'movies like Inception'). After "
        "calling it, briefly describe the picks in your reply in your own words "
        "and invite the user to tap one (or ask you to play it). Same FREE + "
        "LEGAL catalog as play_media. If `found` is false, say nothing matched "
        "and offer to refine — do NOT invent titles."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to find recommendations for, as a search query.",
            },
            "kind": {
                "type": "string",
                "enum": sorted(_MEDIA_KINDS),
                "description": "Optional media-type hint.",
            },
            "limit": {
                "type": "integer",
                "description": "How many to return (1-12; default 6).",
            },
        },
        "required": ["query"],
    },
}


RECOMMEND_SIMILAR_TOOL: dict[str, object] = {
    "name": RECOMMEND_SIMILAR_TOOL_NAME,
    "description": (
        "Recommend MUSIC similar to a given artist or song the user likes, as "
        "choosable cards (no autoplay). Call this for music-taste expansion: "
        "'play something like Radiohead', 'more artists like X', 'songs similar "
        "to Bohemian Rhapsody', 'music like this'. Prefer this over "
        "recommend_media when the user names an artist/song to be LIKE (it uses "
        "a real music-similarity graph for better picks). Pass `artist` always; "
        "add `track` when they named a specific song. Pass the CORRECTED real "
        "artist/track spelling (fix mis-hearings and resolve a quoted lyric to its "
        "song first) — these go to a music database that needs the real name. "
        "After calling, briefly describe the picks and invite the user to tap one. "
        "If `found` is false, say nothing matched — do NOT invent songs."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "artist": {"type": "string", "description": "The artist to find similar music to."},
            "track": {"type": "string", "description": "Optional specific song title."},
        },
        "required": ["artist"],
    },
}


ENQUEUE_MEDIA_TOOL: dict[str, object] = {
    "name": ENQUEUE_MEDIA_TOOL_NAME,
    "description": (
        "Add music to the END of the user's play queue WITHOUT interrupting the "
        "current song (Spotify 'add to queue'). Call for 'add X to the queue', "
        "'queue up X', 'add a few songs like X', 'put X on after this'. `query` is "
        "what to add (artist/song/genre). `count` (1-10, default 1) is how many — "
        "use >1 for 'add some / a few / 3 songs like X'. Returns how many were "
        "added. Music only; does NOT start or change the current song."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to add, as a search query."},
            "count": {"type": "integer", "description": "How many to add (1-10; default 1)."},
        },
        "required": ["query"],
    },
}


PLAY_NEXT_MEDIA_TOOL: dict[str, object] = {
    "name": PLAY_NEXT_MEDIA_TOOL_NAME,
    "description": (
        "Insert music to play RIGHT AFTER the current song (Spotify 'play next'), "
        "without stopping what's playing now. Call for 'play X next', 'put X up "
        "next', 'after this play X'. `query` = what; `count` (1-10, default 1). "
        "Music only."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to play next, as a search query."},
            "count": {"type": "integer", "description": "How many (1-10; default 1)."},
        },
        "required": ["query"],
    },
}


SKIP_TRACK_TOOL: dict[str, object] = {
    "name": SKIP_TRACK_TOOL_NAME,
    "description": (
        "Skip the current song and play the next one in the queue. Call for "
        "'skip', 'next', 'next song', 'I don't like this one', 'change it'. No input."
    ),
    "input_schema": {"type": "object", "properties": {}},
}


PAUSE_RESUME_TOOL: dict[str, object] = {
    "name": PAUSE_RESUME_TOOL_NAME,
    "description": (
        "Pause, resume, or toggle playback of the current song. Call for 'pause', "
        "'resume', 'continue', 'unpause', or a bare 'play' when something is "
        "already loaded. Set `op` to 'pause', 'resume', or 'toggle'."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"op": {"type": "string", "enum": ["pause", "resume", "toggle"]}},
        "required": ["op"],
    },
}


WHERE_TO_WATCH_TOOL: dict[str, object] = {
    "name": WHERE_TO_WATCH_TOOL_NAME,
    "description": (
        "Find WHERE a specific movie or TV show can be legally watched "
        "(streaming / rent / buy / free) when it is NOT in our free in-app "
        "catalog. Call this when the user asks 'where can I watch X', 'is X on "
        "Netflix/Disney+/etc.', 'how do I watch X' — or as a FALLBACK after "
        "play_media/recommend_media find nothing for a mainstream title, so the "
        "user gets real legal options instead of a dead end. Returns the title "
        "plus the services that carry it in the user's region with official "
        "out-links. Do NOT use this for things we can play directly (free "
        "music, public-domain films, live TV) — use play_media for those. If "
        "`found` is false, say it's not available to stream there right now — "
        "do NOT invent providers."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "The movie or TV show title to look up.",
            },
            "region": {
                "type": "string",
                "description": (
                    "ISO 3166-1 alpha-2 country for availability (e.g. 'BR', "
                    "'US', 'GB'). Defaults to 'BR' when unknown."
                ),
            },
        },
        "required": ["query"],
    },
}


WHATS_ON_NOW_TOOL: dict[str, object] = {
    "name": WHATS_ON_NOW_TOOL_NAME,
    "description": (
        "Tell the user WHAT IS ON a live-TV channel right now (and what's next), "
        "reading their own channel guide. Call this for 'what's on ESPN now', "
        "'what's playing on Globo', 'is the game on yet', 'what's next on BBC'. "
        "Works only on the user's own registered live-TV channels; if `found` is "
        "false they have no matching channel or no guide for it — say so plainly "
        "and offer to connect a provider. Do NOT guess what's on from memory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "channel": {
                "type": "string",
                "description": "The channel name to check (e.g. 'ESPN', 'Globo').",
            },
        },
        "required": ["channel"],
    },
}


WATCH_GAME_TOOL: dict[str, object] = {
    "name": WATCH_GAME_TOOL_NAME,
    "description": (
        "PLAY a specific live sports GAME/match on one of the user's OWN channels, found "
        "from their channel guide (EPG). Call this for 'put on the Flamengo game', 'watch "
        "the Lakers match', 'is the Real Madrid game on', 'show me the F1 race'. Pass the "
        "team, club, or competition as `team`. When `found` is true: `state`='live' means it "
        "STARTED PLAYING now; 'upcoming' means it hasn't begun (tell them the kickoff time "
        "in `startsAt`); 'final' means it just ended. When `found` is false, none of their "
        "channels is airing it — say so plainly and offer to connect a provider. Do NOT "
        "invent a score, channel, or kickoff time from memory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "team": {
                "type": "string",
                "description": (
                    "The team, club, or competition to watch — e.g. 'Flamengo', 'Lakers', "
                    "'Champions League', 'Formula 1'."
                ),
            },
        },
        "required": ["team"],
    },
}


def _fmt_clock(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%H:%M UTC")


async def execute_watch_game(user_id: str, raw_input: dict) -> dict[str, object]:
    """Find the requested game in the user's EPG and, if it's LIVE, play the channel
    airing it. Reuses the cached live-now engine + the channel-tune envelope path (no
    external sports API). Upcoming/final games return info only (no screen hijack)."""
    team = str(raw_input.get("team") or "").strip()
    if not team:
        return _ok({"found": False})
    try:
        from hearqa_ai.iptv.live_now import find_live_game
        from hearqa_ai.iptv.tune import search_user_iptv

        ev = await find_live_game(user_id, team)
        if ev is None:
            return _ok({"found": False, "team": team})
        side_a, side_b = str(ev.get("side_a") or ""), str(ev.get("side_b") or "")
        match = (f"{side_a} x {side_b}" if side_a and side_b
                 else str(ev.get("competition") or ev.get("title") or "")).strip()
        channel = str(ev.get("channel_name") or "")
        state = str(ev.get("state") or "")
        base: dict[str, object] = {
            "found": True, "team": team, "match": match, "channel": channel,
            "state": state, "startsAt": _fmt_clock(int(ev.get("start") or 0)),
        }
        # Only a LIVE game auto-plays; upcoming/final hand back info so the model can tell
        # the user when it starts / that it just ended (offer a replay) without hijacking.
        if state != "live" or not channel:
            return _ok(base)
        envs = await search_user_iptv(user_id, channel)
        if not envs:
            return _ok(base)  # matched an event but couldn't resolve a playable stream
        return {
            "content": json.dumps(base, ensure_ascii=False),
            "is_error": False,
            "action": {"type": "play", "envelope": envs[0].model_dump()},
        }
    except Exception:
        log.warning("watch_game_tool_failed", exc_info=True)
        return _err({"found": False, "team": team})


async def execute_whats_on_now(user_id: str, raw_input: dict) -> dict[str, object]:
    """Read now/next from the user's channel guide for a named channel."""
    channel = str(raw_input.get("channel") or "").strip()
    if not channel:
        return _ok({"found": False})
    try:
        from hearqa_ai.iptv.cache import load_epg_window
        from hearqa_ai.iptv.tune import resolve_channel_for_epg

        hit = await resolve_channel_for_epg(user_id, channel)
        if hit is None:
            return _ok({"found": False, "channel": channel})
        source_id, tvg_id, name = hit
        now = int(datetime.now(tz=UTC).timestamp())
        rows = await load_epg_window(source_id, tvg_id, now - 6 * 3600, now + 12 * 3600)
        rows.sort(key=lambda r: int(r.get("startEpoch") or 0))
        current = None
        nxt = None
        for r in rows:
            start = int(r.get("startEpoch") or 0)
            stop = int(r.get("stopEpoch") or 0)
            if start <= now < stop:
                current = r
            elif start >= now and nxt is None:
                nxt = r
                break
        if current is None and nxt is None:
            return _ok({"found": False, "channel": name, "reason": "no_guide"})
        payload: dict[str, object] = {"found": True, "channel": name}
        if current is not None:
            payload["now"] = {
                "title": str(current.get("title") or ""),
                "until": _fmt_clock(int(current.get("stopEpoch") or 0)),
                "description": current.get("description"),
            }
        if nxt is not None:
            payload["next"] = {
                "title": str(nxt.get("title") or ""),
                "at": _fmt_clock(int(nxt.get("startEpoch") or 0)),
            }
        return _ok(payload)
    except Exception as exc:
        log.warning("whats_on_now_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


async def _best_vod_movie(user_id: str, query: str):
    """Best playable VOD MOVIE envelope from the user's Xtream library matching
    `query`, paired with a relevance score, or None. Lets `play_media` START one
    of the user's OWN films (e.g. 'Street Fighter') — which the free catalog
    doesn't have and `find_all` never searched."""
    needle = query.lower().strip()
    if not needle:
        return None
    try:
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
        from hearqa_ai.home.stream_proxy import proxied_channel_url
        from hearqa_ai.iptv.xtream import build_vod_play_url, fetch_vod_streams

        found = await _first_xtream_source(user_id)
        if found is None:
            return None
        source_id, creds = found
        rows = await fetch_vod_streams(creds)  # cached for a few min
        best_row = None
        best_score = 0
        for r in rows:
            name = str(r.get("name") or r.get("title") or "")
            low = name.lower()
            if low == needle:
                score = 100
            elif low.startswith(needle):
                score = 80
            elif needle in low or needle in low.replace(":", " ").replace("-", " "):
                score = 60
            else:
                continue
            if score > best_score and str(r.get("stream_id") or ""):
                best_score, best_row = score, r
        if best_row is None:
            return None
        sid = str(best_row.get("stream_id") or "")
        ext = str(best_row.get("container_extension") or "mp4")
        proxied = proxied_channel_url(build_vod_play_url(creds, sid, ext), secure=True)
        if not proxied:
            return None
        name = str(best_row.get("name") or best_row.get("title") or "")
        icon = best_row.get("stream_icon") or best_row.get("cover")
        env = MediaEnvelope(
            id=f"xvod-movie-{source_id}-{sid}", kind="movie", adapter="direct",
            title=name, subtitle="Your library",
            artwork=str(icon) if icon else None, src=proxied,
            durationSeconds=None, isLive=False,
            provider=ProviderRef(id="iptv", label="Your library",
                                 logo=str(icon) if icon else None, origin="user"),
            reason="From your provider",
        )
        return env, best_score
    except Exception:
        log.warning("vod_movie_search_failed", exc_info=True)
        return None


async def execute_play_media(
    user_id: str, raw_input: dict, *, iptv_only: bool = False, music_surface: bool = False
) -> dict[str, object]:
    """Resolve a playable item and return a `play` action for the frontend.

    Searches the user's OWN VOD library AND the free catalog / live channels in
    parallel, then plays the most relevant — a specific film like 'Street
    Fighter' lives in the user's VOD, which the catalog ranker can't surface.

    ``iptv_only`` (the TV remote) restricts the universe to the user's own IPTV:
    their VOD library + live channels. The catalog (YouTube / public domain) is
    skipped entirely because the device can't play it.

    ``music_surface`` (the Music page) means "play X" is a MUSIC intent — default
    the kind to music so the search is music-categorized, and NEVER let a VOD
    MOVIE that merely contains the word (e.g. a "Beatles" documentary in the
    user's library) hijack a request to hear the band."""
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return _ok({"found": False})
    # Other readings of the same sound, when a caller has them (Alexa supplies
    # phonetic repairs here). `find_all` tiers these BELOW the user's own words
    # and keeps them out of the paid fan-out, so passing them is free.
    raw_alts = raw_input.get("alternatives")
    alternatives = [
        a.strip() for a in raw_alts if isinstance(a, str) and a.strip()
    ] if isinstance(raw_alts, list) else None
    kind = raw_input.get("kind")
    hinted = kind if isinstance(kind, str) and kind in _MEDIA_KINDS else None
    if music_surface and hinted is None:
        hinted = "music"
    try:
        vod_result, fa_result = await asyncio.gather(
            _best_vod_movie(user_id, query),
            find_all(
                query,
                hinted_kind=hinted,
                user_sub=user_id,
                limit=6,
                iptv_only=iptv_only,
                alternatives=alternatives,
            ),
            return_exceptions=True,
        )
        vod = vod_result if isinstance(vod_result, tuple) else None
        winner, candidates = fa_result if isinstance(fa_result, tuple) else (None, [])
        # A strong VOD title match (exact/prefix) is the user's own film → play it;
        # otherwise the catalog/live winner; otherwise any weaker VOD match. On the
        # Music page a VOD movie is NOT what "play X" means, so skip it there.
        if vod is not None and vod[1] >= 80 and not music_surface:
            chosen = vod[0]
        elif music_surface:
            chosen = winner or (candidates[0] if candidates else None)
        else:
            chosen = winner or (candidates[0] if candidates else None) or (vod[0] if vod else None)
        if chosen is None:
            # Hand back the best weak match (if any) so the model's not-found reply
            # can name a real fallback ("want me to play <nearest> instead?")
            # rather than dead-ending.
            near = candidates[0].title if candidates else (vod[0].title if vod else None)
            return _ok({"found": False, "query": query, "nearest": near})
        return {
            "content": json.dumps(
                {"found": True, "title": chosen.title,
                 "provider": chosen.provider.label, "kind": chosen.kind},
                ensure_ascii=False,
            ),
            "is_error": False,
            "action": {"type": "play", "envelope": chosen.model_dump()},
        }
    except Exception as exc:
        log.warning("play_media_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


async def execute_play_genre_station(user_id: str, raw_input: dict) -> dict[str, object]:
    """Start a GENRE/style/mood station. Server-side this just validates + passes
    the clean tag back as a ``genre_station`` action — the frontend's radio
    producer seeds the station from the genre's TOP ARTISTS (tag radio), the same
    reliable path the predefined genre buttons use. No resolution here (a genre
    isn't a single track), so it's quota-free and instant."""
    _ = user_id
    genre = str(raw_input.get("genre") or "").strip()
    if not genre:
        return _err({"started": False, "error": "no_genre"})
    return {
        "content": json.dumps({"started": True, "genre": genre}, ensure_ascii=False),
        "is_error": False,
        "action": {"type": "genre_station", "genre": genre},
    }


async def execute_recommend_media(
    user_id: str, raw_input: dict, *, iptv_only: bool = False
) -> dict[str, object]:
    """Resolve a SHORT LIST of playable items and return a `recommend` action —
    choosable cards the frontend renders WITHOUT auto-playing. This is the
    read/informational counterpart to ``execute_play_media`` (which acts).

    ``iptv_only`` (the TV remote) limits the cards to the user's own channels —
    e.g. "filmes de terror" surfaces their horror channels, not YouTube clips
    the TV can't play."""
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return _ok({"found": False})
    kind = raw_input.get("kind")
    hinted = kind if isinstance(kind, str) and kind in _MEDIA_KINDS else None
    limit = raw_input.get("limit")
    n = limit if isinstance(limit, int) and 1 <= limit <= 12 else 6
    try:
        winner, candidates = await find_all(
            query, hinted_kind=hinted, user_sub=user_id, limit=n, iptv_only=iptv_only,
        )
        # Merge winner + candidates into one deduped, ranked top-N list. We
        # never auto-play even a confident winner — the user must choose.
        items: list = []
        seen: set[str] = set()
        for env in ([winner] if winner else []) + list(candidates):
            if env is None or env.id in seen:
                continue
            seen.add(env.id)
            items.append(env)
        items = items[:n]
        if not items:
            return _ok({"found": False, "query": query})
        return {
            "content": json.dumps(
                {
                    "found": True,
                    "count": len(items),
                    "items": [
                        {"title": e.title, "provider": e.provider.label, "kind": e.kind}
                        for e in items
                    ],
                },
                ensure_ascii=False,
            ),
            "is_error": False,
            "action": {"type": "recommend", "items": [e.model_dump() for e in items]},
        }
    except Exception as exc:  # bonus path — return the error, never raise
        log.warning("recommend_media_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


async def execute_recommend_similar(user_id: str, raw_input: dict) -> dict[str, object]:
    """Expand an artist/track into SIMILAR music (Last.fm), resolve each seed to
    a playable item, and return a `recommend` action (choosable cards, no
    autoplay). Degrades to a normal music search for the artist when Last.fm is
    unkeyed or returns nothing — so it always offers something useful."""
    artist = str(raw_input.get("artist") or "").strip()
    if not artist:
        return _ok({"found": False})
    track = str(raw_input.get("track") or "").strip() or None
    try:
        seeds = await similar_seeds(artist, track, limit=8)
        items: list = []
        seen: set[str] = set()
        if seeds:
            # Resolve each similar seed to one playable music item (find_all is
            # itself cached, so repeats are cheap). One winner per seed keeps
            # the row diverse instead of 8 versions of one song.
            resolved = await asyncio.gather(
                # BACKGROUND. Up to 8 seeds fan out here to fill a "more like
                # this" row — an enrichment beside the answer, not the answer.
                # Left unmarked, one such row could spend 8 of the day's ~99
                # uncached searches while somebody else fails to find a song
                # they typed by name.
                *(
                    find_all(
                        s, hinted_kind="music", user_sub=user_id, limit=2,
                        interactive=False,
                    )
                    for s in seeds
                ),
                return_exceptions=True,
            )
            for outcome in resolved:
                if isinstance(outcome, BaseException):
                    continue
                winner, candidates = outcome
                pool = ([winner] if winner else []) + list(candidates)
                # For "music like X" the seed is a mainstream artist/track, so
                # the official YouTube result is what the user wants. Take ONLY
                # a YouTube hit and SKIP the seed otherwise — better to show 5
                # clean picks than pad with archive.org bootlegs / non-music
                # uploads (concert rips, speedruns, talk-show clips) that can
                # win a seed's search and make the row look broken.
                pick = next(
                    (e for e in pool if e is not None and e.adapter == "youtube"),
                    None,
                )
                if pick is not None and pick.id not in seen:
                    seen.add(pick.id)
                    items.append(pick)
        if not items:
            # No key / no similar hits → fall back to a plain search so the user
            # still gets results for what they asked about.
            query = f"{artist} {track}".strip() if track else artist
            winner, candidates = await find_all(
                query, hinted_kind="music", user_sub=user_id, limit=8,
            )
            for env in ([winner] if winner else []) + list(candidates):
                if env is not None and env.id not in seen:
                    seen.add(env.id)
                    items.append(env)
        items = items[:8]
        if not items:
            return _ok({"found": False, "artist": artist})
        return {
            "content": json.dumps(
                {
                    "found": True, "count": len(items), "seededBy": "lastfm" if seeds else "search",
                    "items": [{"title": e.title, "provider": e.provider.label} for e in items],
                },
                ensure_ascii=False,
            ),
            "is_error": False,
            "action": {"type": "recommend", "items": [e.model_dump() for e in items]},
        }
    except Exception as exc:  # bonus path — return the error, never raise
        log.warning("recommend_similar_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


async def _resolve_media_list(
    user_id: str, query: str, *, count: int, kind: str = "music",
) -> list:
    """Resolve a query to up to ``count`` DISTINCT playable envelopes (music-biased)
    for enqueue / play-next. Reuses the cached find_all; dedups on id."""
    hinted = kind if kind in _MEDIA_KINDS else "music"
    winner, candidates = await find_all(
        query, hinted_kind=hinted, user_sub=user_id, limit=max(count, 6),
    )
    out: list = []
    seen: set[str] = set()
    for env in ([winner] if winner else []) + list(candidates):
        if env is None or env.id in seen:
            continue
        seen.add(env.id)
        out.append(env)
        if len(out) >= count:
            break
    return out


async def execute_enqueue_media(user_id: str, raw_input: dict) -> dict[str, object]:
    """Resolve a query → up to N items and return an `enqueue` action (append to
    the user's local queue; never interrupts the current song)."""
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return _ok({"found": False})
    count = raw_input.get("count")
    n = count if isinstance(count, int) and 1 <= count <= 10 else 1
    kind = raw_input.get("kind")
    hinted = kind if isinstance(kind, str) and kind in _MEDIA_KINDS else "music"
    try:
        items = await _resolve_media_list(user_id, query, count=n, kind=hinted)
        if not items:
            return _ok({"found": False, "query": query})
        return {
            "content": json.dumps(
                {"found": True, "added": len(items), "items": [{"title": e.title} for e in items]},
                ensure_ascii=False,
            ),
            "is_error": False,
            "action": {"type": "enqueue", "items": [e.model_dump() for e in items]},
        }
    except Exception as exc:
        log.warning("enqueue_media_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


async def execute_play_next_media(user_id: str, raw_input: dict) -> dict[str, object]:
    """Resolve a query → up to N items and return a `play_next` action (insert at
    the FRONT of the queue; plays right after the current song)."""
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return _ok({"found": False})
    count = raw_input.get("count")
    n = count if isinstance(count, int) and 1 <= count <= 10 else 1
    kind = raw_input.get("kind")
    hinted = kind if isinstance(kind, str) and kind in _MEDIA_KINDS else "music"
    try:
        items = await _resolve_media_list(user_id, query, count=n, kind=hinted)
        if not items:
            return _ok({"found": False, "query": query})
        return {
            "content": json.dumps(
                {"found": True, "queuedNext": len(items), "items": [{"title": e.title} for e in items]},
                ensure_ascii=False,
            ),
            "is_error": False,
            "action": {"type": "play_next", "items": [e.model_dump() for e in items]},
        }
    except Exception as exc:
        log.warning("play_next_media_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


async def execute_skip_track(user_id: str, raw_input: dict) -> dict[str, object]:
    """Skip to the next queued track (frontend `skip` action)."""
    _ = (user_id, raw_input)
    return {"content": json.dumps({"ok": True}), "is_error": False, "action": {"type": "skip"}}


FAVORITE_TRACK_TOOL: dict[str, object] = {
    "name": FAVORITE_TRACK_TOOL_NAME,
    "description": (
        "Like / save / favorite the song that is CURRENTLY PLAYING to the user's "
        "liked songs. Call for 'like this', 'I love this song', 'save this song', "
        "'favorite this one', 'add this to my favourites'. No input — it acts on "
        "the current track. Music only."
    ),
    "input_schema": {"type": "object", "properties": {}},
}


async def execute_favorite_track(user_id: str, raw_input: dict) -> dict[str, object]:
    """Signal the frontend to like the CURRENT track (frontend `favorite`
    action). The frontend owns the playing envelope, so it performs the actual
    persist (POST /v1/home/liked/toggle) with the track it has."""
    _ = (user_id, raw_input)
    return {
        "content": json.dumps({"ok": True}),
        "is_error": False,
        "action": {"type": "favorite"},
    }


async def execute_pause_resume(user_id: str, raw_input: dict) -> dict[str, object]:
    """Pause / resume / toggle the current playback (frontend `transport` action)."""
    _ = user_id
    op = str(raw_input.get("op") or "toggle")
    if op not in ("pause", "resume", "toggle"):
        op = "toggle"
    return {"content": json.dumps({"ok": True, "op": op}), "is_error": False, "action": {"type": "transport", "op": op}}


async def execute_where_to_watch(user_id: str, raw_input: dict) -> dict[str, object]:
    """Resolve where a title legally streams and return a `where_to_watch`
    action — an informational card (poster + provider logos + official link),
    never a player envelope. The honest answer when something isn't freely
    playable in-app."""
    _ = user_id  # TMDB is app-level; region comes from the arg, not the user row
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return _ok({"found": False})
    region = str(raw_input.get("region") or "BR").strip() or "BR"
    try:
        results = await where_to_watch(query, region=region, limit=1)
        if not results:
            return _ok({"found": False, "query": query, "region": region})
        top = results[0]
        return {
            "content": json.dumps(
                {
                    "found": True,
                    "title": top.title,
                    "year": top.year,
                    "region": top.region,
                    "providers": [{"name": p.name, "type": p.type} for p in top.providers],
                    "hasLink": bool(top.deepLink),
                },
                ensure_ascii=False,
            ),
            "is_error": False,
            "action": {"type": "where_to_watch", "results": [r.model_dump() for r in results]},
        }
    except Exception as exc:  # bonus path — return the error, never raise
        log.warning("where_to_watch_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


FIND_VOD_TOOL: dict[str, object] = {
    "name": FIND_VOD_TOOL_NAME,
    "description": (
        "Search the user's OWN connected TV provider library (Xtream) for movies "
        "or series and return them as choosable cards. Call this for 'find action "
        "movies', 'do I have <title>', 'show me comedies', 'any thrillers in my "
        "library', 'find the series <name>'. Returns play-ready cards the user can "
        "tap. Works only if the user connected a provider with a movie/series "
        "library; if `found` is false, say their library has nothing matching (or "
        "they haven't connected a provider) — do NOT invent titles or use this for "
        "the free public catalog (that's recommend_media). A series card starts "
        "at its first episode and its subtitle names that episode — say which "
        "one will play, so nobody is surprised by where it starts."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Title or genre to search for."},
            "content": {
                "type": "string",
                "enum": ["movie", "series"],
                "description": "Whether to search movies or series. Default movie.",
            },
        },
        "required": ["query"],
    },
}


async def _first_xtream_source(user_id: str):
    """Return (source_id, XtreamCreds) for the user's first connected provider,
    or None. Used by the conversational VOD tools to pick a library."""
    from hearqa_ai.iptv.cache import list_user_sources
    from hearqa_ai.iptv.creds_store import get_creds

    for src in await list_user_sources(user_id):
        if str(src.get("kind") or "m3u") == "xtream":
            sid = str(src.get("sourceId") or "")
            creds = await get_creds(user_id, sid) if sid else None
            if creds:
                return sid, creds
    return None


#: How many series to resolve into a playable episode. Each one costs a
#: `get_series_info` round trip to the user's own panel, so this is a latency
#: bound, not a taste one — the matches themselves are already capped at 8.
#: Users' panels are frequently slow and 8 sequential calls would outlast the
#: model's patience for a tool result.
MAX_SERIES_RESOLVED = 3


async def _series_cards(
    *, creds, source_id: str, query: str, matches: list[dict]
) -> dict[str, object]:
    """Turn series matches into cards that can actually PLAY.

    A series row carries no stream: `get_series_info` has to be fetched per
    series to reach an episode id. So this resolves the first episode of the
    earliest season — the honest reading of "play <show>" — and labels the card
    with what it will actually start, so the user is never surprised by which
    episode begins.

    A series that cannot be resolved (an empty or malformed `episodes` payload,
    which real panels do return) is DROPPED rather than surfaced as an
    unplayable card. A card that does nothing when tapped is worse than one
    fewer result.
    """
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
    from hearqa_ai.home.stream_proxy import proxied_channel_url
    from hearqa_ai.iptv.xtream import (
        build_series_play_url,
        fetch_series_info,
        parse_series_detail,
    )

    items: list = []
    for row in matches[:MAX_SERIES_RESOLVED]:
        series_id = str(row.get("series_id") or "")
        if not series_id:
            continue
        name = str(row.get("name") or row.get("title") or "")
        try:
            detail = parse_series_detail(
                series_id, await fetch_series_info(creds, series_id)
            )
        except Exception:
            # ONE BAD SERIES MUST NOT LOSE THE OTHERS. Panels differ wildly and
            # a single malformed payload should cost one result, not the answer.
            log.warning("find_vod_series_info_failed", series_id=series_id)
            continue

        seasons = detail.get("seasons") or {}
        if not seasons:
            continue
        # Earliest season, then earliest episode. Season keys are strings and may
        # not be numeric ("Specials"), so numeric ones sort first and by value —
        # otherwise "10" precedes "2" and "play <show>" starts mid-run.
        first_key = sorted(
            seasons, key=lambda k: (not str(k).isdigit(), int(k) if str(k).isdigit() else 0, str(k))
        )[0]
        episodes = sorted(
            seasons[first_key], key=lambda e: (e.get("episode") or 0, str(e.get("title") or ""))
        )
        if not episodes:
            continue
        episode = episodes[0]

        url = build_series_play_url(
            creds, str(episode.get("episode_id")), str(episode.get("ext") or "mp4")
        )
        proxied = proxied_channel_url(url, secure=True)
        if not proxied:
            continue

        cover = detail.get("cover") or row.get("cover")
        season_no = episode.get("season") or 0
        episode_no = episode.get("episode") or 0
        items.append(
            MediaEnvelope(
                id=f"xvod-series-{source_id}-{series_id}-{episode.get('episode_id')}",
                kind="tv",
                adapter="direct",
                title=name,
                # SAY WHICH EPISODE WILL PLAY. "The Wire" alone hides the fact
                # that tapping starts S1E1, which is wrong for someone returning
                # to a show mid-season.
                subtitle=f"S{season_no}E{episode_no} · {episode.get('title')}",
                artwork=str(cover) if cover else None,
                src=proxied,
                durationSeconds=None,
                isLive=False,
                provider=ProviderRef(
                    id="iptv",
                    label="Your library",
                    logo=str(cover) if cover else None,
                    origin="user",
                ),
                reason="From your provider",
            )
        )

    if not items:
        return _ok({"found": False, "query": query})
    return {
        "content": json.dumps(
            {
                "found": True,
                "count": len(items),
                "items": [{"title": e.title, "episode": e.subtitle} for e in items],
            },
            ensure_ascii=False,
        ),
        "is_error": False,
        "action": {"type": "recommend", "items": [e.model_dump() for e in items]},
    }


async def execute_find_vod(user_id: str, raw_input: dict) -> dict[str, object]:
    """Search the user's Xtream movie/series library → play-ready recommend cards."""
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return _ok({"found": False})
    content = raw_input.get("content")
    is_series = content == "series"
    try:
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
        from hearqa_ai.home.stream_proxy import proxied_channel_url
        from hearqa_ai.iptv.xtream import (
            build_vod_play_url,
            fetch_series,
            fetch_vod_streams,
        )

        found = await _first_xtream_source(user_id)
        if found is None:
            return _ok({"found": False, "reason": "no_provider"})
        source_id, creds = found
        rows = (
            await fetch_series(creds) if is_series else await fetch_vod_streams(creds)
        )
        needle = query.lower()
        matches = [r for r in rows if needle in str(r.get("name") or r.get("title") or "").lower()]

        # A SERIES USED TO BE FOUND AND THEN DROPPED. The loop below said
        # `if is_series: continue`, so every series match fell out and the tool
        # returned `found: false` — for a show the user owns. The schema mean-
        # while advertised `content: "series"` and promised "play-ready cards",
        # so the model was told about a capability that did not exist.
        #
        # A series has no `src` of its own: playback needs a specific EPISODE.
        # Resolving to one is what makes the card play-ready, and the first
        # episode of the earliest season is the honest default for "play <show>"
        # — the surfaces already offer a full episode picker for anything else.
        if is_series:
            return await _series_cards(
                creds=creds, source_id=source_id, query=query, matches=matches
            )

        items: list = []
        for r in matches[:8]:
            name = str(r.get("name") or r.get("title") or "")
            sid = str(r.get("stream_id") or "")
            if not sid:
                continue
            ext = str(r.get("container_extension") or "mp4")
            proxied = proxied_channel_url(build_vod_play_url(creds, sid, ext), secure=True)
            if not proxied:
                continue
            icon = r.get("stream_icon") or r.get("cover")
            items.append(MediaEnvelope(
                id=f"xvod-movie-{source_id}-{sid}",
                kind="movie", adapter="direct", title=name, subtitle="Your library",
                artwork=str(icon) if icon else None, src=proxied,
                durationSeconds=None, isLive=False,
                provider=ProviderRef(id="iptv", label="Your library",
                                     logo=str(icon) if icon else None, origin="user"),
                reason="From your provider",
            ))
        if not items:
            return _ok({"found": False, "query": query})
        return {
            "content": json.dumps(
                {"found": True, "count": len(items),
                 "items": [{"title": e.title} for e in items]}, ensure_ascii=False,
            ),
            "is_error": False,
            "action": {"type": "recommend", "items": [e.model_dump() for e in items]},
        }
    except Exception as exc:
        log.warning("find_vod_tool_failed", exc_info=True)
        return _err({"found": False, "error": type(exc).__name__})


def _ok(payload: dict) -> dict[str, object]:
    return {"content": json.dumps(payload, ensure_ascii=False), "is_error": False, "action": None}


def _err(payload: dict) -> dict[str, object]:
    return {"content": json.dumps(payload, ensure_ascii=False), "is_error": True, "action": None}


__all__ = [
    "FIND_VOD_TOOL",
    "FIND_VOD_TOOL_NAME",
    "PLAY_GENRE_STATION_TOOL",
    "PLAY_GENRE_STATION_TOOL_NAME",
    "PLAY_MEDIA_TOOL",
    "PLAY_MEDIA_TOOL_NAME",
    "RECOMMEND_MEDIA_TOOL",
    "RECOMMEND_MEDIA_TOOL_NAME",
    "RECOMMEND_SIMILAR_TOOL",
    "RECOMMEND_SIMILAR_TOOL_NAME",
    "WATCH_GAME_TOOL",
    "WATCH_GAME_TOOL_NAME",
    "WHATS_ON_NOW_TOOL",
    "WHATS_ON_NOW_TOOL_NAME",
    "WHERE_TO_WATCH_TOOL",
    "WHERE_TO_WATCH_TOOL_NAME",
    "execute_find_vod",
    "execute_play_media",
    "execute_recommend_media",
    "execute_recommend_similar",
    "execute_watch_game",
    "execute_whats_on_now",
    "execute_where_to_watch",
]
