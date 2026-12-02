#!/usr/bin/env python
"""Ask LRCLIB whether a banked song has synced words. Dry-run by default.

WHY THIS EXISTS
===============
The karaoke stage needs PROVEN synced lyrics. `song_store` records that as two
fields, deliberately:

    hasSyncedLyrics   True / False   — LRCLIB was asked, and this is the answer
    lyricsProbedAt    timestamp      — absent means NEVER ASKED

That distinction is the whole point. The old store had a single `singable`
boolean written defaulting to False and read defaulting to True in two places
and as `is not False` in a third, so the same absent field meant three
different things. Tri-state removes the guess.

WHAT THAT LEAVES TO DO
======================
The music app never probes — it has no use for lyrics — so every song that
reached the catalogue through search or harvest arrives UNPROBED. Measured
after the merge: **1,177 of 3,311 candidates (35.5%)** had never been asked.

Those songs are not broken and not lost, and a GUEST is unaffected: the search
path probes live and never filters, so asking for a song always returns it,
correctly labelled. The gap is the IDLE JUKEBOX, which requires proven words
(`jukebox._banked`) and has no user present to trigger a probe. This script
converts "never asked" into an answer so those songs become eligible.

COSTS NOTHING THE PRODUCT IS SHORT OF
=====================================
LRCLIB is free, keyless and uncapped, and the answer is cached 30 days
(`lrclib.CACHE_TTL_SECONDS`). **Zero YouTube quota** — that is the resource
that caps this product, and this never touches it.

USAGE
=====
    python scripts/probe_song_lyrics.py                # report only
    python scripts/probe_song_lyrics.py --apply        # write
    python scripts/probe_song_lyrics.py --limit 200    # a sample first
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hearqa_ai.home.discovery import song_key, song_store  # noqa: E402
from hearqa_ai.home.providers.lrclib import LyricsUnavailable, fetch_lyrics  # noqa: E402
from hearqa_ai.shared.dynamodb import close_resource  # noqa: E402

# Concurrent LRCLIB lookups. It is a small free service run by volunteers;
# hammering it would be both rude and self-defeating.
#
# MEASURED, NOT CHOSEN. At 8 a dry run over 60 songs produced a wall of HTTP
# 429s — "self-defeating" was already written here and was already happening.
# 2 keeps the sweep polite and still finishes the whole backlog in minutes,
# because each lookup is a single small GET.
_CONCURRENCY = 2

# Pause after a 429 before the next request. LRCLIB sends no Retry-After, so
# this is a fixed, deliberately generous back-off: the sweep has no deadline
# and the alternative is being throttled harder.
_BACKOFF_SECONDS = 5.0

# How long a "no synced words" answer is trusted before it is worth re-asking.
#
# A NO IS STALE, NOT PERMANENT. LRCLIB is a community catalogue that grows, so
# a title nobody had transcribed in June may be transcribed by September.
# Measured on a sample of the 652 stored no-answers: **4 of 20 (20%) changed
# to yes on a re-ask.**
#
# But most of the rest are correctly wordless — 2CELLOS and 40 Fingers are
# instrumental acts, and the file is full of choreography practice videos and
# 8D audio remixes. There is genuinely nothing to sing there, and re-asking
# them weekly would be pure noise against a volunteer-run service.
#
# 90 days is the compromise: long enough that a settled no is not re-litigated,
# short enough that a newly-transcribed song reaches a stage within a season.
_RECHECK_NO_AFTER_SECONDS = 90 * 86400


async def _probe(candidate: dict, song: dict | None = None) -> dict:
    """Ask LRCLIB about one candidate. Returns the fields to merge in.

    ASK WITH THE SONG'S NAME, NOT THE UPLOAD'S.
    ===========================================
    A candidate's `artist`/`title` are the YouTube CHANNEL and VIDEO TITLE —
    "Gusttavo Lima Oficial" / "Gusttavo Lima - Balada Boa - [DVD Gusttavo Lima
    e Você]". LRCLIB indexes recordings, not uploads, and matches none of that.
    The song row already holds the clean pair the key was derived from
    ("Gusttavo Lima" / "Balada"), and that pair matches:

        probed with the upload's strings   -> 0 cues   (recorded as "no words")
        probed with artistRaw/titleRaw     -> 77 cues

    Measured 2026-08-07 across the sertanejo/pagode corpus. Asking the wrong
    way does not error — it returns a confident "this song has no lyrics",
    which `_wants_probe` then protects for 90 days. Every song mis-asked this
    way silently leaves the karaoke jukebox.

    The upload's own strings stay as a FALLBACK: a candidate whose song row is
    missing its raw fields is still worth asking about.

    A failure yields NO fields rather than `hasSyncedLyrics=False` — an
    unreachable provider must not be recorded as "this song has no words",
    which would be indistinguishable from a real answer forever after.
    """
    song = song or {}
    artist = str(song.get("artistRaw") or candidate.get("artist") or "")
    title = str(song.get("titleRaw") or candidate.get("title") or "")
    duration = float(candidate.get("durationSeconds") or 0.0)
    if not title:
        return {}

    try:
        got = await fetch_lyrics(artist, title, duration)
    except LyricsUnavailable:
        # SLOW DOWN, then leave the candidate unprobed. Without the pause a
        # throttled sweep simply races through its whole backlog collecting
        # 429s, converting "we were asked to wait" into thousands of songs
        # left unprobed for no reason.
        await asyncio.sleep(_BACKOFF_SECONDS)
        return {}
    except Exception:
        # THE PROVIDER NEVER SPOKE — leave the candidate UNPROBED so a later
        # run asks again. `LyricsUnavailable` is the specific case (a 429, a
        # timeout); anything else that escapes is equally not an answer.
        #
        # ONE clause, not two. It previously caught `LyricsUnavailable` and
        # then `Exception` separately, which reads as careful and is not: the
        # broad clause makes the specific one unreachable-by-deletion, so a
        # test could not tell whether the distinction still existed.
        #
        # The distinction is real and lives in `fetch_lyrics`, which used to
        # return `None` for a transport failure as well as for a genuine miss.
        # A rate-limit therefore fell through to the code below and was banked
        # as `hasSyncedLyrics=False` — a verdict `_wants_probe` protects for 90
        # days. Measured: 60 songs at concurrency 8 produced a wall of HTTP
        # 429s, all of which this script counted as answers.
        return {}

    cues = (got.synced if got else None) or []
    out: dict = {
        "lyricsProbedAt": int(time.time()),
        "hasSyncedLyrics": bool(cues),
    }
    if cues:
        try:
            # The cue set's own length, for the sync-risk gap the party ranker
            # uses: an upload far longer than its lyrics is the wrong version.
            out["lyricLengthSeconds"] = int(float(cues[-1]["time"]))
        except (KeyError, TypeError, ValueError):
            pass
    return out


async def main(args) -> int:
    songs = await song_store.iter_all()
    print(f"  catalogue: {len(songs):,} songs")

    now = int(time.time())

    def _wants_probe(candidate: dict) -> bool:
        """True when this candidate should be asked (or re-asked)."""
        probed = candidate.get("lyricsProbedAt")
        if not probed:
            return True                      # never asked
        if candidate.get("hasSyncedLyrics"):
            return False                     # a YES does not go stale
        # A NO is worth re-asking once the catalogue has had time to grow.
        return (now - int(probed)) > _RECHECK_NO_AFTER_SECONDS

    never = sum(
        1 for s in songs for c in s["candidates"] if not c.get("lyricsProbedAt")
    )
    stale_no = sum(
        1 for s in songs for c in s["candidates"]
        if c.get("lyricsProbedAt")
        and not c.get("hasSyncedLyrics")
        and (now - int(c["lyricsProbedAt"])) > _RECHECK_NO_AFTER_SECONDS
    )
    todo = [s for s in songs if any(_wants_probe(c) for c in s["candidates"])]

    print(f"  never probed: {never:,}")
    print(f"  stale 'no' (>{_RECHECK_NO_AFTER_SECONDS // 86400}d): {stale_no:,}")
    print(f"  songs to touch: {len(todo):,}")
    if args.limit:
        todo = todo[: args.limit]
        print(f"  limited to: {len(todo):,}")

    if not todo:
        print("\n  Nothing to probe.")
        await close_resource()
        return 0

    gate = asyncio.Semaphore(_CONCURRENCY)
    with_words = without = failed = 0

    async def _one(song: dict) -> None:
        nonlocal with_words, without, failed
        async with gate:
            updated: list[dict] = []
            for candidate in song["candidates"]:
                if not _wants_probe(candidate):
                    updated.append(candidate)
                    continue
                fields = await _probe(candidate, song)
                if not fields:
                    failed += 1
                    updated.append(candidate)
                    continue
                if fields["hasSyncedLyrics"]:
                    with_words += 1
                else:
                    without += 1
                updated.append({**candidate, **fields})

            if args.apply:
                parts = str(song["songKey"]).split("|")
                key = song_key.SongKey(
                    artist_key=parts[1] if len(parts) > 1 else "",
                    title_key=parts[2] if len(parts) > 2 else "",
                )
                if key:
                    await song_store.upsert(
                        key,
                        updated,
                        artist_raw=str(updated[0].get("artist") or ""),
                        title_raw=str(updated[0].get("title") or ""),
                    )

    for i in range(0, len(todo), 200):
        await asyncio.gather(*(_one(s) for s in todo[i : i + 200]))
        print(f"    …{min(i + 200, len(todo)):,}/{len(todo):,}", flush=True)

    verb = "probed" if args.apply else "would probe"
    print(
        f"\n  {verb} {with_words + without:,} candidates: "
        f"{with_words:,} have synced words, {without:,} do not, "
        f"{failed:,} could not be reached (left unprobed, not recorded as No)"
    )
    if not args.apply:
        print("\n  Nothing written. Re-run with --apply.")
    await close_resource()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="write; otherwise report only")
    ap.add_argument("--limit", type=int, default=0, help="probe at most N songs")
    raise SystemExit(asyncio.run(main(ap.parse_args())))
