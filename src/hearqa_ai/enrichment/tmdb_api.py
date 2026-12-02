"""Thin TMDB v3 client for enrichment — search + one full-details call.

TMDB's free Developer tier has NO daily quota (just ~50 req/s) and one app key
serves everyone; we add a GLOBAL cache on top so each unique title is fetched
once for the whole platform (see service.py). `append_to_response` pulls credits,
external ids, keywords, videos, certifications + recommendations in ONE request.
"""

from __future__ import annotations

import os

import httpx

from hearqa_ai.enrichment.schemas import CastMember, TitleEnrichment
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

API_BASE = "https://api.themoviedb.org/3"
IMG_BASE = "https://image.tmdb.org/t/p"
MAX_CAST = 12  # top-billed only — bounds the graph fan-out per title

# TMDB requires SOME language on every call. We always pass the user's locale
# first; this is the LAST-RESORT fallback used only when (a) no caller locale is
# supplied at all, or (b) TMDB genuinely has no text in the user's language.
# English earns the spot purely because it has the widest TMDB coverage — it is a
# fallback, never a default preference. This is an international app.
_FALLBACK_LANG = "en-US"


def token() -> str | None:
    return os.environ.get("TMDB_READ_ACCESS_TOKEN", "").strip() or None


def _headers(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}", "accept": "application/json"}


# A SINGLE shared AsyncClient across all TMDB calls. Creating a fresh
# httpx.AsyncClient per call (the old pattern) meant a new TLS handshake +
# connection every time — measured ~33x slower than a shared, keep-alive pool
# under the indexer's concurrency (20 concurrent searches: 9.4s → 0.29s). Lazily
# (re)created so it binds to the running event loop / Lambda container and heals
# if ever closed. Auth/language vary PER REQUEST (passed to .get), so one client
# serves every caller.
_client: httpx.AsyncClient | None = None


def _client_instance() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=8.0,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
    return _client


def img(path: str | None, size: str = "w500") -> str | None:
    return f"{IMG_BASE}/{size}{path}" if path else None


async def fetch_season(tmdb_id: int, season_number: int, language: str = _FALLBACK_LANG) -> list[dict]:
    """TMDB per-EPISODE data for one season — still image, name, overview, air date,
    runtime, rating. Reliable + LOCALIZED (works for any-language source), powering a
    Netflix-style episode list. Empty list on any miss (the provider's episodes still
    play — this is purely the metadata layer)."""
    tok = token()
    if not tok:
        return []
    try:
        r = await _client_instance().get(
            f"{API_BASE}/tv/{tmdb_id}/season/{season_number}",
            params={"language": language or _FALLBACK_LANG},
            headers=_headers(tok),
        )
        r.raise_for_status()
        eps = r.json().get("episodes", []) or []
    except httpx.HTTPError as exc:
        log.warning("tmdb_season_failed", tmdb_id=tmdb_id, season=season_number, error=str(exc))
        return []
    out: list[dict] = []
    for e in eps:
        out.append({
            "episode_number": int(e.get("episode_number") or 0),
            "name": str(e.get("name") or ""),
            "overview": str(e.get("overview") or ""),
            "still": img(e.get("still_path"), "w300"),
            "air_date": (e.get("air_date") or None),
            "runtime": (int(e["runtime"]) if e.get("runtime") else None),
            "vote_average": (round(float(e["vote_average"]), 1) if e.get("vote_average") else None),
        })
    return out


async def fetch_genre_list(language: str = _FALLBACK_LANG) -> list[dict]:
    """TMDB's canonical movie + TV genre list, LOCALIZED — ``[{id, name}]`` deduped
    by id. The single source of truth for the genre picker (web/onboarding): the
    user stores stable genre IDS, the UI shows TMDB's localized names — so genre
    preference works in any language with zero hardcoded/overfit genre strings."""
    tok = token()
    if not tok:
        return []
    out: dict[int, str] = {}
    try:
        client = _client_instance()
        for kind in ("movie", "tv"):
            r = await client.get(
                f"{API_BASE}/genre/{kind}/list",
                params={"language": language or _FALLBACK_LANG}, headers=_headers(tok),
            )
            r.raise_for_status()
            for g in r.json().get("genres", []):
                if g.get("id") and g.get("name"):
                    out.setdefault(int(g["id"]), str(g["name"]))
    except httpx.HTTPError as exc:
        log.warning("tmdb_genre_list_failed", error=str(exc))
        return []
    return [{"id": gid, "name": name} for gid, name in out.items()]


