"""Build catalogue by ENUMERATING artist channels instead of searching for songs.

THE ECONOMICS
=============
This is the only lever that changes the shape of the quota problem:

    search.list        100 units  ->  1 song
    playlistItems.list   1 unit   ->  up to 50 songs

A day's 10,000 units buys ~99 songs by searching, or ~500,000 song-slots by
enumeration. Everything else in this codebase optimises around a 99-song/day
ceiling; this removes it.

The machinery already exists — `harvest_channel` enumerates a channel through
its uploads playlist, applies the quality and attribution gates, and returns
rows ready for `song_store.upsert`. It was only ever driven
opportunistically by radio refills. This drives it DELIBERATELY at the artists
a karaoke room actually asks for.

WHERE THE CHANNELS COME FROM
============================
Not from a hand-maintained list of channel ids — those rot, and a guessed
handle does not resolve (`queenofficial` is not a channel). They come from the
karaoke menus already banked: every entry is a videoId we chose, and
`enrich_videos` returns its `channelId` for **1 unit per 50 videos**. So the
seed list is free and self-maintaining: whatever rooms have asked for defines
whose catalogue is worth enumerating.

WHY A SCRIPT, NOT A BACKGROUND JOB
==================================
It spends the shared YouTube quota — the scarcest resource the product has,
which cannot be bought at any price. That should be a deliberate decision with
a budget someone sets, not something firing on its own against live users.

RUN
===
    AWS_PROFILE=techrocks uv run python scripts/harvest_karaoke_artists.py --dry-run
    AWS_PROFILE=techrocks uv run python scripts/harvest_karaoke_artists.py --budget 500

Idempotent: `claim_harvest` skips any channel already enumerated, so re-running
picks up where it stopped and costs nothing for work already done.

MEASURED ON THE FIRST REAL RUN
==============================
26 channels enumerated, index 184 -> 532 tracks: **348 new songs for ~34
units**. The same catalogue via `search.list` would have cost 35,148 units —
3.5 DAYS of the entire daily pool. 1034x cheaper.

Cover acts (2CELLOS, 40 FINGERS) ARE harvested, and that is correct: a
harvest-time gate cannot know the query, so covers are demoted at RANKING time
instead — verified live, "you shook me all night long" returns AC/DC while
"2cellos you shook me all night long" returns 2CELLOS. See
`lastfm.looks_like_real_recording`'s "WHAT THIS DOES NOT CATCH, ON PURPOSE".

ENUMERATION IS SLOW, AND UNITS ARE THE WRONG BUDGET
===================================================
Quota is NOT the limiting factor here — wall-clock is. `harvest_channel` makes
TWO Last.fm calls per track (`performs_track` + `canonical_artist`), serially,
for up to 50 tracks: roughly 100 round-trips per artist. A 26-channel run costs
~34 quota units and takes over ten minutes.

So `--max-minutes` is the budget that actually binds, and it is the default
stop condition. `--budget` remains a hard quota ceiling for safety, but it will
almost never be what stops a run. Progress is flushed per channel so a long run
is observable rather than silent.
"""

from __future__ import annotations

import argparse
import asyncio
import time

from hearqa_ai.home.discovery import song_key, song_store
from hearqa_ai.home.discovery.harvest import harvest_channel
from hearqa_ai.home.providers.youtube import _api_key, enrich_videos
from hearqa_ai.shared.dynamodb import close_resource, iter_by_pk_with_sk_prefix

# `enrich_videos` batches 50 ids per call at 1 unit; `harvest_channel` pages
# `playlistItems` at 1 unit per 50 tracks. Both are rounding errors next to a
# 100-unit search, which is the entire point.
_ENRICH_BATCH = 50
_UNITS_PER_ENRICH = 1
_UNITS_PER_HARVEST_PAGE = 1
_TRACKS_PER_PAGE = 50


