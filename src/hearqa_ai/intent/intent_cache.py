"""Global cache for the LLM "play X" extraction — keyed by FOLDED utterance so
accent/case/punctuation variants collapse to one row, shared across ALL users
(the parse is language-of-request, not per-user). Same pattern as the genre
cache this codebase already had: point-read before the LLM, write after,
best-effort. A given
phrasing costs one Nova-Micro call ever; every repeat is a $0 DDB hit."""

from __future__ import annotations

import hashlib
import json
import time

from hearqa_ai.shared.texto import fold_text
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

INTENT_CACHE_VERSION = 1          # bump to re-extract every utterance (prompt change)
_PK = "INTENT#PLAY"
_TTL_SECONDS = 90 * 86400


def _key(utterance: str) -> str:
    norm = " ".join((utterance or "").lower().strip().rstrip(".!?,").split())
    return f"{INTENT_CACHE_VERSION}#{hashlib.sha1(fold_text(norm).encode('utf-8')).hexdigest()[:16]}"


async def get_cached_play(utterance: str) -> dict | None:
    try:
        row = await get_item(_PK, _key(utterance))
    except Exception:
        return None
    if row and row.get("data"):
        try:
            return json.loads(str(row["data"]))
        except (ValueError, TypeError):
            return None
    return None


async def put_cached_play(utterance: str, data: dict) -> None:
    try:
        await put_item(_PK, _key(utterance), {
            "data": json.dumps(data, ensure_ascii=False),
            "ttl": int(time.time()) + _TTL_SECONDS,  # native DynamoDB TTL attribute
        })
    except Exception:
        log.warning("intent_cache_write_failed", exc_info=True)
