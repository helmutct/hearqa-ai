"""Curated legal Live-TV catalog — official 24/7 YouTube live channels.

The reliable, free, LEGAL answer to "good live TV": official broadcaster live
streams on YouTube. Public M3U channel lists are the wrong tool for a polished
product — a large share of their channels are dead, geo-blocked, or CORS-broken
(http), so the experience feels flaky. An official channel's YouTube live, by
contrast, ALWAYS plays in-browser (https + CORS + DVR handled by the IFrame),
is licensed, and looks modern. Brazil-first, then a proven world set + variety.

Each channel's live videoId rotates, so it's resolved via
``youtube.resolve_channel_live`` (a Data-API call) — but that resolution is
**persisted in DynamoDB** (``live_store``) with a long TTL and a refresh lock,
not held in-process. Serving a rail is therefore a cheap DDB read that costs
zero YouTube quota, and a Lambda cold start can't re-spend the pool. Any handle
that doesn't resolve or isn't currently live is simply skipped, so the rail is
always populated with whatever is actually airing.

Maintenance: handles occasionally rebrand — quarterly review. Quota: each
channel costs ~100 units per refresh; the whole catalog shares ONE persisted
resolution (the /news + /live rails both read it) and refreshes at most once per
TTL, so we stay well inside 10k/day.
"""

from __future__ import annotations

import asyncio
import time

from hearqa_ai.home.live_store import read_catalog, try_acquire_refresh_lock, write_catalog
from hearqa_ai.home.providers.youtube import resolve_channel_live
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# (category, @handle, region, label). Categories: br | news | music.
# QUOTA NOTE: resolving each channel's live videoId costs ~100 YouTube Data API
# units (the only reliable method — the quota-free @handle/live page + the
# embed/live_stream?channel= trick are both dead/consent-walled as of 2026-06).
# So this list is kept LEAN and the resolution is PERSISTED in DynamoDB
# (`live_store`) with a long TTL + a refresh lock: the catalog is resolved at
# most once per TTL and SURVIVES cold starts, so serving is a cheap DDB read
# (zero YouTube quota) and a cold start can never re-spend the pool. ~11
# channels × 100 = 1100 units per refresh, a few refreshes/day — well inside the
# 10k/day cap, leaving headroom for CazéTV.
_CHANNELS: tuple[dict[str, str], ...] = (
    # Brazil — official broadcaster 24/7 news lives (licensed, Portuguese).
    {"cat": "br", "handle": "JovemPanNews", "region": "BR", "label": "Jovem Pan News"},
    {"cat": "br", "handle": "CNNbrasil", "region": "BR", "label": "CNN Brasil"},
    {"cat": "br", "handle": "BandJornalismo", "region": "BR", "label": "BandNews"},
    {"cat": "br", "handle": "RECORDNEWS", "region": "BR", "label": "Record News"},
    # World news — proven 24/7 lives (these already drove the News rail).
    {"cat": "news", "handle": "SkyNews", "region": "GB", "label": "Sky News"},
    {"cat": "news", "handle": "aljazeeraenglish", "region": "US", "label": "Al Jazeera English"},
    {"cat": "news", "handle": "FRANCE24English", "region": "FR", "label": "FRANCE 24"},
    {"cat": "news", "handle": "DWNews", "region": "DE", "label": "DW News"},
    {"cat": "news", "handle": "ABCNews", "region": "US", "label": "ABC News"},
    {"cat": "news", "handle": "LiveNOWFOX", "region": "US", "label": "LiveNOW from FOX"},
    # Music — always-on.
    {"cat": "music", "handle": "LofiGirl", "region": "US", "label": "Lofi Girl"},
)

TTL_SECONDS = 14400  # 4 h — a 24/7 stream's live id is stable for hours.

_NEWS_LABELS = frozenset(c["label"] for c in _CHANNELS if c["cat"] == "news")


async def _resolve_fresh() -> list[dict]:
    """Resolve every channel's current live broadcast via the YouTube Data API
    (the quota-spending path) and return them as MediaEnvelope JSON dicts.
    Only ever called under the refresh lock."""
    resolved = await asyncio.gather(
        *(
            resolve_channel_live(c["handle"], region=c["region"], label=c["label"], kind="live_tv")
            for c in _CHANNELS
        ),
        return_exceptions=True,
    )
    items = [r.model_dump() for r in resolved if isinstance(r, MediaEnvelope)]
    log.info("live_catalog_resolved", count=len(items), of=len(_CHANNELS))
    return items


async def resolve_live_catalog(limit: int = 30) -> list[dict]:
    """Curated live broadcasts, served from the DDB store (stale-while-
    revalidate). A cheap DDB read on the hot path — zero YouTube quota. When the
    stored catalog is missing or older than TTL, ONE container (whoever wins the
    refresh lock) re-resolves + persists; everyone else serves the last-good set.

    Returns MediaEnvelope JSON dicts (the endpoints' response_model coerces them
    back to MediaEnvelope)."""
    items, resolved_at = await read_catalog()
    needs_refresh = (not items) or (time.time() - resolved_at >= TTL_SECONDS)
    if needs_refresh and await try_acquire_refresh_lock():
        fresh = await _resolve_fresh()
        if fresh:  # keep the last-good set if a refresh comes back empty (quota blip)
            await write_catalog(fresh)
            items = fresh
    return items[:limit]


async def resolve_news_subset(limit: int = 8) -> list[dict]:
    """The news-category slice of the catalog (drives the News rail) — shares
    the one persisted resolution so we never double-spend quota."""
    catalog = await resolve_live_catalog()
    news = [
        e for e in catalog
        if (e.get("subtitle") or "") in _NEWS_LABELS
        or (e.get("provider") or {}).get("label") in _NEWS_LABELS
    ]
    return (news or catalog)[:limit]
