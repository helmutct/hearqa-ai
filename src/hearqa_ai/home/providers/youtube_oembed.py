"""YouTube embeddability filter — drop dead/private/non-embeddable videos
before they reach a Home rail, so users never see a card that fails on click.

Uses ``youtube.com/oembed`` (FREE — no Data API quota, no key):
  - 200            → embeddable (alive)
  - 401            → embedding disabled by the owner (can't play in our iframe)
  - 404 / 410 / 400 → deleted / private / invalid (gone)

Verdicts are cached in DynamoDB (``oembed_store``). Only the cache READ is on the
hot path; uncached ids are probed with a hard global time budget so a rail is
never blocked more than ~a few hundred ms, and anything unresolved in time is
kept (fail-open — the player still degrades gracefully on the rare miss).
"""

from __future__ import annotations

import asyncio

import httpx

from hearqa_ai.home.oembed_store import read_verdicts, write_verdicts
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_DROP = frozenset({"dead", "non_embeddable"})
_PROBE_TIMEOUT_SECONDS = 3.0
_GLOBAL_BUDGET_SECONDS = 2.5  # hard cap on added latency for uncached ids
_MAX_CONCURRENCY = 16
_MAX_PROBES_PER_CALL = 30  # cost bound; extra uncached ids are kept (unknown)
_UA = "Mozilla/5.0 (compatible; HearQA/1.0)"
_DEAD_STATUS = frozenset({400, 404, 410})


async def _probe_one(client: httpx.AsyncClient, video_id: str) -> str:
    """Return "alive" | "dead" | "non_embeddable" | "unknown" for one id."""
    url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
    try:
        resp = await client.get(url, headers={"User-Agent": _UA})
    except Exception:
        return "unknown"
    if resp.status_code == 200:
        return "alive"
    if resp.status_code == 401:
        return "non_embeddable"
    if resp.status_code in _DEAD_STATUS:
        return "dead"
    return "unknown"


async def _probe_batch(video_ids: list[str]) -> dict[str, str]:
    """Probe uncached ids with bounded concurrency under a hard global budget.
    Returns verdicts for whatever resolved in time (others simply absent)."""
    sem = asyncio.Semaphore(_MAX_CONCURRENCY)
    out: dict[str, str] = {}

    async with httpx.AsyncClient(follow_redirects=True, timeout=_PROBE_TIMEOUT_SECONDS) as client:
        async def _run(vid: str) -> None:
            async with sem:
                out[vid] = await _probe_one(client, vid)

        try:
            await asyncio.wait_for(
                asyncio.gather(*(_run(v) for v in video_ids)),
                timeout=_GLOBAL_BUDGET_SECONDS,
            )
        except TimeoutError:
            pass  # keep whatever resolved; unresolved ids stay "unknown" → kept
    return out


async def filter_embeddable(envelopes: list[MediaEnvelope]) -> list[MediaEnvelope]:
    """Return ``envelopes`` with dead / non-embeddable YouTube items removed.

    Non-YouTube envelopes pass through untouched. Fail-open everywhere: any
    error or timeout keeps items visible (the player handles the rare dead one).
    """
    yt_ids = [e.src for e in envelopes if e.adapter == "youtube" and e.src]
    if not yt_ids:
        return envelopes

    verdicts = await read_verdicts(yt_ids)
    uncached = [v for v in dict.fromkeys(yt_ids) if v not in verdicts]
    if uncached:
        fresh = await _probe_batch(uncached[:_MAX_PROBES_PER_CALL])
        if fresh:
            verdicts.update(fresh)
            await write_verdicts(fresh)

    kept = [e for e in envelopes if not (e.adapter == "youtube" and verdicts.get(e.src) in _DROP)]
    dropped = len(envelopes) - len(kept)
    if dropped:
        log.info("oembed_filtered", total=len(envelopes), dropped=dropped)
    return kept


__all__ = ["filter_embeddable"]
