"""Per-recording lyric sync offsets, shared across every party.

THE PROBLEM THIS SOLVES
=======================
Lyric timing is chosen by consensus among LRCLIB's versions, which settles on
the STUDIO recording — and a guest can queue a live cut. Measured on
production: asking for the 335s live Thunderstruck returns *identical* timing
to the 293s studio version. A live take has a longer intro, so the words fire
early and stay wrong for the whole song.

The manual nudge exists for exactly this (quarter-second steps, the smallest
drift a singer notices). But it was stored in the TV's `localStorage`, so a
correction helped that ONE television and nobody else — the next party, on the
next TV, re-discovered the same drift and fixed it again by hand.

WHY THIS IS A CROSS-USER FACT
=============================
An offset is a property of the RECORDING, not of a room or a night. If a
particular upload's audio starts 4.5s later than its lyric set says, that is
true for everyone who ever plays it. Storing it centrally is the same trade
`resolution_store` documents: spend a fraction of a DynamoDB cent to avoid
re-deriving a stable fact.

    PK = HOME#SYNCOFF   SK = <videoId>
        → { offsetCentis, votes, updatedAt }

Stored as centiseconds because DynamoDB rejects Python floats — a detail that
would otherwise fail every write in production while looking correct in review.

NO TTL, for the same reason the resolution index has none: a recording's timing
does not change on a clock. It changes when we learn better, which is what the
vote count is for.

WHY AN AVERAGE, AND WHY IT IS BOUNDED
=====================================
One room's correction is evidence, not truth — someone may nudge while dancing,
or fix a drift that was really their own TV buffering. So corrections are
AVERAGED across rooms, which converges on the real offset and dilutes a single
bad one. And the value is clamped: a lyric set legitimately off by more than
half a minute is the wrong lyric set, not a nudge-able one, and applying a
120-second "offset" would be far worse than applying none.
"""

from __future__ import annotations

import time

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

_PK = "HOME#SYNCOFF"

# Beyond this, the problem is the LYRIC SET, not the alignment. A correction of
# a minute means consensus picked timing for a different recording entirely,
# and shifting by that much would turn a slightly-wrong stage into a nonsense
# one. Half a minute comfortably covers a long live intro (the real case this
# exists for) without admitting that.
_MAX_ABS_OFFSET_SECONDS = 30.0

# Corrections converge, so a room's vote counts less as evidence accumulates.
# Capped so a long-popular recording does not become unfixable: after 20 votes
# a genuinely wrong stored value can still be moved by sustained disagreement.
_MAX_VOTES = 20

# How far a SINGLE report may move an already-established value. A quarter
# second is exactly one nudge press — the smallest correction the UI can make,
# and the smallest drift a singer notices — so honest use is never blocked
# while one bad report is trivially reversible.
_MAX_STEP_SECONDS = 0.25


def _clamp(seconds: float) -> float:
    return max(-_MAX_ABS_OFFSET_SECONDS, min(_MAX_ABS_OFFSET_SECONDS, seconds))


async def get_offset(video_id: str) -> float:
    """The learned offset for a recording, or 0.0.

    Never raises: a storage failure means "no correction known", which is
    exactly today's behaviour and strictly better than failing a stage.
    """
    if not video_id:
        return 0.0
    try:
        row = await get_item(_PK, video_id)
    except Exception as exc:
        log.warning("sync_offset_read_failed", error=str(exc))
        return 0.0
    if not row:
        return 0.0
    try:
        return _clamp(int(row.get("offsetCentis") or 0) / 100)
    except (TypeError, ValueError):
        return 0.0


async def record_offset(video_id: str, offset_seconds: float) -> float:
    """Fold one room's correction into the running average. Returns the result.

    Best-effort: a failed write only means the next party re-learns it, so this
    must never block a song.
    """
    if not video_id:
        return 0.0
    proposed = _clamp(float(offset_seconds or 0.0))

    try:
        row = await get_item(_PK, video_id)
    except Exception as exc:
        log.warning("sync_offset_read_failed", error=str(exc))
        row = None

    if row:
        try:
            current = int(row.get("offsetCentis") or 0) / 100
            votes = min(int(row.get("votes") or 1), _MAX_VOTES)
        except (TypeError, ValueError):
            current, votes = 0.0, 0
        # Running mean, with a HARD CAP on how far one report can move the
        # result. The plain mean was not enough: measured, ten votes at -4.0s
        # followed by a single +30s outlier landed at -0.91s — a 3.09s swing
        # from one tap, when the whole product bar is that 1 second is already
        # intolerable.
        #
        # The cap makes a single bad actor cost at most a quarter second, which
        # is one nudge press and immediately correctable by the next singer,
        # while honest agreement still converges: repeated reports in the same
        # direction move it a step at a time.
        mean = (current * votes + proposed) / (votes + 1)
        step = max(-_MAX_STEP_SECONDS, min(_MAX_STEP_SECONDS, mean - current))
        blended = _clamp(current + step)
        votes = min(votes + 1, _MAX_VOTES)
    else:
        blended, votes = proposed, 1

    try:
        await put_item(
            _PK,
            video_id,
            {
                # DynamoDB rejects Python floats outright, so this is stored
                # as CENTISECONDS (an int). Hundredths are finer than the
                # quarter-second the UI can express, so nothing is lost, and
                # `int(round(x * 100)) / 100` would still be a float — the
                # division is what reintroduces the type the store refuses.
                "offsetCentis": int(round(blended * 100)),
                "votes": votes,
                "updatedAt": int(time.time()),
            },
        )
        log.info("sync_offset_recorded", video=video_id[:24], offset=blended, votes=votes)
    except Exception as exc:
        log.warning("sync_offset_write_failed", error=str(exc))
    return blended

__all__ = ["get_offset", "record_offset"]