async def search(query: str, *, year: str | None, kind: str | None, language: str = _FALLBACK_LANG) -> list[dict]:
    """Best movie/TV matches for a cleaned title (most popular first).

    ``language`` (e.g. ``pt-BR``) makes TMDB return the LOCALIZED title in each
    result's ``title``/``name`` field, so a localized provider title ("A Origem")
    can be matched against its localized TMDB title — not only the English one.
    TMDB still searches across original + translated titles regardless, so an
    English-named entry also matches via ``original_title``."""
    tok = token()
    if not tok or not query:
        return []
    path = "/search/tv" if kind == "tv" else "/search/movie" if kind == "movie" else "/search/multi"
    params: dict[str, str] = {"query": query, "include_adult": "false", "language": language or _FALLBACK_LANG}
    if year:
        params["year"] = year
        params["first_air_date_year"] = year
    try:
        r = await _client_instance().get(f"{API_BASE}{path}", params=params, headers=_headers(tok))
        r.raise_for_status()
        results = r.json().get("results", [])
    except httpx.HTTPError as exc:
        log.warning("tmdb_search_failed", query=query[:40], error=str(exc))
        return []
    # /search/multi mixes people in — keep only titles. Single-type endpoints
    # have no media_type, so stamp it.
    out = []
    for x in results:
        mt = x.get("media_type") or kind or ("tv" if "name" in x and "title" not in x else "movie")
        if mt in ("movie", "tv") and x.get("id"):
            x["media_type"] = mt
            out.append(x)
    out.sort(key=lambda x: float(x.get("popularity") or 0), reverse=True)
    return out


async def fetch_person(person_id: int, language: str | None = None) -> dict | None:
    """Person detail for the actor page header — name, a larger photo, and a
    short bio, LOCALIZED to ``language`` (this is an international app; a PT/JA/KO
    user should read the actor's bio in their language, not English). TMDB has no
    per-language translation for many bios, so we fall back to English only when
    the localized bio is empty. Best-effort; None on any failure."""
    tok = token()
    if not tok:
        return None
    lang = language or _FALLBACK_LANG          # the user's locale; English only if none given
    lang2 = (lang.split("-")[0] or "en").lower()
    try:
        r = await _client_instance().get(
            f"{API_BASE}/person/{person_id}", params={"language": lang},
            headers=_headers(tok),
        )
        r.raise_for_status()
        d = r.json()
        bio = (d.get("biography") or "").strip()
        # LAST RESORT: no bio in the user's language → fill from English (one cheap
        # extra call, only when missing) so a non-English user gets a bio, not a blank.
        if not bio and lang2 != "en":
            er = await _client_instance().get(
                f"{API_BASE}/person/{person_id}", params={"language": _FALLBACK_LANG},
                headers=_headers(tok),
            )
            er.raise_for_status()
            d["biography"] = er.json().get("biography") or ""
    except httpx.HTTPError as exc:
        log.warning("tmdb_person_failed", person_id=person_id, error=str(exc))
        return None
    bio = (d.get("biography") or "").strip()
    # Keep the bio tight for a 10-foot card — first paragraph, capped.
    if bio:
        bio = bio.split("\n\n")[0][:600]
    return {
        "person_id": person_id,
        "name": d.get("name") or "",
        "profile": img(d.get("profile_path"), "w342"),
        "biography": bio or None,
        "known_for": d.get("known_for_department") or None,
    }


def _age_rating(payload: dict, media_type: str, region: str) -> str | None:
    region = region.upper()
    if media_type == "movie":
        for entry in (payload.get("release_dates") or {}).get("results", []):
            if entry.get("iso_3166_1") == region:
                for rd in entry.get("release_dates", []):
                    cert = (rd.get("certification") or "").strip()
                    if cert:
                        return cert
    else:
        for entry in (payload.get("content_ratings") or {}).get("results", []):
            if entry.get("iso_3166_1") == region and (entry.get("rating") or "").strip():
                return entry["rating"].strip()
    return None


def _trailer_key(payload: dict, lang2: str) -> str | None:
    """Prefer a trailer in the user's language (e.g. a PT "Trailer Dublado"),
    then English, then anything — so a BR viewer doesn't get an English trailer
    when a Portuguese one exists. `lang2` is the 2-letter code (pt/es/…)."""
    vids = [v for v in (payload.get("videos") or {}).get("results", [])
            if v.get("site") == "YouTube" and v.get("key")]
    for types, lng in ((("Trailer",), lang2), (("Teaser",), lang2),
                       (("Trailer",), "en"), (("Teaser",), "en")):
        for v in vids:
            if v.get("type") in types and (v.get("iso_639_1") or "").lower() == lng:
                return v["key"]
    for v in vids:  # last resort: any trailer/teaser
        if v.get("type") in ("Trailer", "Teaser"):
            return v["key"]
    return None


_SIMILAR_CAP = 40


def _merge_similar(d: dict) -> list[int]:
    """Union of the title's `recommendations` then `similar` TMDB-id lists, de-duped,
    order-preserving (recommendations first = highest quality). The pool the owned-
    catalog ranker draws from — bigger is better, it's trimmed per-user downstream."""
    out: list[int] = []
    seen: set[int] = set()
    for block in ("recommendations", "similar"):
        for r in ((d.get(block) or {}).get("results") or []):
            tid = r.get("id")
            if isinstance(tid, int) and tid not in seen:
                seen.add(tid)
                out.append(tid)
                if len(out) >= _SIMILAR_CAP:
                    return out
    return out


