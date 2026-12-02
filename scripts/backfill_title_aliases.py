"""Make every already-indexed song reachable by its bare title.

THE PROBLEM, MEASURED
=====================
A song row is permanent ("NO TTL, EVER" — `song_store`). The attribution that
supplies the ARTIST half of its key is not: it shares `lastfm.CACHE_TTL_SECONDS`
(7 days), whose comment justifies the number for *similarity graphs*, which do
drift. Identity does not — but it inherited the TTL by sharing the cache.

So a bare ask degrades over time. `_merged_lookup` derives `song_key.parts("",
"problem child")` -> `s1||problem child`, which cannot reach the stored
`s1|ac dc|problem child`. Measured on production, 2026-08-18:

    37 of 50 indexed songs (74%) had already lost their attribution

One of them was literally `titleRaw="Problem Child"` with `artistRaw="AC/DC"`
sitting in the very same row. The artist was never missing — the read just had
no way to ask for it. Each such miss costs a 100-unit YouTube search from a
budget of 100 CALLS PER DAY for the entire product.

WHY AN ALIAS AND NOT A NEW INDEX
================================
An alias row is a POINTER with no TTL, and `remember_alias` MERGES into a list,
so two artists sharing a title coexist — which they must: 288 titles (6%) in
this index have more than one artist, and "creep" is legitimately Radiohead AND
Stone Temple Pilots. A title GSI would reintroduce exactly the ambiguity
`song_key` exists to prevent, and would double every write.

Costs zero YouTube quota: every fact used here is already stored.

`search.py` now writes this alias on the way in, so this script only has to
catch up the rows banked before that existed. Idempotent — `remember_alias`
merges, so re-running adds nothing.

    AWS_PROFILE=techrocks python scripts/backfill_title_aliases.py --dry-run
    AWS_PROFILE=techrocks python scripts/backfill_title_aliases.py
"""

from __future__ import annotations

import argparse
import asyncio

from hearqa_ai.home.discovery import song_key, song_store

# Concurrency. Enough to finish ~5k rows in a couple of minutes rather than the
# ~18 measured sequentially; low enough not to contend with live traffic on an
# on-demand table.
_PARALLEL = 16


async def _one(row: dict, *, dry_run: bool) -> str:
    """`"wrote"`, `"had"`, or `"skipped"` for a single stored song."""
    song_sk = row.get("songKey") or row.get("SK")
    if not song_sk:
        return "skipped"

    artist_key = str(row.get("artistKey") or "")
    title_key = str(row.get("titleKey") or "")
    if not title_key:
        return "skipped"

    # THE ALIAS IS KEYED ON WHAT A PERSON SAYS, so it must be built from the
    # same normalisation the lookup applies to an utterance. `titleKey` is
    # already accent-folded and artist-stripped by `song_key.parts`, which is
    # exactly the shape `alias()` would produce from someone typing the title —
    # and it avoids re-deriving from `titleRaw`, which is a raw YouTube video
    # title on harvested rows ("BLACKPINK - DDU-DU DDU-DU (Color Coded Lyrics)")
    # that nobody would ever say.
    alias_key = song_key.alias(title_key)
    if not alias_key:
        return "skipped"

    target = song_key.SongKey(artist_key=artist_key, title_key=title_key)
    if target.sk != song_sk:
        # The row's own fields must rebuild its own key. If they do not, this
        # row predates the current key rule and guessing would file the alias
        # under the wrong song.
        return "skipped"

    existing = await song_store.resolve_alias(alias_key)
    if any(k.sk == song_sk for k in existing):
        return "had"

    if dry_run:
        return "wrote"

    await song_store.remember_alias(alias_key, [target])
    return "wrote"


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="count what would change, write nothing")
    ap.add_argument("--limit", type=int, default=0,
                    help="stop after N rows (for a quick check)")
    args = ap.parse_args()

    rows = await song_store.iter_all()
    if args.limit:
        rows = rows[: args.limit]
    print(f"linhas no indice: {len(rows)}")

    tally = {"wrote": 0, "had": 0, "skipped": 0}
    sem = asyncio.Semaphore(_PARALLEL)

    async def _guarded(r: dict) -> str:
        async with sem:
            try:
                return await _one(r, dry_run=args.dry_run)
            except Exception as exc:
                # Best-effort by design: a failed alias costs a re-paid search
                # later, never a broken request. Never abort the sweep for one
                # bad row.
                print(f"  falhou {r.get('songKey')}: {exc}")
                return "skipped"

    done = 0
    for i in range(0, len(rows), 500):
        chunk = rows[i: i + 500]
        for outcome in await asyncio.gather(*(_guarded(r) for r in chunk)):
            tally[outcome] += 1
        done += len(chunk)
        print(f"  {done}/{len(rows)}  novas={tally['wrote']} "
              f"ja tinham={tally['had']} puladas={tally['skipped']}")

    verb = "escreveria" if args.dry_run else "escreveu"
    print(f"\n{verb} {tally['wrote']} aliases de titulo | "
          f"ja existiam {tally['had']} | puladas {tally['skipped']}")
    print("custo em quota do YouTube: 0")


if __name__ == "__main__":
    asyncio.run(main())
