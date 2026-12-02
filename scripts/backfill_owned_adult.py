"""Backfill the isAdult flag on existing owned rows from the provider's adult categories
(same signal the browse pages use). No re-resolution — just stamps the flag."""
import asyncio
import os

os.environ.setdefault("DYNAMODB_TABLE_NAME","HearQA")
from hearqa_ai.enrichment import catalog_store
from hearqa_ai.enrichment.catalog_store import _catalog_pk, _owned_sk
from hearqa_ai.iptv import creds_store
from hearqa_ai.iptv.catalog_index import _adult_category_ids
from hearqa_ai.iptv.xtream import fetch_series, fetch_vod_streams, parse_vod_items
from hearqa_ai.shared.dynamodb import update_item

import sys
U=os.environ.get("HEARQA_USER_ID") or sys.exit("defina HEARQA_USER_ID no ambiente")
SRC=os.environ.get("HEARQA_SOURCE_ID") or sys.exit("defina HEARQA_SOURCE_ID no ambiente")
async def main():
    creds=await creds_store.get_creds(U,SRC)
    adult_cids=await _adult_category_ids(creds)
    mv,se=await asyncio.gather(fetch_vod_streams(creds), fetch_series(creds))
    items=parse_vod_items(mv,False)+parse_vod_items(se,True)
    adult_play={str(it["id"]) for it in items if str(it.get("category_id") or "") in adult_cids}
    print(f"adult provider categories={len(adult_cids)} adult play_ids={len(adult_play)}")
    owned=await catalog_store.list_owned(U)
    n=0
    for o in owned:
        if str(o.get("play_id") or "") in adult_play:
            await update_item(_catalog_pk(U), _owned_sk(o["media_type"], int(o["tmdb_id"])),
                update_expression="SET isAdult = :a", expression_attribute_values={":a": True})
            n+=1
    print(f"stamped isAdult=true on {n} owned rows")
asyncio.run(main())
