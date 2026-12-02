"""Two-layer TTL cache for anonymous chat answers (in-process L1 + DDB L2).

Anon answers are NOT personalized — there is no per-user memory or project
context — so the (fixed anon system prompt + conversation history) fully
determines the response. Caching repeated identical anon conversations lets us
skip the LLM call entirely: a real cost win on the common questions.

Scope is deliberately narrow + safe:
  - **Anon only.** No user identity is involved, so there is zero cross-user
    leakage risk (the cache key is the conversation, not a user).
  - Short TTL (30 min). Staleness is bounded.
  - L1 bounded size (LRU eviction) so a busy instance can't grow unbounded.

The miss that actually costs money is a *warm* identical question landing on a
DIFFERENT Lambda container (the in-process L1 is per-container, lost on cold
start). The DynamoDB L2 — keyed by the same conversation hash, $0-idle
on-demand — shares hits across containers so the LLM call is spent once, not
once per container. L2 is best-effort: any DDB hiccup degrades to "L1 only",
never breaks anon chat.
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

_MAX_ENTRIES = 512
_TTL_SECONDS = 1800  # 30 minutes

# Shared L2 partition. SK is the conversation hash (same as the L1 dict key).
# Rows carry the `ttl` attribute (epoch seconds) that the HearQA table's
# DynamoDB TTL is configured to evict on — NOT the cosmetic `ttlSeconds`
# every other cache writes (which DDB never reads). `expiresAt` drives the
# app-level freshness check since DDB TTL eviction is lazy (up to ~48h).
_L2_PK = "ANON#ANSWER"

# key -> (stored_at_epoch, answer)
_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()


def _key(history: list[dict]) -> str:
    h = hashlib.sha256()
    for turn in history:
        role = str(turn.get("role", ""))
        content = str(turn.get("content", ""))
        h.update((role + "\x1f" + content + "\x1e").encode("utf-8"))
    return h.hexdigest()


def get(history: list[dict]) -> str | None:
    """Return a fresh cached answer for this exact conversation, or None."""
    k = _key(history)
    item = _cache.get(k)
    if item is None:
        return None
    stored_at, answer = item
    if time.time() - stored_at > _TTL_SECONDS:
        _cache.pop(k, None)
        return None
    _cache.move_to_end(k)  # mark as recently used
    return answer


def put(history: list[dict], answer: str) -> None:
    """Cache a freshly-generated answer for this conversation. No-op on empty."""
    if not answer:
        return
    k = _key(history)
    _cache[k] = (time.time(), answer)
    _cache.move_to_end(k)
    while len(_cache) > _MAX_ENTRIES:
        _cache.popitem(last=False)  # evict least-recently-used


async def get_cached(history: list[dict]) -> str | None:
    """L1 then L2. A DDB hit warms L1 so subsequent same-container hits are
    free. Best-effort on L2 — any error → treat as a miss."""
    hit = get(history)
    if hit is not None:
        return hit
    k = _key(history)
    try:
        row = await get_item(_L2_PK, k)
    except Exception:
        log.warning("anon_cache_l2_get_failed", exc_info=True)
        return None
    if not row:
        return None
    try:
        if float(row.get("expiresAt") or 0) <= time.time():
            return None
        answer = str(row.get("answer") or "")
    except (TypeError, ValueError):
        return None
    if not answer:
        return None
    # Warm L1 for this container.
    _cache[k] = (time.time(), answer)
    _cache.move_to_end(k)
    while len(_cache) > _MAX_ENTRIES:
        _cache.popitem(last=False)
    return answer


async def put_cached(history: list[dict], answer: str) -> None:
    """Write-through to L1 + L2. No-op on empty. Best-effort on L2."""
    if not answer:
        return
    put(history, answer)
    expires = int(time.time()) + _TTL_SECONDS
    try:
        await put_item(
            _L2_PK,
            _key(history),
            {
                "answer": answer,
                "expiresAt": expires,
                "ttl": expires,  # the attribute DDB TTL actually evicts on
            },
        )
    except Exception:
        log.warning("anon_cache_l2_put_failed", exc_info=True)


def stats() -> dict[str, int]:
    """For observability — current L1 cache occupancy."""
    return {"entries": len(_cache), "max": _MAX_ENTRIES}


__all__ = ["get", "get_cached", "put", "put_cached", "stats"]
