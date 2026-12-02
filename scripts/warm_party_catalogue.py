#!/usr/bin/env python
"""Bank the songs a party will actually shout, before the party.

WHY THIS EXISTS
===============
A guest request that MISSES the catalogue costs 101 YouTube units and makes the
guest wait on a live fan-out. A request that HITS costs zero and answers from
DynamoDB. The catalogue already holds 3,245 songs, but coverage is uneven: the
most-shouted sertanejo and pagode titles were never searched, so they miss.

Warming converts "will cost 101 units mid-party" into "already banked". The
work is done the night before, on the DEV key, so the party's own grant is
untouched.

WHY THE NIGHT BEFORE IS FREE
============================
Google resets the grant at midnight Pacific = 09:00 Spain. A party at 14:00
Spain starts with a full 10,000 units regardless of what tonight spent. Tonight's
quota is genuinely use-it-or-lose-it.

WHAT IT WARMS
=============
Top tracks per style, from Last.fm's own popularity ranking — NOT a hand-written
song list. A hardcoded list would encode one person's taste and go stale; asking
Last.fm "who are this tag's top artists, and what are their top tracks" is a
mechanism that improves as listening data does.

USAGE
=====
    python scripts/warm_party_catalogue.py --budget 200      # dry run
    python scripts/warm_party_catalogue.py --budget 200 --apply
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hearqa_ai.home.discovery import search, search_cache, song_key, song_store  # noqa: E402
from hearqa_ai.home.providers import lastfm, youtube_budget  # noqa: E402
from hearqa_ai.home.providers.lrclib import fetch_lyrics  # noqa: E402
from hearqa_ai.shared.dynamodb import close_resource, delete_item  # noqa: E402

# Styles this party will ask for, in priority order. Brazilian first — the
# guests are Brazilian — then the international rock/80s the user named.
#
# These are Last.fm TAGS, not song lists. The songs come from live popularity
# data, so this stays correct as tastes move.
STYLES: list[tuple[str, int]] = [
    ("sertanejo", 30),
    ("pagode", 24),
    ("samba", 24),
    ("mpb", 20),
    ("rock", 24),
    ("pop", 20),
    ("80s", 20),
    ("classic rock", 16),
    ("forro", 12),
    ("axe", 10),
    ("rock brasileiro", 12),
    ("bossa nova", 8),
]

# A song only helps the karaoke stage if LRCLIB has synced words. Checking that
# is FREE (keyless, uncapped), so it runs BEFORE the paid YouTube search — a
# title with no lyrics is not worth 101 units at a karaoke party.
_CONCURRENCY = 4


async def _banked(artist: str, title: str) -> list[dict]:
    """The candidates the catalogue already holds for this song."""
    try:
        return await song_store.get(song_key.parts(artist, title)) or []
    except Exception:
        return []


async def _already_banked(artist: str, title: str) -> bool:
    """True when a YouTube search would teach the catalogue NOTHING.

    Deliberately NOT "is it karaoke-ready?". Those are different questions and
    conflating them wasted a warm-up run: a song can be fully banked with eight
    candidates and still read as not-ready because nobody has asked LRCLIB
    about it yet. Re-searching it buys nothing — the missing part is the FREE
    lyrics probe, not the 101-unit search.

    `find_all` makes the same distinction and will short-circuit on its alias
    before spending anything, so a script that treats "no lyrics yet" as "needs
    searching" burns its whole budget re-asking answered questions.
    """
    return bool(await _banked(artist, title))


async def _has_words(artist: str, title: str) -> bool:
    """Free LRCLIB check. Gates the paid search so quota buys singable songs."""
    try:
        got = await fetch_lyrics(artist, title, 0.0)
    except Exception:
        return False
    return bool(got and got.synced)


# Version/edition suffixes Last.fm carries on a track name. They name a
# RECORDING, not a song, and they poison two things downstream:
#
#   * `performs_track("Sorriso Maroto", "ela ao vivo")` -> False, because
#     "Ela - Ao Vivo" is not how the track is indexed. The write gate then
#     refuses a perfectly good song and the 101 units buy nothing.
#   * the song key becomes `s1|sorriso maroto|ela ao vivo`, so a guest asking
#     for "Ela" misses the row entirely.
#
# Measured 2026-08-07: 9 of 12 warm searches were wasted this way. Stripping
# them asks for the SONG, which is what both the gate and a guest mean.
_EDITION_RX = re.compile(
    r"\s*[-–(\[]?\s*\b("
    r"ao vivo|acústico|acustico|live|remix|remaster(ed)?|radio edit|"
    r"versão|versao|version|feat\.?|part\.?|participação|participacao"
    r")\b.*$",
    re.IGNORECASE,
)


def _song_title(raw: str) -> str:
    """The song's name, without the edition that names one recording of it."""
    return _EDITION_RX.sub("", raw).strip(" -–([") or raw.strip()


