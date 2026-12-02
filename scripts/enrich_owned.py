"""Fully enrich OWNED titles (details + facet + cinematic profile + embed) so they
appear in the facet/CINE-driven rails (AI categories, genres, top-rated), not just
the raw Movies/Series structural rails. Idempotent + globally amortized (skips
already-enriched). kind arg: 'series' | 'movie' | 'all'."""
import asyncio
import os
import sys
import time

os.environ.setdefault("DYNAMODB_TABLE_NAME","HearQA")
from hearqa_ai.enrichment import service, store
from hearqa_ai.enrichment.catalog_store import list_owned

U=os.environ.get("HEARQA_USER_ID") or sys.exit("defina HEARQA_USER_ID no ambiente")
KIND=sys.argv[1] if len(sys.argv)>1 else "series"
CONC=16
async def main():
    kinds=["movie","series"] if KIND=="all" else [KIND]
    owned=[]
    for k in kinds: owned+=await list_owned(U, kind=k)
    # skip titles that already have a facet (enriched somewhere on the platform)
    facets=await store.get_items([(f"TITLE#{o['tmdb_id']}","META") for o in owned])
    cold=[o for o in owned if (f"TITLE#{o['tmdb_id']}","META") not in facets]
    print(f"owned={len(owned)} already_enriched={len(owned)-len(cold)} to_enrich={len(cold)}", flush=True)
    sem=asyncio.Semaphore(CONC); done={"n":0}
    async def one(o):
        async with sem:
            try:
                await service.enrich(o.get("name") or "", kind=o.get("media_type") or "tv",
                                     source_tmdb_id=int(o["tmdb_id"]), region="BR")
                done["n"]+=1
            except Exception: pass
    t=time.monotonic()
    await asyncio.gather(*[one(o) for o in cold])
    print(f"enriched {done['n']}/{len(cold)} in {time.monotonic()-t:.0f}s", flush=True)
asyncio.run(main())
