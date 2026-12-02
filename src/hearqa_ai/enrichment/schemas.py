"""Shapes for title enrichment (movies/series metadata + the graph edges).

A `TitleEnrichment` is GLOBAL + content-identity-keyed (by tmdb_id), so it's
shared across all users/sources and survives channel refreshes (the volatile
CHAN# rows reference it; it never lives on them). See `enrichment/store.py`.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CastMember(BaseModel):
    person_id: int
    name: str
    character: str | None = None
    profile: str | None = None  # image URL


class TitleEnrichment(BaseModel):
    tmdb_id: int
    media_type: str  # "movie" | "tv"
    title: str
    original_title: str | None = None
    year: str | None = None
    overview: str | None = None
    tagline: str | None = None
    rating: float | None = None        # TMDB vote_average (0–10)
    vote_count: int | None = None
    popularity: float | None = None
    age_rating: str | None = None      # region certification, e.g. BR "16"
    genres: list[str] = Field(default_factory=list)        # localized display names
    genre_ids: list[int] = Field(default_factory=list)     # TMDB genre ids — STABLE
    # across languages, so genre preference/biasing is language-independent (a
    # PT "Ação" and an EN "Action" are the same id 28). Parallel to `genres`.
    keywords: list[str] = Field(default_factory=list)
    runtime: int | None = None         # minutes (movie) / avg episode (tv)
    poster: str | None = None
    backdrop: str | None = None
    imdb_id: str | None = None
    trailer: str | None = None         # YouTube key
    collection_id: int | None = None
    collection_name: str | None = None
    cast: list[CastMember] = Field(default_factory=list)  # top-billed only
    director: str | None = None
    similar: list[int] = Field(default_factory=list)      # tmdb ids
    # Origin signals — ground the cinematic-profile LLM (a "1978 Brazilian erotic drama"
    # → pornochanchada) and help cluster national/era movements. ISO names + 2-letter lang.
    countries: list[str] = Field(default_factory=list)    # production / origin country names
    original_language: str | None = None                  # ISO-639-1 (e.g. "pt", "ja", "it")
    # Series shape — TMDB /tv gives these; None for movies. Lets the hero/cards show
    # "N seasons" (or "N episodes" for a single-season show) the way Netflix/Apple/Prime do,
    # without loading the full per-source SeriesDetail.
    number_of_seasons: int | None = None
    number_of_episodes: int | None = None
