"""Attribute the songs whose stored "artist" is a company.

THE BUG, seen in a real queue on a phone:

    O Dia em que a Terra Parou — Warner Music Brasil

`artistRaw` is the YouTube `channelTitle`, and for anything uploaded by a
label, aggregator or broadcaster that is a company rather than the performer.
`display.with_resolved_artist` already fixes this ON THE WAY OUT — but only on
the live play path, and only when the attribution is ALREADY cached. Measured
against the live table: 148 of 4,810 stored songs (3.1%) still read as a
company after `strip_channel_branding`, and `cached_canonical_artist` could
answer for just 14 of them (9%). The other 134 have no attribution stored at
all, so no read-only fix can ever reach them.

This is what fills that gap: attribute each one ONCE and remember it, after
which every surface that reads the cache — play, radio, for-you, artist, cold
rail — gets the right name for free.

WHY A SWEEP AND NOT A ONE-OFF MIGRATION
=======================================
A migration fixes today's 148 rows and nothing else; the harvester keeps
storing label uploads, because a label channel is a perfectly good SOURCE of a
song — it is only a bad ANSWER to "who performs this". A sweep that runs
alongside the refresh keeps the number near zero as the index grows.

WHY NOT REWRITE `artistRaw`
===========================
`identity.artist_key` groups on the REAL channel, and `_spaced` rotates by it
to stop one artist filling a station. Rewriting the stored channel name would
merge rows that the rotation depends on being distinct — the duplicate-artist
bug it exists to prevent. So this writes ONLY to the attribution cache, which
is the thing display already reads. Provider truth stays untouched, exactly as
`display.py` documents.

WHY THE TITLE PREFIX IS STILL NOT USED
======================================
Every one of the 148 has the artist sitting in its title, which makes "just
take the prefix" look obvious. It was MEASURED and rejected: across 6,574
candidates the prefix matches the known artist under 16% of the time, and the
failures are ordinary — "SENSAÇÃO DE PODER - MC LEOZIN" is Title-Artist, and
"Perfect - Ed Sheeran" is a 2CELLOS cover credited to the composer. Wrong more
often than the channel name it would replace.

COST. `canonical_artist` is a Last.fm call — a provider with NO daily cap —
plus a model fallback when Last.fm has nothing. It never touches
`search.list`, the 100-calls/day bucket that is the binding constraint on the
whole product.
"""

from __future__ import annotations

import re
from typing import Any

from hearqa_ai.home.discovery import identity, song_store
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Bounded so one run stays far inside the Lambda's window, and so a bad day at
# Last.fm costs a slice rather than the whole index.
MAX_ROWS_PER_RUN = 40

# What still reads as a COMPANY after `strip_channel_branding` has done its
# work. Deliberately narrow: it fires only on words that name an organisation.
#
# "- Topic" is NOT here and must not be. Those are YouTube's auto-generated
# artist channels, where the prefix IS the performer ("AC/DC - Topic"), and
# `strip_channel_branding` already resolves them correctly. Including them
# would send 659 rows for attribution that are not broken — the difference
# between 807 regex matches and the 148 that are genuinely wrong.
_COMPANY_RX = re.compile(
    r"(?i)(records|recordings|entertainment|\bmusic\b|\blabel\b|publishing"
    r"|productions|\bmedia\b|\bgroup\b|\bltda\b|\binc\b)"
)


def reads_as_company(artist_raw: str) -> bool:
    """Would a listener see an organisation where the performer should be?

    Asked of what is DISPLAYED, not of the raw channel — `strip_channel_branding`
    runs first, so "AC/DC - Topic" and "Queen Official" are already resolved and
    must not be re-attributed.
    """
    shown = identity.strip_channel_branding(artist_raw or "").strip()
    if not shown:
        return False
    return bool(_COMPANY_RX.search(shown))


async def find_misattributed() -> list[dict[str, Any]]:
    """Stored songs displaying a company, that the cache cannot already fix."""
    from hearqa_ai.home.providers.lastfm import cached_canonical_artist

    out: list[dict[str, Any]] = []
    for row in await song_store.iter_raw_names():
        if not reads_as_company(str(row.get("artistRaw") or "")):
            continue
        title = str(row.get("titleRaw") or "").strip()
        if not title:
            continue
        # Already answerable for free — display fixes it on the way out, so
        # spending a provider call here would buy nothing.
        if await cached_canonical_artist(title):
            continue
        out.append(row)
    return out


async def repair_row(row: dict[str, Any]) -> bool:
    """Attribute one row. True when an artist was found and remembered.

    `canonical_artist` writes through to the attribution cache itself, so there
    is no second write here — and no chance of the two disagreeing.
    """
    from hearqa_ai.home.providers.lastfm import canonical_artist

    title = str(row.get("titleRaw") or "").strip()
    if not title:
        return False
    resolved = await canonical_artist(title)
    if not resolved:
        # NOT AN ERROR, and deliberately not written as a negative. A title
        # Last.fm does not know today may be known next month, and the row is
        # no worse than before — it keeps showing the channel name.
        return False
    log.info("attribution_repaired", title=title[:80], artist=resolved)
    return True


async def run_sweep() -> dict[str, int]:
    """Attribute what reads as a company, bounded. Safe to run repeatedly."""
    rows = await find_misattributed()
    if not rows:
        log.info("attribution_sweep_clean")
        return {"misattributed": 0, "repaired": 0, "unresolved": 0}

    repaired = unresolved = 0
    for row in rows[:MAX_ROWS_PER_RUN]:
        try:
            if await repair_row(row):
                repaired += 1
            else:
                unresolved += 1
        except Exception as exc:  # pragma: no cover — one bad row must not stop the sweep
            unresolved += 1
            log.warning("attribution_repair_failed", sk=row.get("SK"), error=str(exc))

    result = {"misattributed": len(rows), "repaired": repaired, "unresolved": unresolved}
    log.info("attribution_sweep_done", **result)
    return result


__all__ = ["find_misattributed", "reads_as_company", "repair_row", "run_sweep"]