async def _candidate_titles(tag: str, want: int) -> list[tuple[str, str]]:
    """(artist, title) pairs for a style, MOST FAMOUS FIRST.

    Ordering matters because quota is the binding constraint: at 101 units a
    search, a day buys ~99 songs out of a ~1,856-song gap. Whatever the budget,
    it should buy the songs a room is most likely to shout.

    Fame is taken from Last.fm's own listener counts rather than tag position.
    Tag rank says "this act belongs to this genre"; listeners say "this many
    people actually play this track". The difference is large in the tail — tag
    rank alone treats artist #1 and artist #90 as equals, so a scarce budget
    was buying deep cuts before it bought "Evidências".

    A mechanism, not a hand-tuned list: as listening shifts, the ranking shifts
    with it, and nothing here needs maintaining.
    """
    artists = await lastfm.tag_top_artists(tag, limit=100)
    # Round-robin one track per artist before taking a second from anyone, so a
    # style is represented by many acts rather than one act's whole discography.
    per_artist: list[list[tuple[str, str]]] = []
    # Look at far more artists than the budget can buy. The already-banked
    # filter below removes most of them for free, and a night that only
    # considered `want` artists would run dry as the catalogue fills — the
    # whole point is that the pool must outgrow what we already have.
    for name in artists[: max(want * 4, 40)]:
        try:
            tracks = await lastfm.artist_top_tracks(name, limit=3)
        except Exception:
            continue
        seen: set[str] = set()
        cleaned: list[tuple[str, str]] = []
        for t in tracks:
            song = _song_title(t)
            # Stripping editions collapses "Ela" and "Ela - Ao Vivo" into one
            # title; keep the first so quota is not spent twice on it.
            if song and song.lower() not in seen:
                seen.add(song.lower())
                cleaned.append((name, song))
        per_artist.append(cleaned)

    # Round-robin by DEPTH first: every artist's #1 track outranks anyone's #2.
    # This is what keeps a style broad instead of buying one act's back
    # catalogue, and it is the cheap half of the ordering.
    ordered: list[tuple[str, str]] = []
    for depth in range(3):
        for bucket in per_artist:
            if depth < len(bucket):
                ordered.append(bucket[depth])

    # DISCARD WHAT WE ALREADY HAVE **BEFORE** RANKING, NOT AFTER.
    #
    # The catalogue is finite and the world's music is not, so the useful
    # question is never "what is famous?" — it is "what is famous that we do
    # not yet have?". Filtering after the cut answers the first question and
    # then throws most of the answer away: ask for 8, get "Evidências" and
    # "Creep" (already banked for weeks), and spend 2 searches instead of 8.
    #
    # The check is a cheap DynamoDB read and costs no YouTube quota, so it can
    # run across a much wider pool than the budget. That is what lets a run
    # keep finding NEW songs on the tenth night as easily as the first.
    fresh: list[tuple[str, str]] = []

    async def _keep(pair: tuple[str, str]) -> None:
        if not await _banked(*pair):
            fresh.append(pair)

    await asyncio.gather(*(_keep(p) for p in ordered))

    # Then rank the survivors by REAL listener counts. `track_listeners` is
    # cached and costs no YouTube quota, so ranking is free relative to the
    # 101 units a search costs — worth paying to make sure those units land on
    # the most-shouted song we are actually missing.
    scored: list[tuple[int, tuple[str, str]]] = []

    async def _score(pair: tuple[str, str]) -> None:
        try:
            plays = await lastfm.track_listeners(pair[0], pair[1])
        except Exception:
            plays = 0
        scored.append((plays, pair))

    await asyncio.gather(*(_score(p) for p in fresh[: want * 4]))
    scored.sort(key=lambda x: -x[0])
    return [pair for _plays, pair in scored][:want]


