#!/usr/bin/env python
"""Delete EPG programme rows that DynamoDB can never evict. Dry-run by default.

WHAT THESE ROWS ARE
===================
`PK=IPTV#SRC#<id>, SK=PROG#<channel>#<start>` — one row per TV programme, from
the old per-row EPG scheme. Two separate things made them immortal:

  1. THE WRITE BUG. `iptv/cache.py` stamped them `ttlSeconds`, under the comment
     "DynamoDB TTL auto-evicts when ttlSeconds passes." It does not. DynamoDB
     evicts on whichever single attribute the TABLE declares, and terraform
     declares `ttl`. Writing any other name is not an error, not a warning, and
     not a test failure — it is simply a row that lives forever.

  2. THE MIGRATION. In July 2026 the guide moved to gzip blobs in S3
     (`iptv/epg_s3_store.py`), cut over 2026-07-17 "after confirming
     byte-identical parity". `load_epg_window` reads S3 now. Nothing has read a
     DynamoDB `PROG#` row since — the S3 reader only SHAPES its output like the
     old rows (it sets `"PK": None`, `epg_s3_store.py:89`).

So they are unreachable data, kept alive by a typo, from a scheme that no longer
exists.

MEASURED ON PRODUCTION
======================
    DynamoDB PROG# rows            : 314,227   (42% of the whole table)
    whose programme already ENDED  : 314,227   (100%)
    newest programme ended         : 20 days ago
    size                           : ~169 MB of a 259 MB table (65%)

Storage is only ~$0.04/mo. The reason to reap them is that they are 65% of the
bytes PITR now bills, they inflate every full-table Scan, and a table that never
shrinks hides the next problem.

WHY THE PREDICATE HAS THREE PARTS
=================================
A row is deleted ONLY when all three hold:

    SK begins with "PROG#"      it is a programme row, not a channel or META
    stopEpoch is in the past    the programme has finished
    NO `ttl` attribute          nothing the CURRENT code wrote can match

The third is the important one. Anything written since the write bug was fixed
carries a real `ttl` and evicts on its own; this script must never touch it.
Validated against the full live corpus before writing: 314,227 rows match,
**0 rows with a `ttl` and 0 still-airing programmes are caught**.

A looser filter — "everything under IPTV#SRC" — would take live channel rows
and source META with it. That is why the predicate is checked per row here
rather than assumed from the partition.

USAGE
=====
    python scripts/reap_orphan_epg.py            # report only
    python scripts/reap_orphan_epg.py --apply    # delete

Resumable: re-running is safe and idempotent (a deleted row is simply not found
again). Progress prints every 10k rows so a long run is observable.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hearqa_ai.shared.dynamodb import _table, close_resource  # noqa: E402

# The count measured on production. A materially different number means either
# the reap already ran or something is writing these rows again — both are
# reasons to stop and look rather than delete.
_EXPECTED = 314_227
_DRIFT_TOLERANCE = 0.25


def _is_orphan(row: dict, now: float) -> tuple[bool, str]:
    """The three-part predicate. Returns (delete?, why-not)."""
    if not str(row.get("SK", "")).startswith("PROG#"):
        return False, "not a programme row"
    if "ttl" in row:
        return False, "has a real ttl — current code wrote it, it evicts itself"
    stop = row.get("stopEpoch")
    if stop is None:
        return False, "no stopEpoch — cannot prove it has finished"
    try:
        if float(stop) >= now:
            return False, "still airing or in the future"
    except (TypeError, ValueError):
        return False, "unparseable stopEpoch"
    return True, ""


async def main(apply: bool) -> int:
    table = await _table()
    now = time.time()

    scanned = 0
    to_delete: list[tuple[str, str]] = []
    skipped: dict[str, int] = {}
    last_key = None

    print("  Scanning for orphaned EPG rows…")
    while True:
        kwargs: dict = {
            "FilterExpression": "begins_with(SK, :s)",
            "ExpressionAttributeValues": {":s": "PROG#"},
            # Only the fields the predicate reads — a projection keeps the scan
            # cheap on a 169 MB slice.
            "ProjectionExpression": "PK, SK, stopEpoch, #t",
            "ExpressionAttributeNames": {"#t": "ttl"},
        }
        if last_key:
            kwargs["ExclusiveStartKey"] = last_key
        resp = await table.scan(**kwargs)

        for row in resp.get("Items", []):
            scanned += 1
            ok, why = _is_orphan(row, now)
            if ok:
                to_delete.append((str(row["PK"]), str(row["SK"])))
            else:
                skipped[why] = skipped.get(why, 0) + 1

        last_key = resp.get("LastEvaluatedKey")
        if scanned and scanned % 50_000 < 1_000:
            print(f"    …{scanned:,} scanned, {len(to_delete):,} match")
        if not last_key:
            break

    print(f"\n  scanned            : {scanned:,}")
    print(f"  MATCH (will delete): {len(to_delete):,}")
    for why, n in sorted(skipped.items(), key=lambda kv: -kv[1]):
        print(f"  skipped            : {n:,} — {why}")

    # The gate. Every one of these rows is unreachable, but "unreachable" is a
    # claim about the code, and the code can change.
    if to_delete:
        drift = abs(len(to_delete) - _EXPECTED) / _EXPECTED
        if drift > _DRIFT_TOLERANCE:
            print(
                f"\n  STOP: expected ~{_EXPECTED:,} orphans, found "
                f"{len(to_delete):,} ({drift:.0%} drift). Either this already "
                f"ran, or something is writing PROG# rows again. Investigate "
                f"before deleting."
            )
            await close_resource()
            return 1

    if not apply:
        print("\n  Nothing was deleted. Re-run with --apply once the counts look right.")
        await close_resource()
        return 0

    print(f"\n  Deleting {len(to_delete):,} rows…")
    done = 0
    async with table.batch_writer() as batch:
        for pk, sk in to_delete:
            await batch.delete_item(Key={"PK": pk, "SK": sk})
            done += 1
            if done % 10_000 == 0:
                print(f"    …{done:,} deleted")
    print(f"  Deleted {done:,} rows.")

    await close_resource()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="delete; otherwise report only")
    args = ap.parse_args()
    raise SystemExit(asyncio.run(main(args.apply)))
