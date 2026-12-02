"""Ask the recording judge about candidates banked before it guarded the index.

WHY THE INDEX HAS UNJUDGED ROWS
===============================
`song_store.upsert` now runs `recording_judge` on every candidate it writes, and
the read paths hide whatever it rejected. But the judge only ever sees a
candidate on the way IN, so the 5,225 rows banked before that existed carry no
verdict at all — `notTheRecord` is absent on every one of them — and a read
filter with nothing to filter by is a no-op.

That is not theoretical. Measured on the live index: asking for one famous song
served a channel named after the song itself rather than the band that recorded
it, because eight candidates were competing and none had been examined.

WHAT IT DOES NOT DO
===================
It never deletes and never reorders. It writes the same two fields `upsert`
writes — the rejected set and the examined set — so the existing read filter
starts working on rows it already had. The index is CROSS-USER, one row serving
everybody, so a verdict is recorded rather than acted on destructively.

Rows already carrying `judgedIds` are skipped, so this is resumable and a second
run costs nothing. Interrupt it freely.

COST. One model call per unexamined candidate, batched by `judge_titles`. The
judge's own docstring measures the whole product at about eight cents. Zero
YouTube quota.

    AWS_PROFILE=techrocks python scripts/judge_indexed_songs.py --dry-run --limit 50
    AWS_PROFILE=techrocks python scripts/judge_indexed_songs.py
"""

from __future__ import annotations

import argparse
import asyncio

from hearqa_ai.home.discovery import song_key, song_store
from hearqa_ai.shared.dynamodb import get_item, update_item

# Rows in flight. The judge fans out its own per-title calls underneath, so this
# multiplies with `recording_judge._MAX_CONCURRENCY`; keep it modest.
_PARALLEL = 4


async def _judge_row(song_sk: str, *, dry_run: bool) -> tuple[int, int]:
    """`(judged, rejected)` for one stored song."""
    row = await get_item(song_key.SONG_PK, song_sk) or {}
    candidates = [c for c in (row.get("candidates") or []) if c.get("videoId")]
    if not candidates:
        return (0, 0)

    # Resumable: a row that already carries verdicts is left alone. `upsert`
    # writes both fields together, so the presence of the examined set is the
    # honest "this row has been looked at" marker.
    if row.get(song_store._EXAMINED_FIELD) is not None:
        return (0, 0)

    rejected, examined = await song_store._judge_new(
        candidates, rejected=set(), examined=set()
    )
    if not examined:
        # The model answered for nothing — an outage, not a clean row. Writing
        # an empty examined set here would mark the row permanently looked-at
        # and it would never be judged again.
        return (0, 0)

    live = {str(c.get("videoId")) for c in candidates}
    if dry_run:
        return (len(examined), len(rejected & live))

    try:
        await update_item(
            song_key.SONG_PK,
            song_sk,
            update_expression=(
                f"SET {song_store._JUDGED_FIELD} = :j, "
                f"{song_store._EXAMINED_FIELD} = :e"
            ),
            expression_attribute_values={
                ":j": sorted(rejected & live),
                ":e": sorted(examined & live),
            },
        )
    except Exception as exc:  # noqa: BLE001 - one bad row must not stop the sweep
        print(f"  falhou {song_sk[:50]}: {exc}")
        return (0, 0)
    return (len(examined), len(rejected & live))


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0,
                    help="stop after N rows (0 = the whole index)")
    args = ap.parse_args()

    rows = await song_store.iter_all()
    if args.limit:
        rows = rows[: args.limit]
    print(f"examinando {len(rows)} linhas")

    sem = asyncio.Semaphore(_PARALLEL)
    judged = rejected = 0

    async def _one(r: dict) -> tuple[int, int]:
        async with sem:
            return await _judge_row(r["songKey"], dry_run=args.dry_run)

    for i in range(0, len(rows), 200):
        for j, rj in await asyncio.gather(*(_one(r) for r in rows[i:i + 200])):
            judged += j
            rejected += rj
        print(f"  {min(i + 200, len(rows))}/{len(rows)}  "
              f"julgados={judged}  rejeitados={rejected}")

    verb = "rejeitaria" if args.dry_run else "rejeitou"
    print(f"\njulgou {judged} candidatos | {verb} {rejected}")
    print("custo em quota do YouTube: 0")


if __name__ == "__main__":
    asyncio.run(main())
