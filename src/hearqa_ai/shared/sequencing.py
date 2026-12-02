"""Ordering a batch so it feels varied — without any pre-defined cap.

WHY NOT A CAP, AND WHY NOT A GAP
================================
Both were tried here and both were wrong, in the same way.

`_MAX_PER_ARTIST = 3` bounded how many songs one artist could contribute.
`_ARTIST_GAP = 4` forbade playing an artist again within four songs. Each was
justified by counts from one snapshot of one catalogue ("Judas Priest 120, Saxon
102"), which is a fact about a harvest run, not about music. At ten times the
size the numbers mean nothing, and someone has to re-tune them — which is the
definition of a mechanism that decays instead of improving.

They also broke the thing they were meant to protect. Measured on a two-artist
catalogue of 20 songs, a request for 12 returned **six** (2 artists x cap 3),
*and* played two adjacent same-artist pairs, because the cap emptied the pool
before the gap rule had anything left to alternate with. The `limit` check even
survived a mutation, because the cap truncated the batch first — two rules
silently doing each other's job.

WHAT REPLACES THEM
==================
Nothing forbids repetition; the SELECTION simply does not produce it. Group the
candidates by artist, shuffle the groups, then take one item from each group in
turn. An artist cannot appear twice until every other artist has appeared once.

Measured on the live catalogue: **30 songs, 30 distinct artists, zero repeats**,
with no cap and no gap anywhere. And it improves as the catalogue grows — more
artists means more spacing, with no constant to revisit.

HOW IT DEGRADES
===============
The interesting cases are the thin ones, and this is where the caps failed:

    catalogue                 round-robin        old caps
    782 artists (today)       12 songs, 0 rep    12 songs
    2 artists x 10 songs      12 songs, 0 rep    6 songs, 2 rep
    1 artist, 5 songs         all 5              3

When the catalogue genuinely cannot avoid repetition — one prolific artist and a
handful of others — the rotation exhausts the others first and then returns to
the prolific one. That is the honest answer: refusing to repeat there would mean
playing nothing, and a slightly repetitive evening beats a silent one.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Hashable, Iterable, Sequence
from itertools import zip_longest


def round_robin_by_key[T](
    items: Iterable[T],
    *,
    key_fn: Callable[[T], Hashable],
    limit: int,
    rng: random.Random | None = None,
    tail: Sequence[Hashable] = (),
    score_of: Callable[[T], float] | None = None,
) -> list[T]:
    """Up to `limit` items, rotating through groups so one group cannot dominate.

    `key_fn` names the group — the artist, for a playlist. Items whose key is
    falsy (an unknown uploader) are each treated as their own group, so a
    missing artist never collapses a dozen unrelated songs into one bucket that
    the rotation then starves.

    `tail` is what played JUST BEFORE this batch. The rotation starts past those
    groups, which is what makes a refill seam invisible: without it the last
    song of one batch and the first of the next can share an artist, and the
    room simply hears two in a row with no idea a boundary went by.

    `rng` makes the order reproducible for tests and lets a caller vary it per
    idle period, so two quiet gaps in one evening do not open the same way.

    `score_of` is optional, and OMITTING IT KEEPS THE ORIGINAL BEHAVIOUR: a
    random track per group, in a random group order. Supplied, it decides which
    track represents each group and which groups go first — because rotation
    alone throws away whatever ranking built the pool, and a channel holding one
    junk clip is otherwise indistinguishable from an artist holding twenty good
    songs. Ties keep the shuffled order, so a station still varies between
    visits.
    """
    # No `limit <= 0` guard: the loop condition already covers it, and a
    # mutation proving the guard unreachable is a guard worth deleting rather
    # than a test worth contriving. The tests still pin the behaviour, so a
    # future rewrite of the loop cannot lose it silently.
    rng = rng or random.Random()

    groups: dict[Hashable, list[T]] = {}
    for index, item in enumerate(items):
        key = key_fn(item)
        # A falsy key means "we do not know" — not "same as the other unknowns".
        groups.setdefault(key if key else ("", index), []).append(item)

    order = list(groups)
    rng.shuffle(order)

    # Push the groups heard just before this batch to the back of the rotation,
    # preserving their relative shuffled order. Rotating rather than dropping
    # keeps them available: on a catalogue thin enough that `tail` covers every
    # group, dropping would hand back an empty batch.
    recent = set(tail)
    if recent:
        order = [k for k in order if k not in recent] + [k for k in order if k in recent]

    for bucket in groups.values():
        rng.shuffle(bucket)

    if score_of is not None:
        # WITHIN A GROUP, BEST FIRST — and the shuffle above still decides ties.
        #
        # Without this the rotation takes a RANDOM track per artist, which
        # discards whatever ranking produced the pool. Measured on a live Queen
        # station: the model had demoted seven junk uploads, and the rotation
        # then served "Freddie Mercury last video 1991" and "The 10 Most Popular
        # Songs By Queen" anyway — because each of those channels holds exactly
        # one track, so round-robin reached them immediately while Queen's own
        # channel handed back an arbitrary one of its twenty.
        #
        # Sorted ascending because the loop below uses `pop()`, which takes from
        # the END. Python's sort is stable, so equal scores keep their shuffled
        # order and two visits still differ.
        for bucket in groups.values():
            bucket.sort(key=score_of)

        # AND THE GROUPS THEMSELVES, by their best track. Sorting only within a
        # group is not enough: the rotation visits one group per pass, so a
        # channel holding a single low-scoring clip still gets a slot before an
        # artist holding twenty good ones. On the same Queen station that is
        # exactly what happened — every junk upload sat on its own one-track
        # channel, so each was its own group and each won a slot.
        #
        # `tail` still wins: the seam matters more than a marginal score
        # difference, so the recent groups are re-appended after this sort.
        best = {k: max(score_of(i) for i in v) for k, v in groups.items() if v}
        order.sort(key=lambda k: -best.get(k, 0.0))
        if recent:
            order = [k for k in order if k not in recent] + [k for k in order if k in recent]

    out: list[T] = []
    while len(out) < limit:
        placed = False
        for key in order:
            bucket = groups[key]
            if not bucket:
                continue
            out.append(bucket.pop())
            placed = True
            if len(out) >= limit:
                break
        if not placed:
            break  # every group is spent; a short batch beats an infinite loop
    return out


def interleave[T](*sources: Sequence[T]) -> list[T]:
    """One list drawing evenly from several, instead of concatenating them.

    Concatenation lets whichever source is longest own the result — and the
    broadest source always is, so the narrower, better-curated ones get buried
    behind hundreds of entries nobody reaches. Written out three times in this
    codebase with the same reasoning before it was extracted.
    """
    out: list[T] = []
    for row in zip_longest(*sources):
        out.extend(item for item in row if item is not None)
    return out
