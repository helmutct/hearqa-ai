"""DynamoDB cache for YouTube embeddability verdicts.

Why this exists: discovery (``find_all``) can surface a YouTube video that was
later deleted, made private, or had embedding disabled — which then renders a
dead card in a Home rail. The free ``youtube.com/oembed`` endpoint tells us a
video's status WITHOUT spending any Data API quota (different host, no key):
200 = embeddable, 401 = embedding disabled, 404/410 = gone.

Verdicts are stable for a while, so we cache them in the shared single table and
batch-read dozens at once. A miss just means we probe oEmbed once; the next
identical rail is served from cache.

Schema (single-table):
    PK = HOME#YT_OEMBED   SK = <videoId>
        → { verdict, checkedAt, expiresAt, ttlSeconds }

``verdict`` ∈ {"alive", "dead", "non_embeddable"}. We deliberately do NOT cache
"unknown" (a transient probe failure) so it gets re-checked next time. DDB TTL
(``ttlSeconds``) evicts lazily; reads also honour our own ``expiresAt``.
"""

from __future__ import annotations

import time

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_items, put_items

log = get_logger(__name__)

_PK = "HOME#YT_OEMBED"
TTL_SECONDS = 3600  # 1 h — matches the discovery search cache window.

# Definitive verdicts worth persisting. "unknown" is intentionally excluded.
_CACHEABLE = frozenset({"alive", "dead", "non_embeddable"})


async def read_verdicts(video_ids: list[str]) -> dict[str, str]:
    """Batch-read cached verdicts for the given video ids.

    Returns ``{videoId: verdict}`` for ids with a fresh (non-expired) row.
    Never raises — a storage hiccup degrades to "no verdicts cached" (fail-open:
    the caller keeps the items visible)."""
    ids = [v for v in dict.fromkeys(video_ids) if v]
    if not ids:
        return {}
    try:
        rows = await get_items([(_PK, vid) for vid in ids])
    except Exception as exc:  # storage hiccup must not break a rail
        log.warning("oembed_cache_read_failed", error=str(exc))
        return {}
    now = time.time()
    out: dict[str, str] = {}
    for (_, vid), row in rows.items():
        if float(row.get("expiresAt") or 0) < now:
            continue  # logically expired even if DDB hasn't evicted it
        verdict = row.get("verdict")
        if verdict:
            out[vid] = str(verdict)
    return out


async def write_verdicts(verdicts: dict[str, str]) -> None:
    """Persist definitive verdicts (alive/dead/non_embeddable). Non-fatal —
    a write failure just means the next rail re-probes those ids."""
    now = int(time.time())
    items = [
        {
            "PK": _PK,
            "SK": vid,
            "verdict": verdict,
            "checkedAt": now,
            "expiresAt": now + TTL_SECONDS,
            "ttl": now + TTL_SECONDS,  # native DynamoDB TTL attribute
        }
        for vid, verdict in verdicts.items()
        if vid and verdict in _CACHEABLE
    ]
    if not items:
        return
    try:
        await put_items(items)
    except Exception as exc:
        log.warning("oembed_cache_write_failed", error=str(exc))

__all__ = ["TTL_SECONDS", "read_verdicts", "write_verdicts"]
