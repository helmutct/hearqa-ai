"""LibriVox public-domain audiobook provider.

LibriVox releases volunteer recordings of public-domain books under CC0.
Their public JSON API at https://librivox.org/api/feed/audiobooks/ does
prefix-match on titles via the `^` sigil (e.g. `title=^Pride` returns
every book whose title starts with "Pride"). With `extended=1` the
response embeds the chapter list inline so we get the playable URL in a
single hop — no per-result RSS fetch needed.

For Wave D we surface the *first chapter* listen_url as the playable
src so the existing DirectFileAdapter works without changes. Multi-
chapter navigation (chapter timeline + auto-advance) lands when the
player adds queue support.

Note on the search syntax: bare strings get exact-match. We strip
common scaffolding ("audiobook", "by X") from the query so e.g. the
intent extractor's "Pride and Prejudice audiobook" still hits.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

SEARCH_BASE = "https://librivox.org/api/feed/audiobooks"
LIBRIVOX_PROVIDER = ProviderRef(id="librivox", label="LibriVox")

# Strip noise the user (or our intent extractor) commonly appends so the
# title prefix-match has a chance.
_SUFFIX_NOISE = re.compile(
    r"\s*(audio ?book|on librivox|by .+|in english|read by .+)\s*$",
    re.IGNORECASE,
)


def _clean_query(query: str) -> str:
    cleaned = _SUFFIX_NOISE.sub("", query).strip(" ,.")
    return cleaned or query


def _format_authors(authors_raw: Any) -> str:
    if isinstance(authors_raw, list):
        return ", ".join(
            f"{a.get('first_name', '')} {a.get('last_name', '')}".strip()
            for a in authors_raw if isinstance(a, dict)
        ).strip(", ")
    return str(authors_raw) if authors_raw else ""


def _first_listen_url(book: dict[str, Any]) -> str | None:
    sections = book.get("sections") or []
    for section in sections:
        if isinstance(section, dict):
            url = section.get("listen_url")
            if isinstance(url, str) and url.lower().endswith(".mp3"):
                return url
    return None


def _envelope_from_book(book: dict[str, Any]) -> MediaEnvelope | None:
    url = _first_listen_url(book)
    if not url:
        return None
    book_id = book.get("id") or ""
    title = book.get("title") or "Untitled"
    authors = _format_authors(book.get("authors"))
    # LibriVox covers live on the archive.org mirror; the url_iarchive
    # gives us the identifier we need to build the services/img URL.
    iarchive = book.get("url_iarchive") or ""
    artwork: str | None = None
    if iarchive:
        # e.g. https://www.archive.org/details/pride_and_prejudice_librivox
        slug = iarchive.rstrip("/").rsplit("/", 1)[-1]
        if slug:
            artwork = f"https://archive.org/services/img/{slug}"
    return MediaEnvelope(
        id=f"librivox-{book_id}" if book_id else f"librivox-{title[:40]}",
        kind="audiobook",
        adapter="direct",
        title=title,
        subtitle=authors or "Public domain audiobook",
        artwork=artwork,
        src=url,
        durationSeconds=None,
        isLive=False,
        provider=LIBRIVOX_PROVIDER,
        reason="Public domain · LibriVox",
    )


async def search_librivox(
    query: str,
    *,
    limit: int = 10,
    country: str | None = None,
) -> list[MediaEnvelope]:
    """Search LibriVox by title prefix. Returns up to `limit` audiobooks
    with their first-chapter MP3 as the playable src."""
    _ = country  # LibriVox is globally accessible — no region gating
    cleaned = _clean_query(query)
    # Prefix-match — gives a hit for "Pride and Prejudice audiobook" once
    # _clean_query trims the trailing word.
    params = {
        "title": f"^{cleaned}",
        "format": "json",
        "limit": str(min(limit, 20)),
        "extended": "1",
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(SEARCH_BASE, params=params)
            # LibriVox returns 404 when no matches; treat as empty.
            if resp.status_code == 404:
                return []
            resp.raise_for_status()
            payload = resp.json()
            books: list[dict[str, Any]] = payload.get("books") or []

            envelopes: list[MediaEnvelope] = []
            for book in books[:limit]:
                envelope = _envelope_from_book(book)
                if envelope:
                    envelopes.append(envelope)
            log.info("librivox_search_ok", query=cleaned[:40], count=len(envelopes))
            return envelopes
    except httpx.HTTPError as exc:
        log.error("librivox_search_failed", error=str(exc))
        return []