async def _videos_from_menus(limit: int) -> list[str]:
    """YouTube ids drawn from the karaoke menus already banked.

    These are results the ranker CHOSE for real queries, so their channels are
    by definition the artists rooms ask for — a better seed list than any chart
    and one that maintains itself.
    """
    seen: list[str] = []
    for row in await song_store.iter_all():
        # ONLY the top entry. Taking every entry sounds more thorough and is
        # strictly worse: a menu holds 8 versions of one song, so 240 menus
        # became 1,896 videos and a 400-video cap covered just 50 SONGS. The
        # rest of each menu is alternate uploads — lyric channels, covers,
        # compilations — whose catalogues are not what a room asks for.
        # Measured: that is how "Mundo Bita" and "Los Chikos Del Maiz" got
        # enumerated ahead of the artists people actually queue.
        #
        # The top entry is the one the ranker CHOSE, so its channel is the
        # artist. One video per song, 240 songs per 240 slots.
        for entry in (row.get("entries") or [])[:1]:
            vid = str(entry.get("videoId") or "")
            # Skip `direct` fallbacks: an archive.org URL has no channel.
            if vid and not vid.startswith("http") and vid not in seen:
                seen.append(vid)
                if len(seen) >= limit:
                    return seen
    return seen


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--budget", type=int, default=500,
        help="hard ceiling on YouTube units (default 500 — ~5 searches' worth)",
    )
    ap.add_argument("--max-videos", type=int, default=400)
    ap.add_argument(
        "--max-minutes", type=float, default=8.0,
        help="wall-clock ceiling — the budget that actually binds (default 8)",
    )
    args = ap.parse_args()

    if not _api_key():
        raise SystemExit(
            "YOUTUBE_API_KEY is not set — enumeration would silently no-op.\n"
            "Use the DEV key (separate GCP project, its own 10k/day pool):\n"
            "  export $(grep -E '^YOUTUBE_API_KEY=' .env | xargs)"
        )

    videos = await _videos_from_menus(args.max_videos)
    print(f"{len(videos)} banked karaoke videos to resolve channels from")

    spent = 0
    channels: dict[str, str] = {}
    for i in range(0, len(videos), _ENRICH_BATCH):
        if spent + _UNITS_PER_ENRICH > args.budget:
            break
        batch = videos[i : i + _ENRICH_BATCH]
        if args.dry_run:
            spent += _UNITS_PER_ENRICH
            continue
        try:
            details = await enrich_videos(batch)
        except Exception as exc:
            print(f"  enrich failed: {exc}")
            continue
        spent += _UNITS_PER_ENRICH
        for vid, meta in (details or {}).items():
            cid = (meta or {}).get("channelId")
            if cid and cid not in channels:
                channels[cid] = str((meta or {}).get("channelTitle") or cid)

    print(f"{len(channels)} distinct artist channels (cost ~{spent} units)", flush=True)

    harvested = skipped = 0
    tracks_total = 0
    started = time.monotonic()
    for cid, title in channels.items():
        elapsed = (time.monotonic() - started) / 60
        if elapsed >= args.max_minutes:
            print(f"time limit reached ({elapsed:.1f} min) — re-run to continue; "
                  "already-enumerated channels are skipped for free", flush=True)
            break
        # One page is the honest unit of budgeting: `harvest_channel` may page
        # further, but 50 tracks per artist is already deep for a party.
        if spent + _UNITS_PER_HARVEST_PAGE > args.budget:
            print(f"budget reached ({spent} units) — {len(channels) - harvested - skipped} channels left")
            break
        if args.dry_run:
            print(f"  would enumerate: {title[:40]}", flush=True)
            spent += _UNITS_PER_HARVEST_PAGE
            harvested += 1
            continue
        # Idempotent: a channel any container has already enumerated is
        # skipped for free, so re-running this costs nothing for prior work.
        if not await song_store.claim_harvest(cid):
            skipped += 1
            continue
        try:
            tracks = await harvest_channel(cid, max_tracks=_TRACKS_PER_PAGE)
        except Exception as exc:  # harvest_channel promises not to raise; belt and braces
            print(f"  FAILED {title[:34]}: {exc}")
            continue
        spent += _UNITS_PER_HARVEST_PAGE
        if not tracks:
            # Give the claim back — a zero-yield channel is not a retired one.
            await song_store.release_harvest_claim(cid)
            continue
        # One upsert per SONG. The old `remember` took a batch of rows, each
        # carrying its own pre-built key; the store now owns key construction
        # and merges candidates rather than replacing them.
        for t in tracks:
            key = song_key.parts(t["artist"], t["title"])
            if not key:
                continue
            await song_store.upsert(
                key,
                [{
                    "videoId": t["videoId"],
                    "title": t["title"],
                    "artist": t["artist"],
                    "durationSeconds": t.get("durationSeconds"),
                    "srcKind": "youtube",
                }],
                artist_raw=t["artist"],
                title_raw=t["title"],
            )
        harvested += 1
        tracks_total += len(tracks)
        print(f"  {len(tracks):>3} tracks from {title[:40]}", flush=True)
        await asyncio.sleep(0.3)  # neighbourly; also removes rate as a variable

    verb = "would spend" if args.dry_run else "spent"
    print(
        f"\n{harvested} channels enumerated, {skipped} already done, "
        f"{tracks_total} tracks indexed; {verb} ~{spent} units of {args.budget}"
    )
    if tracks_total:
        print(
            f"equivalent search cost: {tracks_total * 101:,} units "
            f"({tracks_total * 101 / max(spent, 1):.0f}x cheaper)"
        )

    await close_resource()


if __name__ == "__main__":
    asyncio.run(main())
