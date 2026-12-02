"""Is each station pool actually ABOUT the genre it is named after?

WHY THIS IS A SEPARATE QUESTION FROM THE JUDGE
==============================================
`recording_judge` answers "is this a real recording, or a trailer / interview /
lyric reupload". It never asks "is this the genre requested", and it must not:
a station that plays only what the judge approves can still play the wrong
music entirely.

That is not hypothetical. `s1|samba||` held 44 tracks that were a Romanian pop
song, a Eurodance track, carnival livestreams, amateur rodas and a dubstep
producer called *Commodo*. Re-judging rejected **zero** of them — correctly,
because they are all genuinely songs. Only 5% were by an artist Last.fm lists
for "samba", and nothing in the product was measuring that.

WHY NOT ARTIST COUNT
====================
It actively misleads. Measured on the live index:

    s1|samba||     24 "artists" — anonymous uploaders     5% on-genre
    s1|samba|br|    7 artists  — Alcione, Cartola, …     82% on-genre

The 7-artist pool is the good one. Counting distinct channels counts uploaders,
not musicians.

HOW A POOL GETS POISONED
========================
A `/v1/home/radio` request WITHOUT `genre: true` searches the literal word
("samba", "jazz"), which returns livestreams and same-named tracks in other
languages. With the flag, seeds come from `tag_top_artists` and the results are
clean. Both known-poisoned pools were built by flag-less requests.

AND WHY A POISONED POOL CANNOT HEAL
===================================
`station_pool._merge` is a UNION, deliberately — so a thin refill can never
shrink a pool. The cost is that good refreshes accumulate BESIDE the junk
forever. The fix for a bad pool is `delete_item` plus one genre-flagged
request, which costs no YouTube quota when the seeds are already indexed.

COST
====
Zero. `tag_top_artists` is DDB-cached and every track is already stored; this
spends no YouTube quota and calls no model.

USAGE
=====
    AWS_PROFILE=techrocks .venv/bin/python scripts/audit_pool_relevance.py

Reads only. Prints pools worst-first; anything under `_SUSPECT_SHARE` is worth
looking at by eye before deciding to delete it.

IT UNDER-CREDITS, DELIBERATELY — A LOW SCORE IS A PROMPT TO LOOK, NOT A VERDICT
==============================================================================
The match is a channel-name hit or an artist name found in the title, and the
title check skips names of 4 characters or fewer ("Sade" would match
"Sadeness"). So a pool of legitimate LABEL uploads scores low while being
perfectly good. Both of these were checked by ear and are fine:

    qawwali|pk|ur   5%  — Nusrat Fateh Ali Khan, Coke Studio Pakistan
    pagode|br|     27%  — Sorriso Maroto, Ludmilla, Grupo Menos é Mais

Only `samba||` at 5% was actually bad, and reading eight of its titles settled
it in seconds. Use this to RANK where to look, never to decide.
"""

from __future__ import annotations

import asyncio
import sys

from hearqa_ai.home.discovery import identity, station_pool
from hearqa_ai.home.providers.lastfm import tag_top_artists

# Below this share of on-genre tracks, a pool is worth a human look. Calibrated
# on the live index rather than picked: healthy pools measured 75-96%
# (jazz|br 96%, samba|br 82%, qawwali|pk 75%) and the one pool confirmed bad by
# ear measured 5%. 40% sits in the empty gap between those populations.
_SUSPECT_SHARE = 40

# A pool too small to judge statistically — a handful of tracks can miss the
# tag list by chance.
_MIN_TRACKS = 8

# A tag that returns fewer artists than this cannot be an authority on what
# belongs to it. Measured: real genres return 100 ("samba", "jazz", "qawwali",
# "pagode"), while "pop hits" returns 2 and "rock classics" returns 0 — those
# are seed phrases, not genres.
_TAG_MIN_LISTED = 20


def _on_genre(artist: str, title: str, known: set[str]) -> bool:
    """Is this track by an artist the tag actually lists?

    Checks the TITLE as well as the channel, because a legitimate upload is
    often on a label or aggregator channel ("Filtr Music Brasil") while naming
    the artist in the title. Short names are excluded from the title check —
    "Sade" would match "Sadeness", and a false pass is worse here than a miss.
    """
    if identity.artist_key(artist) in known:
        return True
    lowered = title.lower()
    return any(k in lowered for k in known if len(k) > 4)


async def main() -> int:
    from hearqa_ai.shared.dynamodb import query_by_pk_with_sk_prefix

    rows = await query_by_pk_with_sk_prefix(
        station_pool._PK, f"{station_pool._POOL_VERSION}|"
    )

    results: list[tuple[int, str, int, int]] = []
    skipped: list[str] = []

    for row in rows:
        sk = str(row.get("SK") or "")
        seed = sk.split("|")[1] if "|" in sk else ""
        envelopes, rejected, _ = station_pool._decode(row)
        playable = [e for e in envelopes if e.id not in rejected]
        if len(playable) < _MIN_TRACKS:
            skipped.append(f"{sk} ({len(playable)} tracks)")
            continue

        try:
            listed = await tag_top_artists(seed, limit=100)
        except Exception:
            listed = []
        # THE TAG MUST ANSWER BEFORE IT CAN JUDGE. An ARTIST or TRACK station
        # ("guns n roses", "rem losing my religion") is not a tag at all, and a
        # made-up seed like "pop hits" returns TWO artists — scoring a pool
        # against a two-name list says nothing about the pool and buries the
        # real findings under false alarms. Both were measured: `pop hits`
        # scored 0% while holding perfectly good chart music.
        if len(listed) < _TAG_MIN_LISTED:
            skipped.append(f"{sk} ({len(listed)} tag artists)")
            continue

        known = {identity.artist_key(a) for a in listed}
        hits = sum(
            1
            for e in playable
            if _on_genre((e.subtitle or "").replace(" - Topic", ""), e.title or "", known)
        )
        results.append((round(100 * hits / len(playable)), sk, hits, len(playable)))

    results.sort()
    print(f"{len(results)} genre pools scored, {len(skipped)} skipped\n")
    print(f"  {'on-genre':>9}  {'pool':34} tracks")
    for share, sk, hits, total in results:
        flag = "  <-- SUSPECT, look at it" if share < _SUSPECT_SHARE else ""
        print(f"  {share:8}%  {sk:34} {hits}/{total}{flag}")

    # A LOW SCORE CAN BE THE TAG, NOT THE POOL — check before deleting.
    # `k pop` scored 0% because Last.fm's spaced tag returns 32 obscure acts
    # while `k-pop` returns the 100 that define the genre; the POOL was full of
    # official LE SSERAFIM MVs and perfectly fine. That is now rescued in
    # `lastfm.tag_top_artists`, but the lesson stands: look at the tracks.
    suspect = [r for r in results if r[0] < _SUSPECT_SHARE]
    print(f"\n  {len(suspect)} pool(s) below {_SUSPECT_SHARE}% on-genre")
    if suspect:
        print(
            "\n  A union cache cannot heal itself — refreshing adds good tracks\n"
            "  beside the bad ones. To fix one, delete it and rebuild:\n"
            "    delete_item(station_pool._PK, '<SK>')\n"
            "    POST /v1/home/radio {\"seed\":..., \"genre\":true}"
        )
    if skipped:
        print(f"\n  skipped: {', '.join(skipped[:8])}"
              + (" …" if len(skipped) > 8 else ""))
    return 1 if suspect else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
