"""DynamoDB persistence for IPTV channel-liveness verdicts.

Why this exists: ``health.py`` probes free-IPTV origins so the grid can hide dead
channels, but its cache was module-level — it died on every Lambda cold start
(re-probing the whole pack again) and wasn't shared across containers. Channel
health is NOT user-specific (a dead origin is dead for everyone), so persisting
verdicts in the shared single table makes the probe cost amortized + global: the
grid is instant on repeat loads and one container's probe benefits all.

Schema (single-table):
    PK = IPTV#HEALTH   SK = <sha256(channelUrl)>
        → { status, url, checkedAt, expiresAt, ttlSeconds }

Only DEFINITIVE verdicts ("alive"/"dead") are persisted; "unknown" (a slow/odd
origin we keep fail-open) is left to the warm-container L1 cache so it gets
re-checked. DDB TTL evicts lazily; reads also honour our own ``expiresAt``.
"""

from __future__ import annotations

import hashlib
import time

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_items, put_items

log = get_logger(__name__)

_PK = "IPTV#HEALTH"
TTL_SECONDS = 600  # 10 min — origins flap, but not second-to-second.
_CACHEABLE = frozenset({"alive", "dead"})


def _sk(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


async def read_verdicts(urls: list[str]) -> dict[str, str]:
    """Batch-read cached verdicts. Returns ``{url: status}`` for fresh rows.
    Never raises — degrades to "nothing cached" (caller probes)."""
    clean = [u for u in dict.fromkeys(urls) if u]
    if not clean:
        return {}
    by_sk = {_sk(u): u for u in clean}
    try:
        rows = await get_items([(_PK, sk) for sk in by_sk])
    except Exception as exc:  # storage hiccup must not break the grid
        log.warning("iptv_health_cache_read_failed", error=str(exc))
        return {}
    now = time.time()
    out: dict[str, str] = {}
    for (_, sk), row in rows.items():
        if float(row.get("expiresAt") or 0) < now:
            continue
        url = by_sk.get(sk)
        status = row.get("status")
        if url and status:
            out[url] = str(status)
    return out


async def write_verdicts(verdicts: dict[str, str]) -> None:
    """Persist definitive (alive/dead) verdicts. Non-fatal."""
    now = int(time.time())
    items = [
        {
            "PK": _PK,
            "SK": _sk(url),
            "status": status,
            "url": url[:512],
            "checkedAt": now,
            "expiresAt": now + TTL_SECONDS,
            "ttl": now + TTL_SECONDS,  # native DynamoDB TTL attribute
        }
        for url, status in verdicts.items()
        if url and status in _CACHEABLE
    ]
    if not items:
        return
    try:
        await put_items(items)
    except Exception as exc:
        log.warning("iptv_health_cache_write_failed", error=str(exc))
