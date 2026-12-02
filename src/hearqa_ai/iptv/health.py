"""Channel liveness probes — so the live-TV grid can hide dead free-IPTV
origins instead of surfacing channels that are guaranteed to fail on click.

Free public-IPTV streams (especially bare-IP http origins) go offline
constantly. Once the stream proxy hands every http channel a playable https
``proxied_url``, the grid would otherwise present those dead channels as fully
playable. A cheap server-side liveness probe lets the frontend demote/hide the
ones that are actually down.

Design:
  - **Server-side fetch** — the Lambda can hit http origins directly (no
    browser mixed-content rule), so we probe the RAW channel URL.
  - **Bounded** — capped per request + concurrency-limited so a grid load
    can't fan out into hundreds of upstream connections.
  - **Cached** — module-level TTL cache (warm containers reuse it) so repeat
    grid loads are instant and we don't re-probe the same origins every visit.
  - **Conservative verdicts** — a clear dead signal (4xx/5xx in the dead set,
    or a connection refusal) → ``dead``; a timeout or odd response → ``unknown``
    and kept (fail-open, matching the tune.py ranker), because some live
    servers reject probes yet stream fine in a real player.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from hearqa_ai.iptv.health_store import read_verdicts, write_verdicts
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_PROBE_TIMEOUT_SECONDS = 3.0
_UA = "Mozilla/5.0 (compatible; HearQA/1.0)"
# Codes that mean the channel is DEFINITIVELY gone. Other 4xx/5xx (e.g. 405 on
# the probe verb, 429) are treated as "unknown" and kept fail-open.
_DEAD_STATUS = frozenset({401, 402, 403, 404, 410, 451, 500, 502, 503, 504})
# High concurrency keeps the whole batch fast: a full starter-pack http set
# (~60 channels) finishes in ~3 waves × 3s ≈ 9s worst case rather than minutes,
# so the single grid request never times out. Most origins answer in <1s; only
# dead/hanging ones consume the timeout.
_MAX_CONCURRENCY = 24
_MAX_URLS_PER_CALL = 80  # hard cost bound; extra URLs return "unknown"
_CACHE_TTL_SECONDS = 600.0  # 10 min — origins flap, but not second-to-second

# url -> (status, expires_at_epoch)
_cache: dict[str, tuple[str, float]] = {}


async def _probe_one(client: httpx.AsyncClient, url: str) -> str:
    """Return "alive" | "dead" | "unknown" for a single channel URL.

    Tiny ranged GET (not HEAD — many stream origins 405 HEAD); we only read
    the status. A connection refusal is a strong dead signal; a timeout is
    kept as "unknown" (slow ≠ dead).

    Redirects are NOT followed: a 3xx means the origin responded (alive
    enough), and following them lets a redirect chain reset the per-hop
    timeout and hang for ~30s — which would blow the whole request past the
    gateway's response limit. A hard ``asyncio.wait_for`` is the final guard
    against any origin that trickles bytes to evade httpx's own timeout."""
    try:
        resp = await asyncio.wait_for(
            client.get(url, headers={"Range": "bytes=0-1", "User-Agent": _UA}),
            timeout=_PROBE_TIMEOUT_SECONDS + 1.0,
        )
    except httpx.ConnectError:
        return "dead"  # refused / DNS failure → origin is gone
    except Exception:
        return "unknown"
    if resp.status_code < 400:  # includes 3xx (origin responded)
        return "alive"
    if resp.status_code in _DEAD_STATUS:
        return "dead"
    return "unknown"


async def probe_channel_urls(urls: list[str]) -> dict[str, str]:
    """Probe a batch of channel URLs, honoring a two-tier cache + bound.

    Tiers: (1) module-level L1 (warm-container reuse, caches every verdict incl.
    "unknown" to avoid hammering slow origins within the TTL); (2) DynamoDB
    (``health_store``, definitive verdicts only, survives cold starts + shared
    across containers). Only DDB-and-L1 misses are actually probed (bounded).

    Returns a ``{url: "alive"|"dead"|"unknown"}`` map covering every input URL
    (URLs beyond the per-call cap, or empty ones, come back "unknown")."""
    now = time.time()
    results: dict[str, str] = {}
    l1_misses: list[str] = []
    for raw in urls:
        u = (raw or "").strip()
        if not u:
            continue
        cached = _cache.get(u)
        if cached and cached[1] > now:
            results[u] = cached[0]
        elif u not in l1_misses:
            l1_misses.append(u)

    # Tier 2: DynamoDB verdict cache for L1 misses (definitive verdicts).
    to_probe: list[str] = []
    if l1_misses:
        ddb_verdicts = await read_verdicts(l1_misses)
        for u in l1_misses:
            verdict = ddb_verdicts.get(u)
            if verdict:
                results[u] = verdict
                _cache[u] = (verdict, now + _CACHE_TTL_SECONDS)
            elif len(to_probe) < _MAX_URLS_PER_CALL:
                to_probe.append(u)
            else:
                results.setdefault(u, "unknown")

    if not to_probe:
        return results

    sem = asyncio.Semaphore(_MAX_CONCURRENCY)
    fresh: dict[str, str] = {}
    async with httpx.AsyncClient(
        follow_redirects=False, timeout=_PROBE_TIMEOUT_SECONDS
    ) as client:

        async def _run(u: str) -> None:
            async with sem:
                status = await _probe_one(client, u)
            results[u] = status
            fresh[u] = status
            _cache[u] = (status, time.time() + _CACHE_TTL_SECONDS)

        await asyncio.gather(*(_run(u) for u in to_probe))

    # Persist definitive verdicts so cold starts + other containers reuse them.
    await write_verdicts(fresh)

    log.info(
        "iptv_channel_health_probed",
        probed=len(to_probe),
        dead=sum(1 for v in results.values() if v == "dead"),
    )
    return results


__all__ = ["probe_channel_urls"]
