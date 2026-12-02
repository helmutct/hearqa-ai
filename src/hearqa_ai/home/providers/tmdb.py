"""TMDB provider — universal "where can I watch <title>?".

The completeness win for Home discovery: most movies/shows aren't freely
playable in-app (they're on Netflix/Disney+/etc.), so rather than a dead end
("couldn't find it"), Adi tells the user WHERE the title legally streams,
rents, or is free-with-ads in their region, with official out-links.

Why TMDB scales where YouTube doesn't (see the scalability law): TMDB's free
Developer tier has **no daily quota** — just a ~50 req/s rate limit — and we
cache every lookup in DynamoDB. One app-level key serves the whole user base;
this is metadata, like a database, not a per-user resource. Watch-provider data
is powered by JustWatch; TMDB's terms require attributing both (carried on the
result as ``attribution`` + the JustWatch ``deepLink``).

Auth: TMDB API v4 Read Access Token as ``Authorization: Bearer <token>``
(``TMDB_READ_ACCESS_TOKEN`` env). Empty token ⇒ provider self-disables (returns
[]), so the where-to-watch path degrades to the honest "no source" fallback.

Flow: ``/search/multi`` (pick the best movie/TV match) → ``/{type}/{id}/watch/
providers`` (region-scoped) → ``WhereToWatchResult``.
"""

from __future__ import annotations

import hashlib
import json
import os
import time

import httpx

from hearqa_ai.home.schemas import WatchProvider, WhereToWatchResult
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

API_BASE = "https://api.themoviedb.org/3"
IMG_BASE = "https://image.tmdb.org/t/p"
TMDB_TITLE_URL = "https://www.themoviedb.org"

# DDB cache (PK=HOME#W2W). TMDB has no daily cap, but caching keeps repeat
# lookups instant + free and shields us from the rate limit under load.
_CACHE_PK = "HOME#W2W"
CACHE_TTL_SECONDS = 86400  # 24 h — watch availability changes slowly.

# Region-availability buckets TMDB returns, mapped to our WatchProvider.type.
# Order = display priority (free/stream first, buy last).
_BUCKETS: tuple[tuple[str, str], ...] = (
    ("flatrate", "stream"),
    ("free", "free"),
    ("ads", "ads"),
    ("rent", "rent"),
    ("buy", "buy"),
)


def _token() -> str | None:
    """Read per-call so a terraform-applied token propagates without a reboot."""
    return os.environ.get("TMDB_READ_ACCESS_TOKEN", "").strip() or None


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "accept": "application/json"}


def _img(path: str | None, size: str) -> str | None:
    return f"{IMG_BASE}/{size}{path}" if path else None


def _cache_key(query: str, region: str) -> str:
    norm = " ".join(query.lower().split())
    return hashlib.sha256(f"{norm}|{region.lower()}".encode()).hexdigest()


async def _read_cache(query: str, region: str) -> list[WhereToWatchResult] | None:
    try:
        row = await get_item(_CACHE_PK, _cache_key(query, region))
    except Exception as exc:  # storage hiccup → cache miss, do the live lookup
        log.warning("tmdb_cache_read_failed", error=str(exc))
        return None
    if not row or float(row.get("expiresAt") or 0) < time.time():
        return None
    try:
        payload = json.loads(row.get("resultJson") or "[]")
        return [WhereToWatchResult.model_validate(r) for r in payload]
    except (ValueError, TypeError):
        return None


async def _write_cache(query: str, region: str, results: list[WhereToWatchResult]) -> None:
    if not results:
        return  # don't pin an empty answer
    now = int(time.time())
    try:
        await put_item(
            _CACHE_PK,
            _cache_key(query, region),
            {
                "resultJson": json.dumps([r.model_dump() for r in results], ensure_ascii=False),
                "expiresAt": now + CACHE_TTL_SECONDS,
                # `ttl` is the ONLY attribute DynamoDB evicts on — see
                # `shared/dynamodb.TTL_ATTRIBUTE`.
                "ttl": now + CACHE_TTL_SECONDS,
                "query": query[:120],
                "region": region,
            },
        )
    except Exception as exc:  # non-fatal — next identical query just re-fetches
        log.warning("tmdb_cache_write_failed", error=str(exc))


def _pick_titles(search_results: list[dict], limit: int) -> list[dict]:
    """Best movie/TV matches from /search/multi, most popular first.
    Drops people and anything without an id."""
    titles = [
        r for r in search_results
        if r.get("media_type") in ("movie", "tv") and r.get("id")
    ]
    titles.sort(key=lambda r: float(r.get("popularity") or 0), reverse=True)
    return titles[:limit]


def _providers_for_region(provider_block: dict, region: str) -> tuple[list[WatchProvider], str | None]:
    """Flatten TMDB's region watch-provider block into our model + the link."""
    region_data = (provider_block.get("results") or {}).get(region.upper()) or {}
    deep_link = region_data.get("link")
    out: list[WatchProvider] = []
    seen: set[str] = set()
    for bucket, kind in _BUCKETS:
        for p in region_data.get(bucket) or []:
            name = p.get("provider_name")
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(WatchProvider(name=name, logo=_img(p.get("logo_path"), "original"), type=kind))  # type: ignore[arg-type]
    return out, deep_link


async def where_to_watch(
    query: str,
    *,
    region: str = "BR",
    limit: int = 1,
) -> list[WhereToWatchResult]:
    """Resolve "where can I watch <query>" to region-scoped provider options.

    Returns up to ``limit`` matched titles (default 1 — the best match), each
    with its streaming/rent/buy providers in ``region``. Returns [] when the
    token is unset, nothing matches, or on any API error (caller degrades to the
    honest fallback). Cached in DynamoDB for 24 h."""
    query = (query or "").strip()
    if not query:
        return []
    region = (region or "BR").strip() or "BR"

    cached = await _read_cache(query, region)
    if cached is not None:
        log.info("tmdb_w2w_cache_hit", query=query[:40], region=region)
        return cached[:limit]

    token = _token()
    if not token:
        log.warning("tmdb_skip_no_token")
        return []

    try:
        async with httpx.AsyncClient(timeout=8.0, headers=_headers(token)) as client:
            search = await client.get(
                f"{API_BASE}/search/multi",
                params={"query": query, "include_adult": "false", "language": "en-US"},
            )
            search.raise_for_status()
            titles = _pick_titles(search.json().get("results", []), limit)
            if not titles:
                return []

            results: list[WhereToWatchResult] = []
            for t in titles:
                media_type = t["media_type"]
                tid = t["id"]
                wp = await client.get(f"{API_BASE}/{media_type}/{tid}/watch/providers")
                wp.raise_for_status()
                providers, deep_link = _providers_for_region(wp.json(), region)
                title = t.get("title") or t.get("name") or "Untitled"
                date = t.get("release_date") or t.get("first_air_date") or ""
                results.append(
                    WhereToWatchResult(
                        title=title,
                        year=(date[:4] or None),
                        mediaType=media_type,  # type: ignore[arg-type]
                        poster=_img(t.get("poster_path"), "w500"),
                        overview=t.get("overview") or None,
                        region=region.upper(),
                        providers=providers,
                        deepLink=deep_link,
                        tmdbUrl=f"{TMDB_TITLE_URL}/{media_type}/{tid}",
                    )
                )
    except httpx.HTTPError as exc:
        log.warning("tmdb_w2w_failed", error=str(exc), query=query[:40])
        return []

    await _write_cache(query, region, results)
    log.info("tmdb_w2w_ok", query=query[:40], region=region, count=len(results))
    return results[:limit]


__all__ = ["where_to_watch"]
