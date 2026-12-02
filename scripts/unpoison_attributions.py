"""Drop bare-title attributions a harvest took from a far more famous artist.

WHAT WENT WRONG
===============
`remember_attribution` wrote `_attribution_key(title)` — the BARE TITLE — with
whatever artist the harvest happened to be reading. A channel called
"FAKE MUSIC - Topic" uploaded "Back in Black (Soul)", whose `clean_title` is
`back in black`, and that key is byte-identical to AC/DC's. So the cache held
`back in black -> Fake Music` and search served the wrong recording with AC/DC's
own row sitting in the index beside it.

`remember_attribution` no longer does this (see `_may_claim_bare_title`), but a
row already written survives its 7-day TTL. This repairs the stolen ones.

WHY IT DELETES RATHER THAN REWRITES
===================================
Deleting restores "not attributed yet", and the next lookup re-derives the
answer through the normal ranked path — the code that was always correct.
Writing the ranked artist in here would bake THIS script's judgement into the
cache, and a wrong entry would then look exactly like a legitimate one.

WHY IT IS NOT A BLANKET REFRESH
===============================
Measured before writing this: of 20 indexed titles with a live attribution, 11
disagreed with a fresh Last.fm call, and fresh was WORSE on about half —
"Ingênua" Dalto -> Dulce María, "One Day" Bebe Rexha -> Björk, and four titles
lost attribution entirely. Only a decisive popularity gap separates a theft from
a legitimate long-tail answer, so this touches only rows that fail that test.

Costs zero YouTube quota. Last.fm has no daily cap.

    AWS_PROFILE=techrocks python scripts/unpoison_attributions.py --dry-run
    AWS_PROFILE=techrocks python scripts/unpoison_attributions.py
"""

from __future__ import annotations

import argparse
import asyncio
import random

from hearqa_ai.home.discovery import song_key, song_store
from hearqa_ai.home.providers import lastfm as L
from hearqa_ai.shared.dynamodb import delete_item, get_item

# Concurrency against Last.fm. It has no daily cap, but it is a courtesy
# dependency and a harvest-sized burst is rude.
_PARALLEL = 6


async def _verdict(title: str) -> tuple[str, str, str] | None:
    """`(title, cached, ranked)` when the cached artist was STOLEN, else None."""
    cached = await L.cached_canonical_artist(title)
    if not cached:
        return None

    # The cache-free ranking, deliberately: `canonical_artist` reads the very
    # row under test and would answer with the poison.
    try:
        ranked, matches = await L._ranked_performer(title)
    except Exception:  # noqa: BLE001 - one bad title must not stop the sweep
        return None
    if not ranked:
        return None

    # EXACTLY THE RULE THE WRITE PATH NOW ENFORCES, so the sweep can only
    # delete rows `remember_attribution` would refuse to write today. Two
    # copies of this judgement would drift, and a drifted DELETE is
    # unrecoverable.
    #
    # `_same_act` first: a credit naming the other ("<artist> & The Band") is
    # the same act, and a strict key comparison flagged one as a thief.
    # Then first position: the owner of a title is who Last.fm ranks first,
    # not who has the most listeners — a small act's own song would otherwise
    # be "stolen" by any bigger artist with a colliding title.
    if L._same_act(ranked, cached):
        return None
    # A resposta tem de ser sobre ESTE título. `track.search` casa por título ou
    # por nome de artista, então um título que também é nome de banda volta com
    # outra música em primeiro lugar — apagar por isso destruiria uma linha boa.
    if not L._matches_the_title(matches, title):
        return None
    if L._owns_the_title(matches, cached):
        return None
    return (title, cached, ranked)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would be dropped, delete nothing")
    ap.add_argument("--limit", type=int, default=0,
                    help="examine only N songs (0 = the WHOLE index, the default)")
    args = ap.parse_args()

    rows = await song_store.iter_all()
    # THE WHOLE INDEX BY DEFAULT. A sample would leave known-bad rows serving
    # the wrong artist until their TTL expired, and a poisoned row is exactly
    # the kind of problem that is invisible until a listener hits it. Last.fm
    # has no daily cap, so completeness costs time and nothing else.
    #
    # `--limit` samples deterministically for a quick check; the fixed seed
    # makes a re-run examine the same set, so a second pass verifies the first.
    sample = (
        random.Random(4242).sample(rows, min(args.limit, len(rows)))
        if args.limit else rows
    )
    print(f"índice: {len(rows)} linhas | examinando {len(sample)}")

    sem = asyncio.Semaphore(_PARALLEL)
    stolen: list[tuple[str, str, str]] = []

    async def _one(row: dict) -> None:
        full = await get_item(song_key.SONG_PK, row["songKey"]) or {}
        title = (full.get("titleRaw") or "").strip()
        if not title:
            return
        async with sem:
            got = await _verdict(title)
        if got:
            stolen.append(got)

    for i in range(0, len(sample), 100):
        await asyncio.gather(*(_one(r) for r in sample[i:i + 100]))
        print(f"  {min(i + 100, len(sample))}/{len(sample)}  roubos: {len(stolen)}")

    print(f"\natribuições roubadas: {len(stolen)}")
    for title, cached, ranked in stolen[:25]:
        print(f"   {title[:34]:36} cache={cached[:18]:20} ranqueado={ranked[:18]}")

    if args.dry_run:
        print("\n(dry-run — nada apagado)")
        return

    dropped = 0
    for title, _cached, _ranked in stolen:
        try:
            await delete_item(L._CACHE_PK, L._attribution_key(title))
            dropped += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  falhou {title[:30]}: {exc}")

    print(f"\napagadas {dropped} linhas — a próxima busca re-deriva pelo caminho ranqueado")
    print("custo em quota do YouTube: 0")


if __name__ == "__main__":
    asyncio.run(main())
