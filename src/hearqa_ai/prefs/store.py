"""DynamoDB store for per-user CONTENT preferences.

  PK = USER#{user_id}   SK = CONTENT_PREFS

Single-writer row (only this service writes it) → ``put_item`` is safe. Only
str/list-of-str/int attrs at top level (boto3 rejects float; a list of strings is
fine). A miss returns the empty default so the Home falls back to its generic order.
"""

from __future__ import annotations

from hearqa_ai.shared.dynamodb import get_item, put_item

_SK = "CONTENT_PREFS"
_MAX_GENRES = 24
_MAX_TEAMS = 24
_MAX_MUSIC = 24
# Countries a user browses music from. Capped low ON PURPOSE: each one becomes a
# visible section on the Home screen, so a list of 30 is not a preference, it is
# an unusable wall. Eight is far more than anyone has used.
_MAX_MUSIC_COUNTRIES = 8


def _pk(user_id: str) -> str:
    return f"USER#{user_id}"


def _clean_list(raw: object, cap: int) -> list[str]:
    return [str(g).strip() for g in raw if str(g).strip()][:cap] if isinstance(raw, list) else []


def _clean_countries(raw: object, cap: int) -> list[str]:
    """ISO-3166 alpha-2 codes: uppercased, de-duplicated, ORDER PRESERVED.

    A separate helper from `_clean_list` because country codes have a
    normalisation rule genres do not: "br" and "BR" are the same market, and
    storing both would render the same shelf twice on the Home screen.

    Order is meaningful and must survive — it is the order the user's sections
    appear in, so it cannot be a set.
    """
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        code = str(item).strip().upper()
        # Two letters exactly. Anything else is not a market and would only
        # produce an empty section further down the line.
        if len(code) == 2 and code.isalpha() and code not in out:
            out.append(code)
    return out[:cap]


async def get_content_prefs(user_id: str) -> dict:
    """Content + music prefs — empty lists on a cold row.
    `teams` = favorite team names (EPG matching); `genres` = TMDB genre ids for
    VOD biasing; `musicGenres`/`musicArtists` = favorite music genres + artists
    (free-text) that seed the music taste profile; `musicLanguage` = preferred
    music language (BCP-47-ish)."""
    row = await get_item(_pk(user_id), _SK)
    if not row:
        return {
            "genres": [], "teams": [], "country": None,
            "musicGenres": [], "musicArtists": [], "musicLanguage": None,
            "musicCountries": [], "homeCountry": None, "showAdult": False,
        }
    home_country = str(row.get("homeCountry") or "") or None
    music_countries = _clean_countries(row.get("musicCountries"), _MAX_MUSIC_COUNTRIES)
    return {
        "genres": _clean_list(row.get("genres"), _MAX_GENRES),
        "teams": _clean_list(row.get("teams"), _MAX_TEAMS),
        "country": str(row.get("country") or "") or None,
        "musicGenres": _clean_list(row.get("musicGenres"), _MAX_MUSIC),
        "musicArtists": _clean_list(row.get("musicArtists"), _MAX_MUSIC),
        "musicLanguage": str(row.get("musicLanguage") or "") or None,
        # Account-level "show adult content" maturity setting — one place, honored by
        # every device (TV + phone remote), so it's set once and syncs (unlike the old
        # per-device localStorage toggle).
        "showAdult": bool(row.get("showAdult")),
        # Cultural "home" — where the user's MUSIC is from, distinct from `country`
        # (geo/market, locale-derived, used for IPTV region). Drives the regional
        # rails + cold-start; user-set so a Brazilian in Spain stays Brazilian.
        "homeCountry": home_country,
        # The markets this user browses music from. A LIST because a person can
        # want music from several places at once — not because of any one user.
        #
        # DISTINCT FROM `homeCountry`, deliberately. Home is where your music
        # identity is from; there is exactly one and it does not change when you
        # move. These are the shelves you want to see, and wanting Spanish music
        # says nothing about being Spanish.
        #
        # Seeded from `homeCountry` when unset so an existing user opens on their
        # own market rather than on nothing. A default, not a migration: the
        # first explicit save replaces it.
        "musicCountries": music_countries or ([home_country] if home_country else []),
    }


async def put_content_prefs(
    user_id: str,
    *,
    genres: list[str],
    teams: list[str],
    country: str | None,
    music_genres: list[str] | None = None,
    music_artists: list[str] | None = None,
    music_language: str | None = None,
    home_country: str | None = None,
    music_countries: list[str] | None = None,
    show_adult: bool = False,
) -> None:
    """Overwrite the user's content+music prefs (full row — single writer). The
    caller pre-merges with the current row, so missing music args default to []."""
    await put_item(_pk(user_id), _SK, {
        "genres": _clean_list(genres, _MAX_GENRES),
        "teams": _clean_list(teams, _MAX_TEAMS),
        "country": (country or "")[:4],
        "musicGenres": _clean_list(music_genres or [], _MAX_MUSIC),
        "musicArtists": _clean_list(music_artists or [], _MAX_MUSIC),
        "musicLanguage": (music_language or "")[:8],
        "homeCountry": (home_country or "")[:4],
        "musicCountries": _clean_countries(music_countries or [], _MAX_MUSIC_COUNTRIES),
        "showAdult": bool(show_adult),
    })
