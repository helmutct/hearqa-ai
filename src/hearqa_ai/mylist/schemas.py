"""My List request/response models. snake_case JSON to match the iptv/enrichment
endpoints the TV already consumes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class MyListItem(BaseModel):
    item_id: str
    tmdb_id: int | None = None
    title: str
    poster: str | None = None
    kind: str = "movie"          # "movie" | "series"
    source_id: str | None = None
    play_id: str | None = None   # streamId (movie) / series streamId
    ext: str | None = None
    year: str | None = None
    added_at: int = 0
    # Joined from the global TMDB enrichment at read time (absent until the title is
    # enriched globally). The TV renders ★ + age badge + genres when present.
    rating: float | None = None
    genres: list[str] | None = None
    age_rating: str | None = None


class AddMyListRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    tmdb_id: int | None = Field(default=None)
    poster: str | None = Field(default=None, max_length=512)
    kind: str = Field(default="movie", max_length=10)
    source_id: str | None = Field(default=None, max_length=80)
    play_id: str | None = Field(default=None, max_length=80)
    ext: str | None = Field(default=None, max_length=10)
    year: str | None = Field(default=None, max_length=4)


class MyListResponse(BaseModel):
    items: list[MyListItem]
