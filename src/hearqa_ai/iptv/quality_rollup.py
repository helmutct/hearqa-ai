"""Cached platform-admin source / quality / reseller inventory.

Aggregates data we ALREADY store — per-source health snapshots (`IPTV#SRC#…/META`),
user→source links, and the provider host (reseller key) — into one operator view:
every unique source with its quality + user count, grouped by reseller. No AI, no
probing. The whole aggregate is computed on a TTL and CACHED in a single row, so the
admin page is one cheap read, never a live table scan per view.
"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

from hearqa_ai.iptv.cache import scan_all_source_links, scan_all_source_metas
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_items, put_items

log = get_logger(__name__)

_PK = "IPTV#ADMIN"
_SK = "QUALITY_ROLLUP"
TTL_SECONDS = 6 * 3600  # serve the cached rollup for 6h before recomputing


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


async def _build() -> dict[str, Any]:
    metas = await scan_all_source_metas()
    links = await scan_all_source_links()

    # Users per source: link rows are PK=IPTV#USER#{uid}, SK=SRC#{source_id}.
    users_by_src: dict[str, int] = {}
    for link in links:
        sk = str(link.get("SK") or "")
        if sk.startswith("SRC#"):
            sid = sk[4:]
            users_by_src[sid] = users_by_src.get(sid, 0) + 1

    sources: list[dict[str, Any]] = []
    resellers: dict[str, dict[str, Any]] = {}
    for m in metas:
        pk = str(m.get("PK") or "")
        sid = pk.split("IPTV#SRC#", 1)[-1] if "IPTV#SRC#" in pk else ""
        if not sid:
            continue
        health = m.get("health") if isinstance(m.get("health"), dict) else {}
        quality = health.get("quality") if isinstance(health.get("quality"), dict) else {}
        host = (str(m.get("providerHost") or "").strip() or "unknown")
        users = users_by_src.get(sid, 0)
        score = _int(health.get("score"))
        epg = m.get("epgMatchRate")
        row = {
            "sourceId": sid,
            "kind": str(m.get("kind") or ""),
            "providerHost": host,
            "channels": _int(m.get("channelCount")) or 0,
            "epgPct": (round(float(epg) * 100) if epg is not None else None),
            "access": (str(m.get("access")) if m.get("access") else None),
            "score": score,
            "reliabilityPct": _int(quality.get("reliabilityPct")),
            "users": users,
            "subStatus": (str(m.get("subStatus")) if m.get("subStatus") else None),
            "lastRefreshAt": _int(m.get("lastRefreshAt")),
        }
        sources.append(row)
        r = resellers.setdefault(host, {"host": host, "sources": 0, "users": 0, "scoreSum": 0, "scoreN": 0})
        r["sources"] += 1
        r["users"] += users
        if score is not None:
            r["scoreSum"] += score
            r["scoreN"] += 1

    reseller_list = [
        {
            "host": r["host"], "sources": r["sources"], "users": r["users"],
            "avgScore": (round(r["scoreSum"] / r["scoreN"]) if r["scoreN"] else None),
        }
        for r in resellers.values()
    ]
    reseller_list.sort(key=lambda x: (x["users"], x["sources"]), reverse=True)
    sources.sort(key=lambda x: (x["users"], x["score"] or 0), reverse=True)
    return {
        "generatedAt": int(time.time()),
        "totals": {
            "sources": len(sources),
            "users": sum(users_by_src.values()),
            "resellers": len(reseller_list),
        },
        "sources": sources,
        "resellers": reseller_list,
    }


async def get_rollup(refresh: bool = False) -> dict[str, Any]:
    """The cached inventory. Serves the stored snapshot for TTL_SECONDS, then
    recomputes once and re-caches. ``refresh=True`` forces a recompute."""
    if not refresh:
        try:
            rows = await get_items([(_PK, _SK)])
            row = rows.get((_PK, _SK))
            if row and int(row.get("generatedAt") or 0) > int(time.time()) - TTL_SECONDS:
                data = row.get("data")
                if isinstance(data, dict):
                    return _jsonable(data)
        except Exception as exc:
            log.warning("iptv_quality_rollup_cache_read_failed", error=str(exc))
    data = await _build()
    try:
        await put_items([{
            "PK": _PK, "SK": _SK,
            "generatedAt": data["generatedAt"],
            "data": data,
            # Keep the cached row a while past its serve-TTL so a missed recompute
            # still has SOMETHING to read; DDB TTL evicts the truly old.
            "ttl": data["generatedAt"] + TTL_SECONDS * 8,  # native DynamoDB TTL attribute
        }])
    except Exception as exc:
        log.warning("iptv_quality_rollup_cache_write_failed", error=str(exc))
    return data
