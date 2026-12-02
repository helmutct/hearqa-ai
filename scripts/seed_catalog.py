"""One-off founder backfill: walk the owned catalog with the FIXED deadline-cursor
logic (no more skipping) and a bumped resolve concurrency so it seeds a rich
movies+series catalog quickly. Resets the cursor to 0 for a clean, gap-free walk.

The deployed cron keeps its conservative concurrency; this only bumps the local
module globals for this one process. Idempotent (global cache + owned upserts).

Run:  TMDB_READ_ACCESS_TOKEN=<v4> XTREAM_KMS_KEY_ID=<id> uv run python scripts/seed_catalog.py [reset]
"""

from __future__ import annotations

import asyncio
import os
import sys

from hearqa_ai.enrichment import catalog_store
from hearqa_ai.iptv import catalog_index, creds_store

# Bump throughput for the one-off (well under TMDB's ~50 req/s).
catalog_index._RESOLVE_CONCURRENCY = 24
catalog_index._ENRICH_CONCURRENCY = 6
catalog_index._ENRICH_CHUNK_CAP = 24
# "noenrich" → pure fast RESOLUTION sweep (enrich separately via enrich_owned.py,
# so Bedrock's per-title latency doesn't bottleneck resolving the whole catalog).
if "noenrich" in sys.argv:
    catalog_index._ENRICH_CHUNK_CAP = 0

from hearqa_ai.iptv.catalog_index import index_catalog_chunk  # noqa: E402

# Quem e qual fonte: vem do ambiente, nao do codigo — sao identificadores de
# uma conta e de uma assinatura IPTV reais.
#   HEARQA_USER_ID=<sub do Cognito>  HEARQA_SOURCE_ID=<id da fonte Xtream>
USER_ID = os.environ.get("HEARQA_USER_ID", "")
SOURCE_ID = os.environ.get("HEARQA_SOURCE_ID", "")
if not USER_ID or not SOURCE_ID:
    raise SystemExit("defina HEARQA_USER_ID e HEARQA_SOURCE_ID no ambiente")
REGION = os.environ.get("HEARQA_REGION", "BR")
MAX_PASSES = 60
SERIES_TARGET = 5000


async def _counts() -> tuple[int, int]:
    m = len(await catalog_store.list_owned(USER_ID, kind="movie"))
    s = len(await catalog_store.list_owned(USER_ID, kind="series"))
    return m, s


async def main() -> None:
    creds = await creds_store.get_creds(USER_ID, SOURCE_ID)
    if not creds:
        print("NO CREDS"); return
    if "reset" in sys.argv:
        await catalog_store.put_status(USER_ID, SOURCE_ID, {"cursor": 0, "layout": catalog_index._LAYOUT_VERSION})
        print("cursor reset to 0")
    m0, s0 = await _counts()
    print(f"BEFORE: movies={m0} series={s0}")
    for i in range(MAX_PASSES):
        res = await index_catalog_chunk(
            USER_ID, SOURCE_ID, creds, budget=700, deadline_seconds=55.0, region=REGION,
        )
        m, s = await _counts()
        print(f"pass {i+1}: cursor={res['cursor']}/{res['total']} matched={res['matched']} done={res['done']} | movies={m} series={s}")
        if s >= SERIES_TARGET or res["done"]:
            break
    m1, s1 = await _counts()
    print(f"AFTER: movies={m1} series={s1}")


if __name__ == "__main__":
    os.environ.setdefault("DYNAMODB_TABLE_NAME", "HearQA")
    asyncio.run(main())
