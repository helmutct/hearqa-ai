"""One-time backfill: stamp accurate ``linkedUserCount`` on existing IPTV
source-META rows (cost-anomaly follow-up, 2026-07-15 — see cache.py's
``scan_due_sources`` / ``scan_enrich_due_sources`` / ``register_user_source`` /
``delete_user_source``).

Background: ``linkedUserCount`` gates the hourly due-scan and the enrich
sweep — a source with zero linked users is skipped instead of refreshing
(and, for Xtream sources, driving LLM-touching poster enrichment) forever.
Going forward, ``register_user_source``/``delete_user_source`` keep the
counter exact via ADD +1/-1 on every link/unlink. But sources that already
had links BEFORE this instrumentation deployed have no ``linkedUserCount``
attribute at all — which the due-scan filter correctly treats as "owned"
(never starve a real source on ambiguous data), so nothing breaks, but a
source that in fact has ZERO real owners today keeps refreshing until its
first post-deploy link/unlink event happens to touch it. Since this project
has no real production users and the orphaned-source
cost driver is the whole point of this fix, we backfill the true count now
instead of waiting for it to self-correct.

What it does:
  1. Scan all ``IPTV#USER#{uid}`` / ``SRC#{source_id}`` link rows (a Scan,
     but a one-time / rare-admin operation over a tiny link-row subset of
     the table, not the 1.3M-item bulk — same "acceptable Scan" bucket as
     ``scan_all_source_links`` / ``backfill_iptv_gsi.py``).
  2. Group by ``sourceId`` to get the TRUE current owner count per source.
  3. Scan all IPTV source-META rows and SET ``linkedUserCount`` to the true
     count (0 for sources with no link rows at all — genuinely orphaned).
     A plain ``SET`` (not ``ADD``), so it's idempotent and safe to re-run —
     always ends up at the actual current count regardless of prior state.

Usage:
    uv run python scripts/backfill_linked_user_count.py            # dry run
    uv run python scripts/backfill_linked_user_count.py --apply     # writes
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import os

os.environ.setdefault("DYNAMODB_TABLE_NAME", "HearQA")

import aioboto3
from botocore.exceptions import ClientError

TABLE = os.environ["DYNAMODB_TABLE_NAME"]
REGION = os.environ.get("AWS_REGION", "us-east-1")


async def scan_all_link_rows(table) -> list[dict]:
    """Every user->source link row (SK begins_with SRC#, PK begins_with
    IPTV#USER#) — same shape as cache.scan_all_source_links."""
    items: list[dict] = []
    kwargs: dict = {
        "FilterExpression": "begins_with(SK, :sk) AND begins_with(PK, :pk)",
        "ExpressionAttributeValues": {":sk": "SRC#", ":pk": "IPTV#USER#"},
        "ProjectionExpression": "PK, SK, sourceId",
    }
    while True:
        resp = await table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return items


async def scan_all_source_meta_rows(table) -> list[dict]:
    """Every IPTV source-META row — same shape as cache.scan_all_source_metas."""
    items: list[dict] = []
    kwargs: dict = {
        "FilterExpression": "SK = :meta AND begins_with(PK, :p)",
        "ExpressionAttributeValues": {":meta": "META", ":p": "IPTV#SRC#"},
        "ProjectionExpression": "PK, linkedUserCount",
    }
    while True:
        resp = await table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return items


async def set_linked_user_count(table, source_pk: str, count: int) -> None:
    await table.update_item(
        Key={"PK": source_pk, "SK": "META"},
        UpdateExpression="SET linkedUserCount = :c",
        ConditionExpression="attribute_exists(PK)",
        ExpressionAttributeValues={":c": count},
    )


async def main(apply: bool) -> None:
    session = aioboto3.Session(region_name=REGION)
    async with session.resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(TABLE)

        links = await scan_all_link_rows(table)
        print(f"Found {len(links)} user->source link rows.")

        counts: collections.Counter[str] = collections.Counter()
        for link in links:
            sid = link.get("sourceId") or link.get("SK", "")[len("SRC#"):]
            if sid:
                counts[sid] += 1

        metas = await scan_all_source_meta_rows(table)
        print(f"Found {len(metas)} IPTV source-META rows.")

        to_update: list[tuple[str, int, int | None]] = []
        for meta in metas:
            pk = meta["PK"]
            source_id = pk[len("IPTV#SRC#"):]
            true_count = counts.get(source_id, 0)
            current = meta.get("linkedUserCount")
            if current != true_count:
                to_update.append((pk, true_count, current))

        orphaned = sum(1 for _, c, _ in to_update if c == 0)
        print(f"{len(to_update)} source-META rows need a linkedUserCount correction:")
        print(f"  -> {orphaned} will become 0 (genuinely orphaned — no real owners)")
        print(f"  -> {len(to_update) - orphaned} will be corrected to a positive count")

        if not apply:
            print("\nDRY RUN — no writes made. Re-run with --apply to write.")
            for pk, true_count, current in to_update[:30]:
                print(f"  {pk}: linkedUserCount {current!r} -> {true_count}")
            if len(to_update) > 30:
                print(f"  ... and {len(to_update) - 30} more")
            return

        updated = failed = 0
        for pk, true_count, _current in to_update:
            try:
                await set_linked_user_count(table, pk, true_count)
                updated += 1
            except ClientError as e:
                print(f"  FAILED {pk}: {e}")
                failed += 1
        print(f"\nDone. updated={updated} failed={failed}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Actually write (default: dry run).")
    args = parser.parse_args()
    asyncio.run(main(args.apply))
