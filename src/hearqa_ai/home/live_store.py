"""DynamoDB persistence for the curated Live-TV catalog.

Why this exists: resolving each curated channel's current live videoId costs
YouTube Data API quota (~100 units/channel). The previous in-process cache died
on every Lambda cold start, so a cold start re-resolved the whole catalog —
which is how testing alone exhausted the 10k/day pool and emptied the rails.

Persisting the resolved catalog in DynamoDB (single-table, shares the HearQA
table) makes the cost a **fixed, bounded, app-level** thing: the catalog is
resolved at most once per TTL and survives cold starts. A conditional-write
**refresh lock** guarantees only one container resolves at a time, even under
concurrency. Serving is a single cheap DDB read — zero YouTube quota.

Schema (single-table):
    PK = HOME#LIVE    SK = CATALOG   → { itemsJson, resolvedAt }
    PK = HOME#LIVE    SK = LOCK      → { lockUntil }

The catalog is stored as a JSON STRING (``itemsJson``) rather than a native DDB
map list, so we sidestep the float→Decimal trap entirely (MediaEnvelope carries
``durationSeconds: float | None``) and round-trip is exact.
"""

from __future__ import annotations

import json
import time

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item, update_item

log = get_logger(__name__)

_PK = "HOME#LIVE"
_SK_CATALOG = "CATALOG"
_SK_LOCK = "LOCK"


async def read_catalog() -> tuple[list[dict], float]:
    """Return (items, resolvedAt-epoch). Empty + 0.0 when nothing is stored.

    Items are returned as plain dicts (MediaEnvelope JSON) — callers serialise
    straight back to the client, so no re-validation is needed on the hot path.
    Never raises: a storage hiccup degrades to "no cached catalog" (the caller
    will resolve fresh)."""
    try:
        row = await get_item(_PK, _SK_CATALOG)
    except Exception as exc:  # storage hiccup must not break the rail
        log.warning("live_catalog_read_failed", error=str(exc))
        return [], 0.0
    if not row:
        return [], 0.0
    try:
        items = json.loads(row.get("itemsJson") or "[]")
        return (items if isinstance(items, list) else []), float(row.get("resolvedAt") or 0)
    except (ValueError, TypeError):
        return [], 0.0


async def write_catalog(items: list[dict]) -> None:
    """Persist the freshly-resolved catalog (single writer — the refresh path
    under the lock). Stored as a JSON string to avoid the DDB float→Decimal
    trap."""
    try:
        await put_item(
            _PK,
            _SK_CATALOG,
            {
                "itemsJson": json.dumps(items, ensure_ascii=False),
                "resolvedAt": int(time.time()),
                "count": len(items),
            },
        )
    except Exception as exc:  # non-fatal — we just keep serving the old catalog
        log.warning("live_catalog_write_failed", error=str(exc))


async def try_acquire_refresh_lock(lock_seconds: int = 120) -> bool:
    """Best-effort distributed lock so only ONE container resolves the catalog
    at a time. Conditional update succeeds only when no lock is held or the
    previous lock has expired. Returns True iff this caller won the lock."""
    now = int(time.time())
    try:
        res = await update_item(
            _PK,
            _SK_LOCK,
            update_expression="SET lockUntil = :until",
            expression_attribute_values={":until": now + lock_seconds, ":now": now},
            condition_expression="attribute_not_exists(lockUntil) OR lockUntil < :now",
        )
        return res is not None  # None ⇒ condition failed ⇒ someone else holds it
    except Exception as exc:  # if the lock store errors, don't stampede — back off
        log.warning("live_catalog_lock_failed", error=str(exc))
        return False
