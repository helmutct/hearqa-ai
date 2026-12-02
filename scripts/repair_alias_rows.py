"""Rewrite alias rows that widened before the write-back was fixed.

WHY THESE CANNOT HEAL THEMSELVES
================================
`remember_alias` MERGES and never removes — deliberately, because a blind `SET`
once destroyed a good 8-song "creep" menu when music's single answer overwrote
karaoke's list. The cost is that a row which accumulated junk keeps it forever.

Karaoke used to register EVERY row a menu displayed as an alias for the query:

    search "bohemian rhapsody" -> ranker returns a 12-item MENU
                               -> all 12 written as aliases
                               -> next search reads wider, writes wider still

Measured on the live index before the fix: `bohemian rhapsody` resolved to
eight keys including two flashmobs, a choir arrangement, a lyrics channel and
Queen's "Don't Stop Me Now"; **169 of 938 rows had saturated at
`MAX_CANDIDATES`**, so they could never improve again.

`party/router.py` now registers only songs that ANSWER the query, so no new row
is poisoned. This repairs the ones already stored.

WHAT IT REMOVES
===============
Exactly what the read path now filters out, using the SAME measure
(`relevance_of` against `_WRONG_SONG_CEILING`) so the stored data and the live
gate cannot disagree. A key stays if it is the song asked for; "Don't Stop Me
Now" under "bohemian rhapsody" goes.

An ARTIST query keeps everything — the artist IS the ask, which is why "queen"
and "raul seixas" were never broken and must not be touched.

SAFE BY CONSTRUCTION
====================
- Never empties a row. If nothing survives, it is left exactly as it is.
- Never deletes a SONG row, only the pointer list. Every candidate stays
  reachable by its own key, and a dropped pointer is re-added by the next
  search that genuinely answers with it.
- `--dry-run` writes nothing. Run it first and read the list.

COST
====
Zero. No YouTube quota, no model calls — `relevance_of` is pure text.
"""

from __future__ import annotations

import argparse
import asyncio
import string
import sys

from hearqa_ai.home.discovery import relevance, song_key
from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
from hearqa_ai.shared.dynamodb import query_by_pk_with_sk_prefix, update_item

_YT = ProviderRef(id="youtube", label="YouTube")


def _answers(query: str, artist_key: str, title_key: str) -> bool:
    """Is this song what the query asked for? The read path's own measure."""
    envelope = MediaEnvelope(
        id=title_key[:16] or "x", kind="music", adapter="youtube",
        title=title_key, subtitle=artist_key, src=title_key[:16] or "x",
        provider=_YT,
    )
    return relevance.relevance_of(query, envelope).score > relevance._WRONG_SONG_CEILING


async def _rows() -> list[dict]:
    # DynamoDB rejects an empty string as a key value, so the partition is
    # swept by first character rather than by a bare prefix.
    out: list[dict] = []
    for char in string.ascii_lowercase + string.digits:
        out += await query_by_pk_with_sk_prefix(song_key.ALIAS_PK, char)
    return out


async def main(dry_run: bool) -> int:
    rows = await _rows()
    print(f"{len(rows)} alias rows\n")

    changed = 0
    dropped_total = 0
    for row in rows:
        sk = str(row.get("SK") or "")
        # The stored key carries a version prefix ("a1|bohemian rhapsody").
        query = sk.split("|", 1)[1] if "|" in sk else sk
        songs = row.get("songs") or []
        if len(songs) < 2 or len(query) < 4:
            continue

        keep = [
            s for s in songs
            if _answers(query, str(s.get("artistKey") or ""), str(s.get("titleKey") or ""))
        ]
        # NEVER EMPTY A ROW. Same prefer-don't-empty rule as the search path:
        # a pointer to something is better than a pointer to nothing, and an
        # empty row would re-pay a full search forever.
        if not keep or len(keep) == len(songs):
            continue

        changed += 1
        dropped_total += len(songs) - len(keep)
        print(f"  {query[:44]:46} {len(songs)} -> {len(keep)}")
        for s in songs:
            if s not in keep:
                print(f"      - {str(s.get('artistKey'))[:20]:22} | {str(s.get('titleKey'))[:40]}")

        if dry_run:
            continue
        try:
            await update_item(
                song_key.ALIAS_PK, sk,
                update_expression="SET songs = :s",
                expression_attribute_values={":s": keep},
            )
        except Exception as exc:  # one bad write must not stop the sweep
            print(f"      WRITE FAILED: {type(exc).__name__}: {exc}")

    print(
        f"\n{'DRY RUN — nothing written' if dry_run else 'written'}: "
        f"{changed} rows repaired, {dropped_total} off-topic pointers dropped"
    )
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print, write nothing")
    args = ap.parse_args()
    sys.exit(asyncio.run(main(args.dry_run)))
