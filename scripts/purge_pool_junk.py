"""Judge every EXISTING station pool once, so banked junk stops being served.

WHY THIS EXISTS
===============
`station_pool.save` now judges tracks as they are written, but pools written
before that shipped carry no verdict — and by design `load` treats "no verdict"
as "keep", so an old pool keeps serving whatever it banked. On the live index
that meant `s1|queen||` served "Top 10 Famous Songs by Queen", "EVERY QUEEN SONG
RANKED!" and "Freddie Mercury's Most Iconic Interview Moments" on every visit.

Those pools would each be judged on their NEXT write, but a warm pool may not be
rewritten for two weeks (`_REFRESH_AFTER_SECONDS`), and a pool nobody refills is
never rewritten at all. This walks them all once.

COST
====
Measured: 49 pools, ~2,168 banked tracks, ONE model call per title — about
**$0.08 in total**, once. It spends no YouTube quota whatsoever: it reads
DynamoDB and asks the text model about titles it already holds.

One call per title rather than a batch because the batched shape was measured
to destroy real music: on 168 rows from these very pools it killed 8 real songs
of 118 to catch 12 junk, against 1 and 16 for one-at-a-time. Eight cents is the
right price for not deleting a fourteenth of the catalogue.

USAGE
=====
    AWS_PROFILE=techrocks .venv/bin/python scripts/purge_pool_junk.py --dry-run
    AWS_PROFILE=techrocks .venv/bin/python scripts/purge_pool_junk.py

`--dry-run` prints exactly what WOULD be rejected and writes nothing. Run it
first: this is the one place where a bad model day would be written down for
every user, and reading the list takes a minute.

WHAT IT COSTS THE CATALOGUE — MEASURE THIS AGAIN BEFORE EACH RUN
================================================================
On a random 120-track sample of the whole index, scored against an independent
larger model that could see the channel:

    junk caught        20 of 36   (56%)
    real songs hidden   3 of 84   (3.6%)

Extrapolated: ~364 junk tracks stop being served, ~54 real ones are demoted.
The casualties are `- Topic` rows with bare, unusual titles ("less", "stupid
song") — nothing distinguishes them from a random upload of the same name.

That trade is worth taking, but it is a JUDGEMENT, not a fact: re-measure it
before running, because a model or prompt change moves both numbers.

SAFE BY CONSTRUCTION
====================
- Never deletes an envelope. It only records a verdict alongside the pool, so a
  bad call is reversible by clearing the field — the tracks are still there.
- Never empties a station: a pool whose every track is rejected is left alone,
  matching `load`'s own guard.
- Fails open per pool. One pool that errors is logged and skipped, not fatal.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from hearqa_ai.home.discovery import station_pool
from hearqa_ai.shared.dynamodb import put_items, query_by_pk_with_sk_prefix


async def _pools() -> list[dict]:
    # Prefixed on the pool version, not "" — DynamoDB rejects an empty string
    # as a key value ("The AttributeValue for a key attribute cannot contain an
    # empty string value"). Every pool key starts with the version anyway, so
    # this is the full set, and a future version bump orphans old rows exactly
    # as `pool_key` intends.
    return await query_by_pk_with_sk_prefix(
        station_pool._PK, f"{station_pool._POOL_VERSION}|"
    )


async def main(dry_run: bool) -> int:
    rows = await _pools()
    print(f"{len(rows)} pools\n")

    total_tracks = 0
    total_rejected = 0
    total_calls = 0
    changed = 0

    for row in rows:
        sk = row.get("SK", "?")
        envelopes, known, examined = station_pool._decode(row)
        if not envelopes:
            continue
        total_tracks += len(envelopes)

        fresh = [e for e in envelopes if e.id not in examined]
        if not fresh:
            continue
        total_calls += len(fresh)   # one model call per title

        new_rejects, answered = await station_pool._judge(fresh)
        if not answered:
            print(f"  SKIP {sk} — model answered for nothing (rate limit / outage)")
            continue
        rejected = (known | new_rejects) & {e.id for e in envelopes}

        # Same guard `load` applies: a station is never emptied by its verdicts.
        if rejected and len(rejected) >= len(envelopes):
            print(f"  SKIP {sk} — every track rejected ({len(envelopes)}), leaving as-is")
            continue

        new = rejected - known
        if not new:
            continue

        changed += 1
        total_rejected += len(new)
        print(f"  {sk}  ({len(envelopes)} tracks, rejecting {len(new)}):")
        for e in envelopes:
            if e.id in new:
                print(f"      - {(e.subtitle or '?')[:24]:24} | {e.title[:60]}")

        if dry_run:
            continue

        row[station_pool._JUDGED_FIELD] = sorted(rejected)
        # Only what the model ANSWERED for — a failed chunk must stay unjudged
        # so a later run retries it, rather than being whitelisted forever.
        row[station_pool._EXAMINED_FIELD] = sorted(examined | answered)
        try:
            await put_items([row])
        except Exception as exc:  # one bad write must not stop the sweep
            print(f"      WRITE FAILED: {type(exc).__name__}: {exc}")

    print(
        f"\n{'DRY RUN — nothing written' if dry_run else 'written'}: "
        f"{changed} pools changed, {total_rejected} tracks rejected "
        f"of {total_tracks}, ~{total_calls} model calls "
        # gpt-oss-20b, measured: ~97 prompt + ~58 completion tokens per title
        # at $0.10/$0.50 per 1M.
        f"(~${total_calls * (97*0.10 + 58*0.50) / 1_000_000:.4f})"
    )
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print, write nothing")
    args = ap.parse_args()
    sys.exit(asyncio.run(main(args.dry_run)))
