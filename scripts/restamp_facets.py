"""Re-stamp owned-title FACETS from cached enrichment (adds newly-added facet fields like
origLang) WITHOUT re-enriching — get_any_enrichment -> write_title_facets. Cheap (DDB only,
no TMDB/LLM). Idempotent."""
import asyncio
import os
import time

os.environ.setdefault("DYNAMODB_TABLE_NAME","HearQA")
from hearqa_ai.enrichment import store
from hearqa_ai.enrichment.catalog_store import list_owned

import sys
U=os.environ.get("HEARQA_USER_ID") or sys.exit("defina HEARQA_USER_ID no ambiente")
CONC=24
async def main():
    owned=await list_owned(U)
    print(f"owned={len(owned)}", flush=True)
    sem=asyncio.Semaphore(CONC); done={"n":0,"lang":0}
    async def one(o):
        async with sem:
            try:
                enr=await store.get_any_enrichment(int(o["tmdb_id"]))
                if enr:
                    await store.write_title_facets(enr); done["n"]+=1
                    if getattr(enr,"original_language",None): done["lang"]+=1
            except Exception: pass
    t=time.monotonic()
    # chunk to bound memory
    for i in range(0,len(owned),400):
        await asyncio.gather(*[one(o) for o in owned[i:i+400]])
        print(f"  {min(i+400,len(owned))}/{len(owned)} restamped={done['n']} withLang={done['lang']}", flush=True)
    print(f"DONE restamped={done['n']} withLang={done['lang']} in {time.monotonic()-t:.0f}s", flush=True)
asyncio.run(main())
