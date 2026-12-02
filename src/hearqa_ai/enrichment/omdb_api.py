"""Thin OMDb client — real IMDb ratings, keyed by the imdb_id we already store.

OMDb's free tier is a SHARED 1000/day cap, so this is only ever called for a
detail-page view (not per card) AND the result is GLOBAL-cached by imdb_id forever
(ratings are stable) — one fetch per title for the whole platform. International:
IMDb ratings are global + language-independent. No key configured → returns None
and the UI just shows the TMDB ★ alone (graceful)."""

from __future__ import annotations

import os

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

OMDB_BASE = "https://www.omdbapi.com/"


def _key() -> str | None:
    # os.environ first (Lambda), then Settings (which loads the repo .env by
    # absolute path) — otherwise a local run silently has no key and the
    # provider returns nothing instead of failing.
    if "OMDB_API_KEY" in os.environ:
        # SET-BUT-EMPTY means deliberately disabled (the
        # terraform.tfvars-loss scenario the degradation tests
        # simulate). Falling back to Settings there would hide
        # exactly the outage those tests exist to catch.
        return os.environ["OMDB_API_KEY"].strip() or None
    return (getattr(get_settings(), "omdb_api_key", "") or "").strip() or None


async def fetch_imdb_rating(imdb_id: str) -> float | None:
    """IMDb rating (0–10) for an ``tt…`` id, or None (no key / no rating / error)."""
    key = _key()
    if not key or not imdb_id.startswith("tt"):
        return None
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(OMDB_BASE, params={"i": imdb_id, "apikey": key})
            r.raise_for_status()
            d = r.json()
        val = d.get("imdbRating")
        if val and val != "N/A":
            return round(float(val), 1)
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        log.warning("omdb_failed", imdb_id=imdb_id, error=str(exc))
    return None
