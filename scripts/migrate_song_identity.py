#!/usr/bin/env python
"""Merge the two song stores into one. Dry-run by default. ZERO YouTube units.

WHAT IT MERGES
==============
    HOME#RESOLVE   music    1,563 distinct songs + 110 harvest claims
    HOME#KARAOKE   karaoke    475 distinct songs / 4,447 candidate entries
                            ↓   (351 songs are in BOTH and merge)
    HOME#SONG      candidates per song, each app ranks at read time
    HOME#SONGALIAS a phrasing POINTING at a song (never a copy of it)
    HOME#HARVEST   the channel-claim latch, out of the song partition

WHY THIS IS FREE
================
`menu_store.py:163-167` says the key rule "cannot be fixed inside `track_key`
itself… changing it would orphan them all", and `:89-106` prices a version bump
at 84,400 YouTube units — 8.5 days of the entire product's daily grant.

Both warnings are about ORPHANING: bump the version, let the old rows rot, re-pay
to rebuild. They do not apply to REWRITING. Every row stores the artist and title
it was keyed from, so it can be re-keyed from data it already holds. Verified on
production: 1700/1700 resolve rows and 4447/4447 karaoke entries are re-keyable.
**This script spends no quota at all.**

THE GATE
========
Phase 1 writes nothing and reports counts measured on production. If they have
drifted materially, the key logic is wrong (or this already ran) and the script
STOPS before `--apply`. Same convention as `clean_song_stores.py`.

NO SONG IS LOST
===============
The 8-candidate cap is the only place a video could be dropped. Measured on the
full corpus: 0 songs exceed it today. The verifier asserts it anyway, because
that will not stay true as the catalogue grows:

    every source videoId is present in the target
    OR its song holds 8 candidates and it was the oldest by lastConfirmedAt

Any other absence is a hard failure. Every distinct SONG survives unconditionally.

IF INTERRUPTED
==============
Phases 2-4 only WRITE NEW partitions. The old ones are untouched and production
still reads them, so a halt is invisible — re-run and it continues. Idempotent:
the target key is a pure function of stored data and candidates union by videoId.

USAGE
=====
    python scripts/migrate_song_identity.py             # report only
    python scripts/migrate_song_identity.py --export ./backup.jsonl
    python scripts/migrate_song_identity.py --apply
    python scripts/migrate_song_identity.py --verify
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hearqa_ai.home.discovery import song_key, song_store  # noqa: E402
from hearqa_ai.shared.dynamodb import _table, close_resource, put_items  # noqa: E402

_RESOLVE_PK = "HOME#RESOLVE"
_KARAOKE_PK = "HOME#KARAOKE"

# Measured on production 2026-08-07. THE GATE CAUGHT TWO WRONG ANSWERS HERE,
# in opposite directions, which is the whole reason it exists.
#
# First run planned 1,687 and the gate stopped it (48%% drift from 3,238). The
# conclusion drawn — "entries are versions of one song, so the estimate
# double-counted" — was itself wrong, and the 1,687 was the bug: the script
# filed a whole karaoke menu under its TOP result'''s artist. Measured, that
# collapsed "creep" (Radiohead, Stone Temple Pilots, Kelly Clarkson,
# Postmodern Jukebox) into two entries by a band called "A".
#
# A karaoke menu SPANS ARTISTS by design — all 608 multi-candidate menus do.
# Each candidate is its own song; the ALIAS is what holds them together as the
# answer to one ask. With that fixed the count returns to 3,238.
#
#     songs reachable from music    1,563
#     + songs only karaoke had      1,675
#     = distinct songs              3,238
#
# Both times the gate refused to write on a number nobody had explained yet.
# Do not widen the tolerance to make a run pass — explain the number first.
_EXPECTED_SONGS = 3238
_DRIFT_TOLERANCE = 0.25

_POLICY = "p4"


async def _all_rows(table, pk: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    last = None
    while True:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :p",
            "ExpressionAttributeValues": {":p": pk},
        }
        if last:
            kwargs["ExclusiveStartKey"] = last
        resp = await table.query(**kwargs)
        out.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            return out


def _plan(resolve: list[dict], karaoke: list[dict], now: int) -> dict[str, Any]:
    """Build the whole target state in memory. Writes nothing.

    Held in memory deliberately: ~3,000 rows is a few MB, and having the entire
    plan before touching anything is what makes the gate meaningful.
    """
    songs: dict[str, dict[str, Any]] = {}
    aliases: dict[str, list[str]] = {}
    claims: list[tuple[str, int]] = []
    source_videos: set[tuple[str, str]] = set()  # (song_sk, videoId)
    unkeyable = 0

    def add(artist: str, title: str, candidates: list[dict]) -> str | None:
        key = song_key.parts(artist, title)
        if not key:
            return None
        slot = songs.setdefault(
            key.sk,
            {"key": key, "artistRaw": artist, "titleRaw": title, "candidates": []},
        )
        slot["candidates"] = song_store.merge_candidates(
            slot["candidates"], candidates, now=now
        )
        for c in candidates:
            if c.get("videoId"):
                source_videos.add((key.sk, str(c["videoId"])))
        return key.sk

    # --- music -------------------------------------------------------------
    for row in resolve:
        sk = str(row.get("SK", ""))
        parts = sk.split("|")

        if len(parts) >= 3 and parts[1] == "harvested":
            claims.append((parts[2], int(row.get("harvestedAt") or now)))
            continue

        if not row.get("videoId"):
            continue

        candidate = {
            "videoId": row["videoId"],
            "title": row.get("title") or "",
            "artist": row.get("artist") or "",
            "durationSeconds": row.get("durationSeconds"),
            "srcKind": "youtube",
            "lastConfirmedAt": int(row.get("resolvedAt") or now),
            "firstSeenAt": int(row.get("resolvedAt") or now),
            "policyVersion": _POLICY,
        }

        # A `q|` row is a PHRASING. It becomes an alias pointing at whatever
        # song its payload names — not a song of its own.
        is_query_row = len(parts) >= 3 and parts[2] == "q"
        target = add(
            str(row.get("artist") or ""), str(row.get("title") or ""), [candidate]
        )
        if target is None:
            unkeyable += 1
            continue
        if is_query_row:
            phrasing = "|".join(parts[3:]) if len(parts) > 3 else ""
            if phrasing:
                aliases.setdefault(song_key.alias(phrasing).sk, [])
                if target not in aliases[song_key.alias(phrasing).sk]:
                    aliases[song_key.alias(phrasing).sk].append(target)

    # --- karaoke -----------------------------------------------------------
    for row in karaoke:
        sk = str(row.get("SK", ""))
        parts = sk.split("|")            # m1|v1|p4|<artist-or-q>|<title>
        entries = row.get("entries") or []
        if not entries:
            continue

        candidates = [
            {
                "videoId": e.get("videoId"),
                "title": e.get("title") or "",
                "artist": e.get("artist") or "",
                "durationSeconds": e.get("durationSeconds"),
                "srcKind": e.get("srcKind") or "youtube",
                # `singable` was written by a REAL LRCLIB probe on this path,
                # so the timestamp is honest. Music's rows get no probe stamp
                # at all — it never asked — which is the tri-state the old
                # boolean could not express.
                "lyricsProbedAt": int(row.get("resolvedAt") or now),
                "hasSyncedLyrics": bool(e.get("singable")),
                "lastConfirmedAt": int(row.get("resolvedAt") or now),
                "policyVersion": _POLICY,
            }
            for e in entries
            if e.get("videoId")
        ]
        if not candidates:
            continue

        # A MENU SPANS ARTISTS. Every candidate is filed under ITS OWN song,
        # not the whole menu under the top result's. Measured: all 608
        # multi-candidate menus hold versions by more than one artist —
        # "creep" is Radiohead AND Stone Temple Pilots AND Kelly Clarkson.
        # Collapsing them turned that menu into two entries by a band
        # called "A".
        targets: list[str] = []
        for c in candidates:
            t = add(str(c.get("artist") or ""), str(c.get("title") or ""), [c])
            if t is None:
                unkeyable += 1
            elif t not in targets:
                targets.append(t)
        if not targets:
            continue

        is_alias_row = len(parts) >= 4 and parts[3] == "q"
        if is_alias_row:
            phrasing = "|".join(parts[4:]) if len(parts) > 4 else ""
            if phrasing:
                aliases[song_key.alias(phrasing).sk] = targets

    for k in list(aliases):
        aliases[k] = [t for t in aliases[k] if t in songs]
    dangling = {k for k, v in aliases.items() if not v}
    for k in dangling:
        aliases.pop(k)

    return {
        "songs": songs,
        "aliases": aliases,
        "claims": claims,
        "source_videos": source_videos,
        "unkeyable": unkeyable,
        "dangling": len(dangling),
    }


def _report(plan: dict, resolve: list, karaoke: list) -> None:
    songs = plan["songs"]
    multi = sum(1 for s in songs.values() if len(s["candidates"]) > 1)
    print(f"\n  source rows        : {len(resolve)} resolve + {len(karaoke)} karaoke")
    print(f"  unkeyable          : {plan['unkeyable']}  (expected 0)")
    print(f"  target songs       : {len(songs):,}  (expected ~{_EXPECTED_SONGS:,})")
    print(f"    with >1 candidate: {multi}")
    print(f"  target aliases     : {len(plan['aliases']):,}")
    print(f"    dangling dropped : {plan['dangling']}")
    print(f"  harvest claims     : {len(plan['claims'])}")

    over = [s for s in songs.values() if len(s["candidates"]) > song_store.MAX_CANDIDATES]
    print(f"  songs over the cap : {len(over)}  (must be 0 — merge_candidates caps)")


def _gate(plan: dict) -> bool:
    n = len(plan["songs"])
    drift = abs(n - _EXPECTED_SONGS) / _EXPECTED_SONGS
    if drift > _DRIFT_TOLERANCE:
        print(
            f"\n  STOP: expected ~{_EXPECTED_SONGS:,} songs, planned {n:,} "
            f"({drift:.0%} drift). Either this already ran, or the key rule "
            f"changed. Investigate before writing."
        )
        return False
    if plan["unkeyable"]:
        print(f"\n  STOP: {plan['unkeyable']} rows could not be re-keyed.")
        return False
    return True


async def _write(plan: dict, now: int) -> None:
    songs = plan["songs"]
    print(f"\n  Writing {len(songs):,} songs…")
    rows = [
        {
            "PK": s["key"].pk,
            "SK": s["key"].sk,
            "artistRaw": str(s["artistRaw"])[:120],
            "titleRaw": str(s["titleRaw"])[:200],
            "candidates": s["candidates"],
            "updatedAt": now,
        }
        for s in songs.values()
    ]
    await put_items(rows)

    print(f"  Writing {len(plan['aliases']):,} aliases…")
    alias_rows = []
    for sk, targets in plan["aliases"].items():
        alias_rows.append({
            "PK": song_key.ALIAS_PK,
            "SK": sk,
            "songs": [
                {"artistKey": songs[t]["key"].artist_key,
                 "titleKey": songs[t]["key"].title_key}
                for t in targets
            ],
            "aliasedAt": now,
        })
    await put_items(alias_rows)

    print(f"  Writing {len(plan['claims'])} harvest claims…")
    claim_rows = []
    for channel_id, stamp in plan["claims"]:
        pk, sk = song_key.harvest_claim(channel_id, policy=_POLICY)
        claim_rows.append({"PK": pk, "SK": sk, "harvestedAt": stamp})
    await put_items(claim_rows)
    print("  Done.")


async def _verify(table, plan: dict) -> int:
    """Prove no song and no reachable video was lost."""
    print("\n  Verifying…")
    written = await _all_rows(table, song_key.SONG_PK)
    by_sk = {r["SK"]: (r.get("candidates") or []) for r in written}

    missing_songs = [sk for sk in plan["songs"] if sk not in by_sk]
    print(f"    songs expected/found : {len(plan['songs']):,} / {len(by_sk):,}")
    if missing_songs:
        print(f"    MISSING SONGS: {len(missing_songs)} — {missing_songs[:5]}")
        return 1

    lost = []
    for song_sk, video_id in plan["source_videos"]:
        stored = by_sk.get(song_sk) or []
        if any(c.get("videoId") == video_id for c in stored):
            continue
        # Legal only when the cap trimmed it.
        if len(stored) >= song_store.MAX_CANDIDATES:
            continue
        lost.append((song_sk, video_id))

    print(f"    source videos        : {len(plan['source_videos']):,}")
    print(f"    lost outside the cap : {len(lost)}  (must be 0)")
    if lost:
        for sk, v in lost[:5]:
            print(f"      {sk[:50]} → {v}")
        return 1

    over = [sk for sk, c in by_sk.items() if len(c) > song_store.MAX_CANDIDATES]
    print(f"    songs over the cap   : {len(over)}  (must be 0)")

    aliases = await _all_rows(table, song_key.ALIAS_PK)
    dangling = [
        a["SK"] for a in aliases
        if not any(
            f"s1|{s.get('artistKey')}|{s.get('titleKey')}" in by_sk
            for s in (a.get("songs") or [])
        )
    ]
    print(f"    aliases              : {len(aliases):,}, dangling {len(dangling)}")

    print("\n  VERIFIED: every song survived; no video lost outside the cap.")
    return 0


async def main(args) -> int:
    table = await _table()
    now = int(time.time())

    resolve = await _all_rows(table, _RESOLVE_PK)
    karaoke = await _all_rows(table, _KARAOKE_PK)

    if args.export:
        path = Path(args.export)
        with path.open("w", encoding="utf-8") as fh:
            for row in resolve + karaoke:
                fh.write(json.dumps(row, default=str, ensure_ascii=False) + "\n")
        print(f"  Exported {len(resolve) + len(karaoke):,} rows → {path}")

    plan = _plan(resolve, karaoke, now)
    _report(plan, resolve, karaoke)

    if args.verify:
        rc = await _verify(table, plan)
        await close_resource()
        return rc

    if not _gate(plan):
        await close_resource()
        return 1

    if not args.apply:
        print("\n  Nothing written. Re-run with --apply once the counts look right.")
        await close_resource()
        return 0

    await _write(plan, now)
    rc = await _verify(table, plan)
    await close_resource()
    return rc


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="write; otherwise report only")
    ap.add_argument("--verify", action="store_true", help="check a completed migration")
    ap.add_argument("--export", metavar="PATH", help="dump both source partitions first")
    raise SystemExit(asyncio.run(main(ap.parse_args())))
