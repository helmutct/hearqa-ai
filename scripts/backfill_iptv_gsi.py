"""One-time backfill: stamp GSI1/GSI2 attributes on existing IPTV source-META
rows (cost-anomaly fix, 2026-07-15 — see cache.py module header).

Background: scan_due_sources / scan_enrich_due_sources were rewritten from a
full-table Scan+FilterExpression (which billed RCU for every one of the
1.3M+ items in the whole single table, every hour) to a Query against GSI1
("stalest first") / GSI2 ("eligible + recently active"). Going forward,
upsert_source_meta / touch_source_seen / mark_source_importing stamp
GSI1_PK/GSI1_SK/GSI2_PK/GSI2_SK on every write — but rows written BEFORE
that fix deployed have neither attribute, so they're invisible to the new
Query-based sweeps until their next natural refresh. Since this project has
no real production users, that "silent gap" is not
acceptable to just wait out — sources could sit stale indefinitely. This
script closes the gap once, immediately.

What it does:
  1. Scan all IPTV source-META rows (SK == "META", PK begins_with "IPTV#SRC#").
     This IS a Scan, but it is a one-time / rare-admin operation over a tiny
     subset of the table (source count, not 1.3M rows) — exactly the
     "acceptable Scan" bucket per this codebase's own convention (see
     scan_all_source_metas / AdminService), not a recurring cost driver.
  2. For each row missing GSI1_PK/GSI1_SK, compute them from the row's own
     `lastRefreshAt` — same formula upsert_source_meta uses.
  3. For each row eligible per the same `_enrich_eligible` rule used by
     upsert_source_meta, missing GSI2_PK/GSI2_SK, compute them from the
     row's own `lastSeenAt`.
  4. Conditional UpdateItem per row (attribute_not_exists guard) — never
     clobbers a row that's already been naturally rewritten with fresh
     values, and safe to re-run (idempotent, only fills gaps).

Usage:
    uv run python scripts/backfill_iptv_gsi.py            # dry run (default)
    uv run python scripts/backfill_iptv_gsi.py --apply     # actually writes
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

os.environ.setdefault("DYNAMODB_TABLE_NAME", "HearQA")

import aioboto3
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hearqa_ai.iptv.cache import (
    GSI1_DUE_REFRESH_PK,
    GSI2_ENRICH_DUE_PK,
    _enrich_eligible,
    _epoch_sort_key,
)

TABLE = os.environ["DYNAMODB_TABLE_NAME"]
REGION = os.environ.get("AWS_REGION", "us-east-1")


async def scan_source_meta_rows(table) -> list[dict]:
    """All IPTV source-META rows — one-time Scan, see module docstring."""
    items: list[dict] = []
    kwargs: dict = {
        "FilterExpression": "SK = :meta AND begins_with(PK, :p)",
        "ExpressionAttributeValues": {":meta": "META", ":p": "IPTV#SRC#"},
    }
    while True:
        resp = await table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return items


def plan_update(item: dict) -> dict[str, str] | None:
    """Returns the {attr: value} that need stamping, or None if the row
    already has everything it should."""
    updates: dict[str, str] = {}

    if "GSI1_PK" not in item or "GSI1_SK" not in item:
        updates["GSI1_PK"] = GSI1_DUE_REFRESH_PK
        updates["GSI1_SK"] = _epoch_sort_key(item.get("lastRefreshAt"))

    eligible = _enrich_eligible(
        kind=item.get("kind"),
        has_vod=item.get("hasVod"),
        has_series=item.get("hasSeries"),
        access=item.get("access"),
    )
    if eligible and ("GSI2_PK" not in item or "GSI2_SK" not in item):
        updates["GSI2_PK"] = GSI2_ENRICH_DUE_PK
        updates["GSI2_SK"] = _epoch_sort_key(item.get("lastSeenAt"))

    return updates or None


async def apply_update(table, item: dict, updates: dict[str, str]) -> bool:
    """Conditional UpdateItem: only sets attributes that are STILL missing at
    write time (attribute_not_exists guard) — safe against a concurrent
    natural refresh racing this script, and safe to re-run."""
    set_parts = []
    cond_parts = []
    names: dict[str, str] = {}
    values: dict[str, str] = {}
    for i, (attr, val) in enumerate(updates.items()):
        alias = f"#a{i}"
        vkey = f":v{i}"
        names[alias] = attr
        values[vkey] = val
        set_parts.append(f"{alias} = {vkey}")
        cond_parts.append(f"attribute_not_exists({alias})")
    try:
        await table.update_item(
            Key={"PK": item["PK"], "SK": item["SK"]},
            UpdateExpression="SET " + ", ".join(set_parts),
            ConditionExpression=" AND ".join(cond_parts),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False  # already stamped concurrently since we scanned — fine
        raise


async def main(apply: bool) -> None:
    session = aioboto3.Session(region_name=REGION)
    async with session.resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(TABLE)
        rows = await scan_source_meta_rows(table)
        print(f"Found {len(rows)} IPTV source-META rows in {TABLE!r}.")

        to_update: list[tuple[dict, dict[str, str]]] = []
        for row in rows:
            updates = plan_update(row)
            if updates:
                to_update.append((row, updates))

        print(f"{len(to_update)} rows need GSI backfill:")
        gsi1_count = sum(1 for _, u in to_update if "GSI1_PK" in u)
        gsi2_count = sum(1 for _, u in to_update if "GSI2_PK" in u)
        print(f"  GSI1 (due-refresh index): {gsi1_count} rows")
        print(f"  GSI2 (enrich-due index):  {gsi2_count} rows")

        if not apply:
            print("\nDRY RUN — no writes made. Re-run with --apply to write.")
            for row, updates in to_update[:20]:
                print(f"  {row['PK']} -> {updates}")
            if len(to_update) > 20:
                print(f"  ... and {len(to_update) - 20} more")
            return

        stamped = skipped = 0
        for row, updates in to_update:
            ok = await apply_update(table, row, updates)
            if ok:
                stamped += 1
            else:
                skipped += 1
        print(f"\nDone. stamped={stamped} skipped_already_current={skipped}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Actually write (default: dry run).")
    args = parser.parse_args()
    asyncio.run(main(args.apply))