async def main(args) -> int:
    if not os.environ.get("YOUTUBE_API_KEY"):
        print("  REFUSING: YOUTUBE_API_KEY is not exported.")
        print("  Export a key explicitly — see 'A regra da cota' in CLAUDE.md.")
        print("  Prefer YOUTUBE_API_KEY_DEV: it is a separate GCP project with")
        print("  its own grant, so warming cannot starve production.")
        return 1

    budget = args.budget
    spent = banked = skipped_banked = skipped_nolyrics = failed = 0
    started = time.time()

    # REFUSE RATHER THAN NO-OP.
    #
    # The guard counts spend per GRANT, and this key's grant may already be
    # gone — in which case every search below is refused before it reaches
    # YouTube and the run banks nothing. That is a silent failure worth an
    # early, loud exit: it is exactly what wasted a night of dev quota.
    left = await youtube_budget.remaining_today()
    print(f"  this key's grant: {left:,} units left ({left // 101} searches)")
    if args.apply and left < 101:
        print("\n  REFUSING: this key has no grant left today.")
        print("  Every search would be refused and nothing would be banked.")
        print("  The grant resets at midnight Pacific (09:00 Spain).")
        await close_resource()
        return 1

    print(f"  warm-up starting — budget {budget} searches ({budget * 101:,} units)")
    print(f"  apply={args.apply}\n")

    for tag, want in STYLES:
        if spent >= budget:
            break
        pairs = await _candidate_titles(tag, want)
        print(f"  {tag}: {len(pairs)} candidate titles")

        gate = asyncio.Semaphore(_CONCURRENCY)
        tag_banked = 0

        async def _one(artist: str, title: str) -> None:
            nonlocal spent, banked, skipped_banked, skipped_nolyrics, failed
            nonlocal tag_banked
            async with gate:
                if spent >= budget:
                    return
                if await _already_banked(artist, title):
                    skipped_banked += 1
                    return
                if not await _has_words(artist, title):
                    skipped_nolyrics += 1
                    return
                if spent >= budget:
                    return
                spent += 1
                query_text = f"{artist} {title}"
                if not args.apply:
                    banked += 1
                    tag_banked += 1
                    return
                # DROP THE 1-HOUR FAN-OUT CACHE ROW FIRST.
                #
                # `find_all` checks that cache BEFORE the block that writes the
                # song store, so a cache hit returns results and banks nothing.
                # Warming a song that was searched in the last hour therefore
                # spends nothing and teaches nothing — measured at 22 of 24
                # searches wasted, visible only as `home_discovery_cache_hit`.
                #
                # `exclude=` looks like the cleaner lever but is the wrong one:
                # a non-empty `rejected` set disables `cacheable`, and the same
                # flag guards the WRITE — so it would suppress the very thing
                # warming exists to do. Deleting the row is precise: the next
                # caller re-runs the fan-out and re-caches a fresh answer.
                try:
                    await delete_item(
                        search_cache._PK,
                        search_cache._cache_key(query_text, "music", "BR"),
                    )
                except Exception:
                    pass

                try:
                    # The normal search path — it dual-writes the song store,
                    # so warming uses exactly the code a guest would.
                    await search.find_all(
                        query_text,
                        hinted_kind="music",
                        country="BR",
                        limit=5,
                    )
                except Exception:
                    failed += 1
                    return

                # COUNT WHAT LANDED, NOT WHAT WAS ATTEMPTED.
                #
                # The first version counted a completed `find_all` as "banked".
                # It is not: `find_all` returns results happily while writing
                # nothing — a budget refusal, a provider miss and a successful
                # bank are indistinguishable from the outside. That version
                # reported ~90 songs banked against ZERO rows written, and the
                # only reason it was caught was an independent row count.
                #
                # Re-reading the store costs one cheap DynamoDB get and makes
                # the report mean what it says.
                # VERIFY UNDER THE KEY THE STORE ACTUALLY WROTE.
                #
                # The write path keys on `cached_canonical_artist(query)`, not
                # on the name Last.fm gave us, and the two disagree often
                # enough to matter: Last.fm says "Grupo Bom Gosto", the
                # canonical resolver says "Bom Gosto", and the row lands under
                # `s1|bom gosto|...`. Checking only Last.fm's spelling reports
                # a successful bank as a failure — which is how a working run
                # looked like a broken one.
                if await _banked(artist, title):
                    banked += 1
                    tag_banked += 1
                    return
                try:
                    canon = await search.cached_canonical_artist(query_text)
                except Exception:
                    canon = None
                if canon and canon.lower() != artist.lower() and await _banked(canon, title):
                    banked += 1
                    tag_banked += 1
                else:
                    failed += 1

        await asyncio.gather(*(_one(a, t) for a, t in pairs))
        print(
            f"    +{tag_banked} banked   (spent {spent}/{budget}, "
            f"{skipped_banked} already had, {skipped_nolyrics} no lyrics)"
        )

    mins = (time.time() - started) / 60
    print(
        f"\n  done in {mins:.1f} min — {banked} VERIFIED in the store, "
        f"{skipped_banked} already present, {skipped_nolyrics} lack synced "
        f"lyrics, {failed} searched but did NOT land"
    )
    print(f"  units spent: {spent * 101:,}")
    if args.apply and spent and banked == 0:
        print(
            "\n  WARNING: every search ran and NOTHING was stored. That is the "
            "signature of a refused budget or an unreachable provider — not of "
            "a catalogue that was already full."
        )
    if not args.apply:
        print("\n  Nothing written. Re-run with --apply.")
    await close_resource()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="write; otherwise report only")
    ap.add_argument("--budget", type=int, default=80, help="max YouTube searches")
    raise SystemExit(asyncio.run(main(ap.parse_args())))
