"""Would a room actually sing this? — scored once, stored, and read for free.

WHY A SCORE AND NOT A FILTER
===========================
The catalogue holds 1,315 playable songs across 790 artists, and they are not
equally worth playing to a quiet room. Reading every menu entry rather than only
each row's winner nearly doubles the reach, but the deeper entries are search's
ALTERNATIVES — the "not this one?" list — so they skew toward covers, lyric
reuploads and orchestral renditions. Measured on a live batch: an 8-bit remix,
a Rockin'1000 stadium cover, and Sheryl Crow's "Sweet Child O' Mine".

A filter would have to answer yes or no per song, which forces a threshold, and
a threshold is the pre-defined cap this codebase has already been burned by. A
SCORE ranks instead: the best available songs rise, and nothing is deleted, so
a thin catalogue still plays rather than going silent.

THE THREE SIGNALS, AND WHY THEY SCALE
=====================================
Everything here has to keep working when the catalogue is ten times larger and
full of music nobody on this team recognises. That rules out anything anchored
to today's inventory. What survives:

  1. MENU POSITION — structural, language-free. Position 0 is the ranked winner
     of a search somebody paid 101 YouTube units for. Singability decays
     monotonically with depth on the live index: 90% at position 0, 28% at
     position 7. The ranker already did work; this reuses it.

  2. GUEST-TYPED DEMAND — a `q|` row means a person actually typed that title.
     680 of 1,179 rows carry it. No language assumption, and it GROWS with real
     usage, which is what "use the pre-warmed data wisely" has to mean.

  3. LAST.FM RANK WITHIN THE ARTIST — an artist's own top-tracks order, by
     their own playcounts. Culture-proof by construction: it puts "Infiel" top
     for Marília Mendonça (12 global listeners) exactly as it puts "Creep" top
     for Radiohead. Cached seven days per ARTIST, so cost scales with artist
     count rather than song count. An unranked artist is NOT penalised — that
     would ossify the catalogue against anyone new.

WHERE THE MODEL COMES IN
========================
Only where the deterministic signals are silent, following `verify.py`'s rule:
rules decide when confident, the model decides when they are not. It answers
one question the signals cannot — "is this the artist's own recording, or a
cover, remix, lyric card or tutorial?" — which is semantic, and which a keyword
list provably cannot generalise: the previous regex flagged 470 of 4,561
entries while MISSING 217 lyric cards in Korean, Russian and bare "(Lyrics)"
form.

Scored ONCE at write time and stored, so an idle gap costs nothing and the
whole catalogue costs about two cents. Cost tracks newly discovered songs, not
playback.
"""

from __future__ import annotations

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import recording_judge, track_quality

log = get_logger(__name__)

# The weights. They express an ORDERING, not a tuned surface: a song the
# ranker put first, that a guest asked for by name, that the artist is known
# for, should outrank one that is none of those. Deliberately coarse, because
# anything finer would be fitting to a catalogue that is about to change size.
_POSITION_WEIGHT = 0.4
_DEMAND_WEIGHT = 0.3
_FAME_WEIGHT = 0.3

# What the model's verdict costs a song. Large enough to sink a cover below an
# original, small enough that a wrong verdict on the only recording of a song
# does not remove it from a thin catalogue — the score ranks, it never deletes.
_NOT_THE_RECORD_PENALTY = 0.5

# POSITION AND FAME MOVED TO `shared/track_quality.py`, same reasoning as
# `recording_judge` below and the same shape: re-exported rather than moved
# silently, because `jukebox.py` and its tests call them through this module
# and one name for one question is the whole point.
#
# They were byte-identical copies of one question — "how far down the ranked
# list is this" and "where does this sit among the artist's own top tracks" —
# and the copies had DRIFTED, with a measured consequence:
#
#   `MISSING_FROM_TABLE` (-1) means the artist HAS a table and this track is
#   absent: a deep cut. This module's `fame_score` did not know that constant
#   existed, so `rank <= 0` caught the -1 and returned **1.0** — the top of
#   the scale. A track the artist's own table does not list scored as their
#   most famous.
#
#   Latent rather than live, because `jukebox.py:477` passes `dict.get`'s
#   `None` rather than -1. That is the definition of fragile: correct only
#   while no caller does the correct thing.
#
# The ranked floor came along with it — `track_quality` clamps a deep rank
# just above `MISSING` so being KNOWN never scores worse than being unknown,
# which this copy also lacked.
position_score = track_quality.position_score


def demand_score(*, guest_typed: bool) -> float:
    """Did a person actually ask for this title?

    A `q|` row is the guest-typed alias — someone searched those words. This is
    the signal that improves as the product is used, and the reason a curated
    list of 311 hand-written titles could be deleted: demand is measured, not
    guessed, and it works in any language.
    """
    return 1.0 if guest_typed else 0.0


fame_score = track_quality.fame_score


def combine(
    *, position: float, demand: float, fame: float, is_the_record: bool
) -> float:
    """One number in [0, 1]. Higher means more likely to fill a room."""
    base = (
        _POSITION_WEIGHT * position
        + _DEMAND_WEIGHT * demand
        + _FAME_WEIGHT * fame
    )
    if not is_the_record:
        base -= _NOT_THE_RECORD_PENALTY
    return max(0.0, min(1.0, base))


# THE RECORDING JUDGE MOVED TO `shared/recording_judge.py`.
#
# "Is this the artist's own recording?" is not a karaoke question — a radio
# station, a For-You rail and an artist page all need the same answer, and
# `home/radio.py` could not reach it here without importing `party`, which
# reverses the dependency every other module in this package follows.
#
# Re-exported rather than moved silently: `jukebox.py` and its tests call
# `singalong.not_the_record_indexes`, and one name for one question is the
# whole point of the move.
not_the_record_indexes = recording_judge.not_the_record_indexes
