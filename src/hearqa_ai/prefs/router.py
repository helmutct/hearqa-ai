"""`/v1/prefs/*` — per-user lightweight content preferences.

Captured in the web app (favorite genres + favorite TEAMS) and read by the TV +
web Home: genres bias the VOD rails; teams float their EPG matches in "Live now".
Authed (portal JWT); the user is the canonical sub via ``get_user_sub``.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.logging_config import get_logger
from hearqa_ai.prefs import store

router = APIRouter(prefix="/v1/prefs", tags=["prefs"])
log = get_logger(__name__)

# How long the team-alias warm-up may delay a preferences save. The aliases are
# cached forever after the first call, so this is paid once per team ever —
# but a user pressing Save must never wait on a slow model.
_PREWARM_TIMEOUT_SECONDS = 3.0


class ContentPrefs(BaseModel):
    # All fields optional on PUT: an omitted field (None) keeps the current value,
    # so the genres UI and the teams UI can each save independently without
    # clobbering the other. The GET response always fills them.
    genres: list[str] | None = Field(default=None, max_length=24)
    teams: list[str] | None = Field(default=None, max_length=24)
    country: str | None = Field(default=None, max_length=4)
    # Music preferences (mirror genres/teams: optional → omitted keeps current).
    # Seed the music taste profile / For-You: favorite music genres + artists +
    # a preferred music language. Cold-start (all empty) = curated stations.
    musicGenres: list[str] | None = Field(default=None, max_length=24)
    musicArtists: list[str] | None = Field(default=None, max_length=24)
    musicLanguage: str | None = Field(default=None, max_length=8)
    # Cultural HOME (ISO-3166 alpha-2) — "where your music is from", set by the
    # user, distinct from `country` (geo/market). Drives the regional rails +
    # cold-start so an expat keeps their home scene. Omitted → keeps current.
    homeCountry: str | None = Field(default=None, max_length=4)
    # The markets whose music this user wants to browse (ISO-3166 alpha-2).
    #
    # SEPARATE FROM `homeCountry`, and not a plural of it. Home is where your
    # music identity is from — singular, and it does not change when you move.
    # This is which shelves you want on the Home screen, and wanting Spanish
    # music says nothing about being Spanish.
    #
    # Omitted → keeps current, like every field here. That is what stops the
    # genres UI from silently wiping a country list it knows nothing about.
    musicCountries: list[str] | None = Field(default=None, max_length=8)
    # Account-level maturity setting: show adult content on every device. Omitted (None)
    # on PUT keeps the current value, like the other fields.
    showAdult: bool | None = Field(default=None)


@router.get("/content", response_model=ContentPrefs)
async def get_content(user_sub: str = Depends(get_user_sub)) -> ContentPrefs:
    p = await store.get_content_prefs(user_sub)
    return ContentPrefs(
        genres=p["genres"], teams=p["teams"], country=p["country"],
        musicGenres=p["musicGenres"], musicArtists=p["musicArtists"],
        musicLanguage=p["musicLanguage"], homeCountry=p["homeCountry"],
        musicCountries=p["musicCountries"], showAdult=p["showAdult"],
    )


@router.put("/content", response_model=ContentPrefs)
async def put_content(
    req: ContentPrefs, user_sub: str = Depends(get_user_sub),
) -> ContentPrefs:
    cur = await store.get_content_prefs(user_sub)
    genres = [g.strip() for g in req.genres if g and g.strip()] if req.genres is not None else cur["genres"]
    teams = [t.strip() for t in req.teams if t and t.strip()] if req.teams is not None else cur["teams"]
    country = req.country if req.country is not None else cur["country"]
    music_genres = (
        [g.strip() for g in req.musicGenres if g and g.strip()]
        if req.musicGenres is not None else cur["musicGenres"]
    )
    music_artists = (
        [a.strip() for a in req.musicArtists if a and a.strip()]
        if req.musicArtists is not None else cur["musicArtists"]
    )
    music_language = req.musicLanguage if req.musicLanguage is not None else cur["musicLanguage"]
    home_country = req.homeCountry if req.homeCountry is not None else cur["homeCountry"]
    music_countries = (
        req.musicCountries if req.musicCountries is not None else cur["musicCountries"]
    )
    show_adult = req.showAdult if req.showAdult is not None else cur["showAdult"]
    await store.put_content_prefs(
        user_sub, genres=genres, teams=teams, country=country,
        music_genres=music_genres, music_artists=music_artists, music_language=music_language,
        home_country=home_country, music_countries=music_countries,
        show_adult=show_adult,
    )
    # Pre-warm the multilingual alias set for each team (one cached LLM call per
    # team ever), so the "Live now" team-matching is instant + quality, not regex.
    if req.teams is not None and teams:
        # AWAITED, bounded. This used `asyncio.ensure_future` and then returned
        # immediately — but the service runs behind the AWS Lambda Web Adapter,
        # which freezes the execution environment once the response is flushed,
        # so a task detached at the last statement of a handler may never run.
        # Three other background tasks were found doing exactly nothing today
        # for this reason. A warm-up that never warms is worse than none: it
        # looks free while leaving every later "Live now" match on the slow
        # path, and nothing logs the difference.
        #
        # Bounded because it is now in the response path: saving preferences
        # must not wait on 24 LLM alias lookups if they are slow.
        async def _warm() -> None:
            from hearqa_ai.iptv.live_now import team_aliases
            try:
                await asyncio.wait_for(
                    asyncio.gather(*[team_aliases(t) for t in teams[:24]]),
                    timeout=_PREWARM_TIMEOUT_SECONDS,
                )
                log.info("team_alias_prewarm_done", teams=len(teams[:24]))
            except Exception:
                log.warning("team_alias_prewarm_failed", exc_info=True)

        await _warm()
    return ContentPrefs(
        genres=genres, teams=teams, country=country,
        musicGenres=music_genres, musicArtists=music_artists, musicLanguage=music_language,
        homeCountry=home_country, musicCountries=music_countries,
        showAdult=show_adult,
    )