async def fetch_details(tmdb_id: int, media_type: str, region: str, lang: str = _FALLBACK_LANG) -> TitleEnrichment | None:
    """One full-details call → a TitleEnrichment (credits, certs, ids, keywords…),
    localized to `lang` (the synopsis, genres and trailer come back in that
    language). `include_video_language` keeps both the localized and English
    trailers in the /videos list so `_trailer_key` can prefer the localized one."""
    tok = token()
    if not tok:
        return None
    lang2 = (lang.split("-")[0] or "en").lower()
    cert_block = "release_dates" if media_type == "movie" else "content_ratings"
    # Pull BOTH similarity lists in the one details call. `recommendations` is TMDB's
    # strong, behaviour-driven list (the same engine the TMDB site uses); `similar` is the
    # older keyword/genre list — weaker alone but it widens the candidate pool so the
    # downstream embedding+signal ranker (enrichment/similar.py) has more owned titles to
    # surface. Union below; the ranker, not TMDB order, decides the final rail.
    append = f"credits,external_ids,keywords,videos,recommendations,similar,{cert_block}"
    try:
        client = _client_instance()
        r = await client.get(f"{API_BASE}/{media_type}/{tmdb_id}", params={
            "append_to_response": append, "language": lang,
            "include_video_language": f"{lang2},en",
        }, headers=_headers(tok), timeout=10.0)
        r.raise_for_status()
        d = r.json()
        # TMDB often lacks a localized SYNOPSIS even when the title/genres are
        # localized → fall back to the English overview/tagline (one extra cheap
        # call, only when missing; cached afterward) so the page is never blank.
        if lang2 != "en" and not (d.get("overview") or "").strip():
            try:
                er = await client.get(
                    f"{API_BASE}/{media_type}/{tmdb_id}", params={"language": _FALLBACK_LANG},
                    headers=_headers(tok), timeout=10.0,
                )
                er.raise_for_status()
                en = er.json()
                d["overview"] = en.get("overview") or d.get("overview")
                d["tagline"] = d.get("tagline") or en.get("tagline")
            except httpx.HTTPError:
                pass
    except httpx.HTTPError as exc:
        log.warning("tmdb_details_failed", tmdb_id=tmdb_id, error=str(exc))
        return None

    date = d.get("release_date") or d.get("first_air_date") or ""
    credits = d.get("credits") or {}
    cast = [
        CastMember(person_id=c["id"], name=c.get("name") or "", character=c.get("character") or None, profile=img(c.get("profile_path"), "w185"))
        for c in (credits.get("cast") or [])[:MAX_CAST] if c.get("id")
    ]
    director = next((c.get("name") for c in (credits.get("crew") or []) if c.get("job") == "Director"), None)
    kw_block = d.get("keywords") or {}
    keywords = [k.get("name") for k in (kw_block.get("keywords") or kw_block.get("results") or []) if k.get("name")][:10]
    collection = d.get("belongs_to_collection") or {}
    runtime = d.get("runtime")
    if runtime is None:
        ep = d.get("episode_run_time") or []
        runtime = ep[0] if ep else None

    return TitleEnrichment(
        tmdb_id=tmdb_id, media_type=media_type,
        title=d.get("title") or d.get("name") or "Untitled",
        original_title=d.get("original_title") or d.get("original_name"),
        year=(date[:4] or None),
        overview=d.get("overview") or None,
        tagline=d.get("tagline") or None,
        rating=d.get("vote_average") or None,
        vote_count=d.get("vote_count") or None,
        popularity=d.get("popularity") or None,
        age_rating=_age_rating(d, media_type, region),
        genres=[g.get("name") for g in (d.get("genres") or []) if g.get("name")],
        genre_ids=[int(g["id"]) for g in (d.get("genres") or []) if g.get("id")],
        keywords=keywords,
        runtime=runtime,
        poster=img(d.get("poster_path"), "w500"),
        backdrop=img(d.get("backdrop_path"), "w780"),
        imdb_id=(d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id"),
        trailer=_trailer_key(d, lang2),
        collection_id=collection.get("id"),
        collection_name=collection.get("name"),
        cast=cast,
        director=director,
        # Union of recommendations (first, higher-quality) + similar, de-duped, order-
        # preserving. Capped generously — the per-user owned intersection + the ranker
        # trim it down; a bigger pool just means fewer empty "More like this" rails.
        similar=_merge_similar(d),
        # Origin: production countries (movie) or origin_country (tv), + original language.
        countries=[c.get("name") for c in (d.get("production_countries") or []) if c.get("name")]
                  or list(d.get("origin_country") or []),
        original_language=d.get("original_language") or None,
        # TV-only: TMDB returns these at the top level of /tv/{id}; absent for movies.
        number_of_seasons=d.get("number_of_seasons") if media_type == "tv" else None,
        number_of_episodes=d.get("number_of_episodes") if media_type == "tv" else None,
    )
