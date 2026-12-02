"""`/v1/enrich/*` — lazy title enrichment + the relation graph.

  POST /v1/enrich                       → enrich one title (cached/fetched); 204 = no match
  GET  /v1/enrich/title/{tmdbId}        → cached enrichment by id
  GET  /v1/enrich/person/{personId}/titles → graph: every title with this person
  GET  /v1/enrich/collection/{cid}      → graph: the franchise's titles

Authed (portal JWT). Enrichment is global/shared metadata; the AI tail-matcher it
may trigger is a platform task (Nova Micro), NOT charged to the user's AI quota.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.enrichment import (
    catalog_service,
    catalog_store,
    omdb_api,
    service,
    similar,
    store,
    tmdb_api,
)
from hearqa_ai.enrichment.schemas import TitleEnrichment
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.auth import AuthError, MaintenanceModeError, validate_jwt

log = get_logger(__name__)

router = APIRouter(prefix="/v1/enrich", tags=["enrich"])
# The user's owned-library discovery rails live under their own prefix.
catalog_router = APIRouter(prefix="/v1/catalog", tags=["catalog"])


class EnrichRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    year: str | None = Field(default=None, max_length=4)
    kind: str | None = Field(default=None)        # "movie" | "tv"
    tmdb_id: int | None = Field(default=None)      # source-provided (Tier 0)
    region: str = Field(default="US", max_length=4)   # neutral default, not BR-overfit


def _require_auth(authorization: str | None) -> None:
    try:
        validate_jwt(authorization)
    except MaintenanceModeError as exc:
        raise HTTPException(status_code=403, detail="Your account isn't enabled yet.") from exc
    except AuthError as exc:
        raise HTTPException(status_code=401, detail="Please sign in again.") from exc


@router.post("", response_model=None)
async def enrich_title(
    req: EnrichRequest,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> TitleEnrichment | Response:
    _require_auth(authorization)
    enr = await service.enrich(
        req.title, year=req.year, kind=req.kind,
        source_tmdb_id=req.tmdb_id, region=req.region or "US",
    )
    return enr if enr else Response(status_code=204)


@router.get("/title/{tmdb_id}", response_model=None)
async def get_title(
    tmdb_id: int,
    kind: str | None = Query(default=None, description="movie|tv — disambiguates the TMDB id (see enrichment/store.py). Best-effort dual lookup when omitted."),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> TitleEnrichment | Response:
    """LEGACY / currently unused by any client (kept for compatibility). tmdb_id alone
    is ambiguous — a movie and a TV show can share the same numeric id (see
    enrichment/store.py's module docstring) — so when ``kind`` isn't supplied this tries
    "movie" then "tv" and returns whichever is cached, favoring movie (an arbitrary but
    stable tie-break) rather than silently mixing the two."""
    _require_auth(authorization)
    media_types = [store.norm_media_type(kind)] if kind else ["movie", "tv"]
    for mt in media_types:
        enr = await store.get_any_enrichment(tmdb_id, mt)
        if enr:
            return enr
    return Response(status_code=204)


@router.get("/imdb/{imdb_id}")
async def imdb_rating(
    imdb_id: str,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Real IMDb rating for a title (by its ``tt…`` id) — shown on the detail page
    alongside the TMDB ★. Global-cached by imdb_id (incl. negatives), so it's one
    OMDb fetch per title ever. ``{imdb_rating: float|null}``; null when there's no
    OMDb key configured or the title has no IMDb rating."""
    _require_auth(authorization)
    if not imdb_id.startswith("tt"):
        return {"imdb_rating": None}
    checked, cached = await store.get_imdb_rating(imdb_id)
    if checked:
        return {"imdb_rating": cached}
    val = await omdb_api.fetch_imdb_rating(imdb_id)
    try:
        await store.put_imdb_rating(imdb_id, val)
    except Exception:
        log.warning("imdb_cache_write_failed", imdb_id=imdb_id, exc_info=True)
    return {"imdb_rating": val}


@router.get("/genres")
async def genre_list(
    lang: str = Query(default="en-US"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """TMDB's canonical genre list, LOCALIZED — ``{genres: [{id, name}]}``. The
    genre picker (web onboarding + settings) renders these localized names and
    stores the stable IDS, so favorite genres are language-independent and never
    overfit to one language's genre strings."""
    _require_auth(authorization)
    return {"genres": await tmdb_api.fetch_genre_list(lang)}


@router.get("/tv/{tmdb_id}/season/{season}")
async def tv_season_episodes(
    tmdb_id: int,
    season: int,
    lang: str = Query(default="en-US"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """TMDB per-episode metadata (still image, title, overview, runtime, air date,
    rating) for a series season — the rich layer the TV merges onto the provider's
    playable episode list. Localized via ``lang``. Empty when there's no TMDB match
    (the provider titles still play)."""
    _require_auth(authorization)
    eps = await tmdb_api.fetch_season(tmdb_id, season, language=lang)
    return {"episodes": eps}


@router.get("/person/{person_id}/titles")
async def person_titles(
    person_id: int,
    owned: int = Query(default=0),
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """Every title featuring this person. ``owned=1`` filters to titles the caller
    actually has installed (each carrying a play handle) — the default for the TV,
    so a tap plays the user's own copy."""
    person = await store.get_person(person_id)
    titles = await store.titles_by_person(person_id)
    if owned:
        titles = await catalog_store.owned_related(user_sub, titles)
    return {"person": person, "titles": titles}


@router.get("/person/{person_id}")
async def person_detail(
    person_id: int,
    lang: str = "en-US",
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """Actor-page header — name, photo, short bio LOCALIZED to ``lang`` (the
    caller's UI language). Cached per-language on the PERSON# node."""
    _ = user_sub
    person = await store.get_person(person_id, lang)
    if person and person.get("biography"):
        return person
    fetched = await tmdb_api.fetch_person(person_id, language=lang)
    if fetched:
        await store.save_person_detail(fetched, lang)
        return fetched
    return person or {"person_id": person_id, "name": "", "profile": None}


@router.get("/collection/{collection_id}")
async def collection_titles(
    collection_id: int,
    owned: int = Query(default=0),
    user_sub: str = Depends(get_user_sub),
) -> dict:
    titles = await store.franchise(collection_id)
    if owned:
        titles = await catalog_store.owned_related(user_sub, titles)
    return {"titles": titles}


class OwnedRequest(BaseModel):
    tmdb_ids: list[int] = Field(default_factory=list, max_length=60)
    media_type: str = Field(default="movie", max_length=8)


@router.post("/owned")
async def owned_filter(
    req: OwnedRequest,
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """Filter a bare tmdb-id list (a title's `similar` — always ONE media type, see
    enrichment/store.py's module docstring) to the caller's owned titles + play
    handles. LEGACY raw-intersection path (kept for compatibility); the detail page
    now prefers POST /similar, which RANKS the whole owned library."""
    return {"titles": await catalog_store.owned_by_ids(user_sub, req.tmdb_ids, req.media_type)}


class SimilarRequest(BaseModel):
    tmdb_id: int = Field(..., gt=0)
    media_type: str = Field(default="movie", max_length=8)


@router.post("/similar")
async def similar_titles(
    req: SimilarRequest,
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """Ranked, owned-only "More like this" for a seed title — a content-EMBEDDING +
    TMDB-list + genre/keyword/franchise/rating blend (enrichment/similar.py), for
    movies AND series. ``media_type`` is the SEED's TMDB axis — required because a
    movie and a TV show can share the same numeric tmdb_id (see enrichment/store.py's
    module docstring); without it a same-numbered title of the other kind could be
    mistaken for the seed. Returns a full, ordered rail (every card instantly playable).
    Never errors the detail page: on any failure return [] so the rail just hides."""
    try:
        return {"titles": await similar.build_similar(user_sub, req.tmdb_id, req.media_type)}
    except Exception:
        log.error("similar_titles_failed", exc_info=True, tmdb_id=req.tmdb_id)
        return {"titles": []}


@catalog_router.get("/rails")
async def catalog_rails(
    locale: str = Query(default="en", max_length=12),
    kind: str | None = Query(default=None),
    adult: int = Query(default=0),
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """Owned-library discovery rails for the adaptive Home + Movies/Series. `locale` (the
    TV's UI locale) is the language the AI writes the curated category labels in. `kind`
    ("movie"/"series") filters to one type for the Movies/Series browse pages. `adult=1`
    includes provider-flagged adult titles (the browse SafeSearch opt-in; default hides
    them). Never errors: on any failure return empty rails so the screen still renders."""
    k = kind if kind in ("movie", "series") else None
    try:
        return {"rails": await catalog_service.build_rails(
            user_sub, locale=locale, kind=k, include_adult=bool(adult))}
    except Exception:
        log.error("catalog_rails_failed", exc_info=True)
        return {"rails": []}


@catalog_router.get("/owned")
async def catalog_owned(
    kind: str | None = Query(default=None),
    user_sub: str = Depends(get_user_sub),
) -> dict:
    """The caller's owned titles (optionally movie/series) — newest first."""
    return {"titles": await catalog_store.list_owned(user_sub, kind=kind)}
