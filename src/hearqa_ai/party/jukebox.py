"""Songs for a room that has gone quiet.

WHAT THIS IS FOR
================
When the queue empties, the television shows a join code and the room goes
silent. That silence is where a party dies: nobody is singing, so nobody is
reminded that they could. This builds the pool the TV plays through during those
gaps — well-known songs, loud enough to pull someone toward the microphone, and
abandoned the moment anybody actually queues something.

It is NOT a recommender. `for_you` answers "what would THIS guest like", which is
personal and narrow on purpose. A jukebox playing to a room has the opposite job:
it must not settle into one person's taste, or one artist, because half the point
is somebody hearing a song they had forgotten they love.

WHY "FAMOUS" IS NEVER AN ABSOLUTE NUMBER
========================================
Measured on the live Last.fm API: Bohemian Rhapsody has 2,286,030 listeners,
"Ai Se Eu Te Pego" — a worldwide hit — has 24,073, and Marília Mendonça's
"Infiel" has TWELVE. A global popularity floor does not select for fame; it
selects for Anglo-American listening habits, and it would delete Brazilian music
from a product whose primary market is Brazil.

`providers/lastfm.py` already records three such thresholds tested and rejected
for this exact reason. So nothing here compares a listener count to a constant.
Fame is inherited instead:

  * the CURATED list is hand-reviewed party standards;
  * the BANKED catalogue only contains songs a real search surfaced and a real
    ranker chose, with lyrics attached;
  * `for_you` inherits Last.fm's per-artist top-tracks ordering, which ranks an
    artist's songs by their OWN playcounts and is therefore culture-proof.

THE MIX
=======
Three sources, interleaved so none dominates:

  1. near what the room already sang  — `for_you`, the "they liked that" signal
  2. the banked catalogue, ranked by `singalongScore`

Interleaved rather than concatenated, the same way `for_you._from_lastfm` blends
its own sources: whichever list is longest would otherwise own the whole evening.

A hand-written list of 311 "party standards" used to be a third source, loaded
at RUNTIME from `scripts/` via importlib. It is deleted — it was a fact about
what one person could type, it needed maintaining, and it could not cover a
catalogue that grows in languages nobody here reads. `singalong.py` scores from
signals that improve as the catalogue grows instead.

Costs no YouTube quota. Every candidate must already be banked in `song_store`,
which is what makes an "infinite" playlist affordable at all.
"""

from __future__ import annotations

import asyncio
import random

from hearqa_ai.home.discovery import identity
from hearqa_ai.logging_config import get_logger
from hearqa_ai.home.discovery import song_store
from hearqa_ai.party import singalong
from hearqa_ai.shared import recording_judge, track_quality
from hearqa_ai.shared.sequencing import interleave, round_robin_by_key

log = get_logger(__name__)

# A ONE-ENTRY ROW IS FINE HERE, and copying `/search`'s rule was a strategic
# mistake that cost half the catalogue.
#
# Search refuses a single-entry row because a GUEST needs choices: handing
# someone one forced version of the song they asked for is what its own comment
# calls "the search looks broken". `for_you` inherits that for the same reason
# — it offers a rail the guest picks from.
#
# The jukebox does not offer, it PLAYS. One good version is the entire
# requirement, and there is no one to disappoint with a short menu. Measured:
# the 2-entry floor was refusing 367 distinct titles that are singable and
# playable — 44% of what the catalogue holds — which is the opposite of the
# "cover the catalogue well for real discovery" this feature exists for.
_MIN_MENU = 1

# How many songs to hand the TV per batch. Comfortably more than one idle gap
# needs, so a batch is fetched once and drained rather than re-fetched between
# songs.
_BATCH = 30

# How far to look for the room's own taste. More seeds narrows the result toward
# whatever was sung most, which is the opposite of what a room wants.
# Below this many songs an artist needs no fame ranking: the rotation plays
# nearly their whole catalogue anyway, so there is no deep cut to demote and no
# reason to spend a lookup. Measured on the live index — 1,834 artists, of
# which 182 exceed this.
_FAME_MIN_SONGS = 3

# How deep into an artist's top tracks a room still recognises a song.
#
# A PRODUCT CEILING, NOT A FETCH LIMIT — and the distinction is why this one
# stays 20 while `radio.py`'s three fame tables moved to the full cached width.
# There, cutting at 20 silently marked ranks 20-29 ABSENT, so a genuine rank-22
# track scored as a rehearsal take. Here, falling outside the top 20 is the
# answer: `by_title.get(fold)` returns None, `fame_score(None)` is NEUTRAL, and
# a song a room would not recognise correctly stops claiming to be a hit.
#
# Widening this to 30 would turn "the room does not know it" into "the room
# knows it, faintly" — a different product, not a bug fix.
_FAME_DEPTH = 20

_MAX_SEEDS = 3

# How many candidates to have the model judge, as a multiple of the batch size.
# One call covers them all, so this is about giving the artist-rotation good
# choices rather than about cost: too small and the rotation reaches unjudged
# covers, too large and the prompt grows past what one call handles well.
_JUDGE_MULTIPLE = 3

# NO PER-ARTIST CAP AND NO SPACING GAP — read `shared/sequencing.py` before
# reintroducing either.
#
# `_MAX_PER_ARTIST = 3` and `_ARTIST_GAP = 4` both lived here. Each was
# justified by counts from one snapshot of one catalogue ("Judas Priest 120,
# Saxon 102"), which is a fact about a harvest run rather than about music, and
# each would need re-tuning at every order of magnitude.
#
# They also broke what they were meant to protect. Measured on a two-artist
# catalogue of 20 songs, a request for 12 returned SIX (2 artists x cap 3) and
# still played two adjacent same-artist pairs, because the cap emptied the pool
# before the gap rule had anything left to alternate with.
#
# Variety now comes from the SELECTION instead: `round_robin_by_key` rotates
# through artists, so repetition is improbable by construction rather than
# forbidden by a constant — and it improves as the catalogue grows.

# WHY THE DISPLAYED ARTIST IS THE UPLOADER, AND STAYS THAT WAY
#
# A banked `artist` is a YouTube channel by construction, so it is routinely
# not the act: "JYP Hello! Project" for Wonder Girls, "Release" for a Zezé Di
# Camargo & Luciano song. Rewriting the label from `lastfm.canonical_artist`
# was implemented, tested and REVERTED — measured on the live catalogue, it
# fixed three credits and broke two that were already right:
#
#     Aguas De Marco               Antonio Carlos Jobim -> Belchior      WRONG
#     Dois Corações e uma História Zezé Di Camargo      -> Bruno e Marrone WRONG
#
# The cause is structural, not a tuning problem: `canonical_artist` resolves a
# TITLE, and a widely-recorded title has many performers, so it returns *a*
# performer rather than *this* one. `performs_track` cannot corroborate it —
# measured True for both Jobim and Belchior on "Aguas De Marco", and True for
# Sting on "A Thousand Years", which he did not record.
#
# The uploader name is imperfect but it came from the video that will actually
# play. Trading right credits for wrong ones is not an improvement. Do not
# reintroduce a title-keyed relabel without a signal that identifies the
# RECORDING; the same reasoning already rejected `canonical_artist` as a hard
# gate elsewhere in this codebase.


# A song, not a set.
#
# 480s was arbitrary and it cost a real song: "Stairway to Heaven" runs 482s,
# so a two-second overshoot rejected Led Zeppelin and handed the slot to The
# O'Jays' cover instead. A cap that swaps the canonical recording for a cover
# is worse than no cap.
#
# Set from the actual spread instead. Median banked song is 3.9 min; the famous
# long ones a room genuinely sings are Stairway 8:02, November Rain 8:57 and
# Free Bird 9:07. Only 8 of 596 entries (1%) run past ten minutes, and those
# are concerts and album sides. So ten minutes is where "song" stops being a
# reasonable reading — not a tuned edge, a gap in the data.
#
# DELIBERATELY TIGHTER THAN `search.LONG_MIN_SECONDS` (900s), and they must
# not be merged. They answer different questions:
#
#   search  "is this a real song at all?"        -> 15 min, universal
#   jukebox "does this work as BACKGROUND music
#            in a room nobody is choosing for?"  -> 10 min, room-specific
#
# A 12-minute prog epic is genuinely a song and search is right to keep it; it
# is also the wrong thing to drop on a party that did not ask. One constant
# serving both would have to pick a loser.
_MAX_BACKGROUND_SECONDS = 600

# Below this a "song" is a clip, an intro or a broken entry. Also catches the
# 14 rows with NO duration at all, where the TV cannot time playback and falls
# back to a 300s guess — long enough to leave a room staring at a finished
# video.
_MIN_BACKGROUND_SECONDS = 60


def _unfit(entry: dict) -> bool:
    """True when this upload cannot work as background music.

    STRUCTURAL ONLY — a running time that is not a song's. Either absent, so
    the TV cannot time playback, or past ten minutes, which is a concert or an
    album side.

    The keyword half of this gate is gone. It asked a SEMANTIC question — "is
    this a karaoke cut, a lyric card, a guitar lesson?" — with a word list, and
    measured against the model it was a strict subset: the model caught
    everything it caught, plus "// Lyrics + Español" and a bare "(Lyrics)" it
    missed, while sparing both real records. On the full index the list flagged
    470 of 4,561 entries and MISSED 217 lyric cards in Korean, Russian and bare
    forms.

    That judgment now lives in `singalong.not_the_record_indexes`, where it
    DEMOTES rather than rejects — so on a thin catalogue the only recording of
    a song is still playable, which a hard gate could never allow.
    """
    duration = entry.get("durationSeconds") or 0
    return not (_MIN_BACKGROUND_SECONDS <= float(duration) <= _MAX_BACKGROUND_SECONDS)




# How much more listened-to the canonical performer must be before we prefer
# their recording over the one the menu ranked first.
#
# A RATIO within one title, never an absolute floor — that distinction is the
# whole reason this is safe. Absolute counts measure Anglo-American listening
# (Marília Mendonça reads 12 listeners, "Ai Se Eu Te Pego" 24k against Bohemian
# Rhapsody's 2.3M), so any global threshold deletes Brazilian music. A ratio
# compares two recordings of the SAME song and is culture-neutral by
# construction: Michel Teló beats his cover 24,073 to 809.
#
# Measured on the real covers: originals lead by 9x (I Will Survive) to 30x
# (Total Eclipse). 3x sits well below every one of those and well above the
# noise, so it is a gap rather than a tuned edge.
_ORIGINAL_LISTENER_RATIO = 3.0

# Below this a listener count is too thin to compare — a long-tail song where
# both numbers are small says nothing about which is the original.
_ORIGINAL_MIN_LISTENERS = 1_000


async def _prefer_original(title: str, entries: list[dict], chosen: dict) -> dict:
    """Swap a cover for the original when the menu ranked the cover first.

    The ranker orders by relevance and quality, neither of which knows that
    Gloria Gaynor recorded "I Will Survive" and Demi Lovato covered it. A room
    hearing the cover reads it as the machine not knowing the song.

    Only acts when the canonical performer is ALSO in this menu, so it can
    never invent a recording — it reorders what the catalogue already holds,
    exactly as `for_you._by_artist` does for the wrong-artist case.

    Never raises: a lyrics-provider hiccup leaves the menu's own choice alone.
    """
    from hearqa_ai.home.providers import lastfm

    try:
        canonical = await lastfm.canonical_artist(title)
    except Exception:
        return chosen
    if not canonical:
        return chosen

    # `title_key` ON AN ARTIST, and deliberately — this is a SUBSTRING test,
    # not an identity one. `title_key` deletes spaces, so "AC/DC" folds to
    # "acdc" and matches the channel "acdcVEVO". `artist_key` keeps them
    # ("ac dc") and would fail that containment, which is why the two are not
    # interchangeable even though both fold an artist name.
    #
    # The ROUND-ROBIN below uses `artist_key`, because that asks "are these the
    # same act?" — an equality question, where keeping the space is right.
    want = identity.title_key(canonical)
    if not want or want in identity.title_key(str(chosen.get("artist") or "")):
        return chosen  # already theirs

    # The swap must still be SINGABLE. Bonnie Tyler's "Total Eclipse" is in
    # the menu with no synced lyrics, and trading a singable cover for a
    # wordless original is the wrong trade on a karaoke stage — the room can
    # sing along to Westlife and cannot sing along to silence.
    alt = next(
        (
            e
            for e in entries
            if want in identity.title_key(str(e.get("artist") or ""))
            and e.get("singable") is not False
            and e.get("videoId")
            and not _unfit(e)
        ),
        None,
    )
    if alt is None:
        return chosen

    try:
        theirs = await lastfm.track_listeners(canonical, title)
        ours = await lastfm.track_listeners(
            str(chosen.get("artist") or "").replace(" - Topic", ""), title
        )
    except Exception:
        return chosen

    if theirs >= _ORIGINAL_MIN_LISTENERS and theirs > ours * _ORIGINAL_LISTENER_RATIO:
        return alt
    return chosen


async def promote_original(title: str, menu: list[dict]) -> list[dict]:
    """Move the canonical performer's recording to the front of a menu.

    Shared with `/v1/party/search`, because a cached menu is a permanent
    snapshot of one ranking decision and the ranker does not know who recorded
    a song first — "ai se eu te pego" led with Jairos rather than Michel Teló.

    REORDERS ONLY. Every version the menu held is still there, in the same
    relative order behind the promoted one, so a guest browsing versions loses
    nothing and a guest who just taps the first result gets the record they
    meant.
    """
    if len(menu) < 2:
        return menu
    chosen = await _prefer_original(title, menu, menu[0])
    if chosen is menu[0]:
        return menu
    return [chosen] + [e for e in menu if e is not chosen]


async def _banked() -> list[tuple[str, dict, list[dict]]]:
    """Every playable song, as (title_key, chosen_entry, whole_menu).

    The whole menu comes too, because `_prefer_original` needs the alternatives
    to swap a cover for the original — it can only reorder what the catalogue
    already holds, never invent a recording.

    Reads the whole index. That is affordable because the index is small (~1,150
    rows) and this runs once per idle gap, not per song — and it is the only way
    to offer discovery beyond a handful of seeds.
    """
    from hearqa_ai.shared.dynamodb import query_by_pk_with_sk_prefix

    try:
        # The store enumerates itself. This used to reach for `menu_store._PK`
        # and `_MENU_VERSION` — private names from another package — because
        # no public way to list the catalogue existed.
        rows = await song_store.iter_all()
    except Exception as exc:
        log.warning("jukebox_catalogue_read_failed", error=str(exc)[:120])
        return []

    # ONE ROW PER SONG, so the de-duplication this used to need is gone.
    #
    # The old index held a title under several keys — `q|<title>` (what a guest
    # who typed it received) plus one row per resolved artist — so 154 of 461
    # titles had more than one artist row and a COVER could enter the pool as
    # if it were the original (YUNGBLUD's "Zombie", The O'Jays' "Stairway To
    # Heaven"). The fix then was to prefer the guest-typed row.
    #
    # There is now exactly one row per song, and the phrasings live in their
    # own alias partition, so there is no second row to prefer over. The
    # `preferred` map and the `guest_typed` skip are deleted rather than
    # ported — they solved a shape that no longer exists.

    # THE ROW'S TOP CANDIDATE, NOT EVERY ONE — measured, after trying the
    # opposite.
    #
    # Reading every candidate looked like free catalogue: 726 became 1,999 at
    # zero quota cost. It made the product WORSE, because the deeper ones are
    # search's ALTERNATIVES — the versions a guest was offered and did not
    # pick. A/B on the live catalogue, same seed, same scoring, same model:
    #
    #   every entry : Xuxa children's song, a Zumba fitness routine, "DANCING
    #                 QUEEN | Zumba", dance covers, live bootlegs
    #   position 0  : Backstreet Boys, Céline Dion, Sweet Caroline, Mariah
    #                 Carey, Alcione, Marília Mendonça, Ivete Sangalo, BTS
    #
    # Volume was never the constraint — 973 songs is ~57 hours.
    out: list[tuple[str, dict, list[dict]]] = []
    for row in rows:
        menu = [c for c in row.get("candidates") or [] if isinstance(c, dict)]
        if len(menu) < _MIN_MENU:
            continue
        title_key = str(row.get("titleKey") or "")

        for index, entry in enumerate(menu[:1]):
            # A karaoke stage with no words has failed at its only job, so
            # this requires PROVEN words — not merely the absence of a No.
            #
            # `hasSyncedLyrics` is tri-state: True (LRCLIB has synced words),
            # False (probed, none found), and ABSENT (never asked). The music
            # app never probes, so after the merge 1,165 of 3,245 songs are
            # unprobed. Treating absent as singable — which "is not False"
            # does — put lyric-channel reuploads on the karaoke stage.
            #
            # Music's own idle playlist has no such requirement and reads this
            # catalogue without the filter; that asymmetry is the point. The
            # unprobed rows are not lost, they are waiting for a probe
            # (`scripts/probe_song_lyrics.py`), which costs no YouTube quota.
            if song_store.lyrics_verdict(entry) is not True or not entry.get("videoId"):
                continue
            if _unfit(entry):
                continue
            entry = {
                **entry,
                # Stored on the candidate rather than recomputed downstream, so
                # ordering and the reason for it travel together.
                "singalongScore": singalong.combine(
                    position=singalong.position_score(index, len(menu)),
                    # Every song is now equally "asked for": the guest-typed
                    # distinction lived in the old key shape and is gone.
                    demand=singalong.demand_score(guest_typed=False),
                    # Fame is filled in by the caller for the songs it actually
                    # serves — it costs a cached Last.fm read per ARTIST, and
                    # doing it for all rows would be wasted on the ones nobody
                    # hears this batch.
                    fame=singalong.fame_score(None),
                    is_the_record=True,
                ),
            }
            key = title_key or identity.title_key(str(entry.get("title") or ""))
            # The WHOLE menu travels with each candidate: `_prefer_original`
            # needs the alternatives to swap a cover for the original, and it
            # can only ever reorder what the catalogue already holds.
            out.append((key, entry, menu))
    return out


async def _apply_fame(banked: list[tuple[str, dict, list[dict]]]) -> None:
    """Re-score each entry with its artist's own top-tracks rank, in place.

    WITHIN ONE ARTIST, never across artists — the only form that is safe.
    `lastfm.py` records three cross-artist popularity heuristics tested and
    rejected because they delete non-Anglophone music. This asks "which of THIS
    artist's songs does a room know", which puts "Infiel" top for Marília
    Mendonça (12 global listeners) exactly as it puts "Creep" top for
    Radiohead.

    An artist Last.fm has never heard of keeps the neutral score, so their
    songs are not pushed behind a famous artist's B-sides.

    Never raises: fame is a ranking hint, and losing it costs ordering quality,
    never music.
    """
    from hearqa_ai.home.providers import lastfm

    # ONLY ARTISTS WITH A DEEP DISCOGRAPHY, and that bound is the whole cost
    # story. Measured on the live index: 1,834 artists across 4,452 rows, so
    # asking about every one would be 1,834 Last.fm calls per idle gap. Only
    # 182 have more than `_FAME_MIN_SONGS` songs — and an artist with three
    # rows has no deep-cut problem to solve, because the rotation plays nearly
    # all of them anyway.
    #
    # `test_an_artist_below_the_cap_costs_no_lookup` pins this: calls stay
    # proportional to the handful of harvested discographies, never to the
    # catalogue.
    counts: dict[str, int] = {}
    for _k, e, _m in banked:
        name = str(e.get("artist") or "").strip()
        if name:
            counts[name] = counts.get(name, 0) + 1
    artists = {a for a, n in counts.items() if n > _FAME_MIN_SONGS}
    if not artists:
        return

    async def _rank(artist: str) -> tuple[str, dict[str, int]]:
        try:
            top = await lastfm.artist_top_tracks(artist, limit=_FAME_DEPTH)
        except Exception:
            return artist, {}
        return artist, {
            identity.clean_title(t, artist=artist): i for i, t in enumerate(top)
        }

    # No outer try: `_rank` already swallows its own failure and returns an
    # empty ranking, so a wrapper here is unreachable — mutation-tested, and an
    # unreachable guard is one to delete rather than contrive a test for
    # (`shared/sequencing.py` records the same call). A Last.fm outage costs
    # ordering quality; the room still gets its music.
    ranks = dict(await asyncio.gather(*(_rank(a) for a in artists)))

    for _key, entry, _menu in banked:
        artist = str(entry.get("artist") or "").strip()
        by_title = ranks.get(artist) or {}
        if not by_title:
            continue
        # `clean_title` on BOTH sides: Last.fm returns a bare song name while a
        # banked title carries the artist and upload decoration. Folding only
        # one side is the mismatch that made 2 of Queen's 14 tracks match in
        # `radio._catalogue_share`.
        fold = identity.clean_title(str(entry.get("title") or ""), artist=artist)
        entry["singalongScore"] = singalong.combine(
            position=singalong.position_score(0, 1),
            demand=singalong.demand_score(guest_typed=False),
            fame=singalong.fame_score(by_title.get(fold)),
            is_the_record=True,
        )


async def build_pool(
    *,
    seeds: list[tuple[str, str]],
    exclude: set[str],
    limit: int = _BATCH,
    shuffle_seed: int | None = None,
    recent_artists: list[str] | None = None,
) -> list[dict]:
    """A batch of playable songs for an idle room.

    `seeds` is what this room has already sung, `exclude` the folded titles it
    must not repeat — both of them, plus anything already auto-played, so an
    evening never loops.

    `shuffle_seed` makes each idle period start somewhere different. Two quiet
    gaps in one night must not open with the same song, which is the difference
    between a jukebox and a broken loop.
    """
    banked = await _banked()
    if not banked:
        return []

    blocked = set(exclude) | {identity.title_key(t) for _a, t in seeds}

    # SOURCE 1 — near what this room sang. Reuses the whole `for_you` pipeline,
    # so every result is already filtered to a playable, singable, correctly
    # attributed recording.
    near: list[dict] = []
    if seeds:
        try:
            from hearqa_ai.party import for_you

            near = await for_you.suggest(seeds[:_MAX_SEEDS], limit=limit)
        except Exception as exc:
            log.info("jukebox_near_failed", error=str(exc)[:120])

    # RANK BY SCORE, then let the rotation shuffle within quality.
    #
    # A hand-written list of 311 "party standards" used to split the catalogue
    # into standards and discovery. That list is deleted: it was a fact about
    # what one person could type, it needed maintaining, and it could never
    # cover a catalogue that grows in languages nobody here reads. The score
    # replaces it with three signals that improve as the catalogue grows —
    # menu position, guest-typed demand, and the artist's own top-tracks rank.
    #
    # BANDED rather than strictly sorted. A strict sort would play the same
    # highest-scoring songs every night, which is the loop this feature exists
    # to avoid; shuffling WITHIN a band keeps quality high and the order fresh.
    menus: dict[int, list[dict]] = {id(e): m for _k, e, m in banked}
    rng = random.Random(shuffle_seed)

    # FAME, FINALLY GIVEN AN INPUT.
    #
    # `_banked` scores every row with `fame_score(None)` and its comment says
    # "filled in by the caller for the songs it actually serves" — but no
    # caller ever did. `artist_top_tracks` appeared nowhere in this module, so
    # fame contributed a CONSTANT 0.15 to every song and the score collapsed to
    # `0.4 * position + 0.15`. The best possible song scored 0.55, band 2 of 5:
    # bands 3 and 4 were unreachable, so the banding that should keep quality
    # high while varying the order did almost nothing.
    #
    # Measured on a one-artist catalogue over 20 idle gaps, the room opened on
    # "Doing All Right" 7 times and "Bohemian Rhapsody" twice — a party
    # playlist choosing its opener at random.
    #
    # ONE CACHED READ PER ARTIST, not per song, and only for the artists in the
    # catalogue — the same trade `_prefer_original` makes below. Last.fm caches
    # 7 days, so a repeat party pays nothing.
    #
    # AND IT STILL VARIES. Fame decides the BAND; the shuffle still decides the
    # order inside it. A room that stays all evening must not hear an identical
    # opener every gap — that is the loop this feature exists to avoid, and is
    # worse than a random one.
    await _apply_fame(banked)

    # `track_quality.banded` INSTEAD OF A LOCAL COPY, and the copy was not
    # equivalent — it was this same algorithm minus a fix.
    #
    #     `int(score * 5)` gives a perfect 1.0 its OWN band (5), one above
    #     every real score, so an exactly-perfect song always opened the room.
    #     `banded` clamps with `min(..., _BANDS - 1)` so 1.0 shares the top
    #     band and chance decides — which is the defect this file's own
    #     comments record having fixed once already.
    #
    # It also sorted twice (a `sorted` by band, then `sorted(bands)` again) —
    # harmless, and a sign of a function reimplemented rather than reused.
    by_quality = track_quality.banded(
        [entry for _key, entry, _menu in banked],
        score_of=lambda e: float(e.get("singalongScore", 0.5)),
        rng=rng,
    )

    # INTERLEAVE what the room already sang with the ranked catalogue, then let
    # SELECTION produce the variety.
    #
    # Interleaving balances the SOURCES; it cannot balance artists within one,
    # which is why a per-artist cap and a spacing gap used to sit here. Both are
    # gone: `round_robin_by_key` rotates through artists, so an artist cannot
    # appear twice until every other has appeared once, and there is no number
    # to re-tune as the catalogue grows.
    mixed = interleave(near, by_quality)

    # Drop what this room has already heard BEFORE selecting, so exclusions
    # cannot eat into the batch size — the rotation then fills `limit` from
    # what is genuinely available.
    fresh: list[dict] = []
    seen: set[str] = set(blocked)
    for entry in mixed:
        title = identity.title_key(str(entry.get("title") or ""))
        if not title or not entry.get("videoId") or title in seen:
            continue
        seen.add(title)
        fresh.append(entry)

    # ASK THE MODEL WHICH OF THESE ARE THE ARTIST'S OWN RECORDING.
    #
    # Here, not in `_banked`: judging all ~2,000 candidates would cost 40 model
    # calls per idle gap for songs nobody hears. A shortlist a few times the
    # batch size is enough for the rotation to have good choices at every
    # artist, and it is ONE call.
    #
    # Demotes, never removes. A song the model calls a cover keeps a usable
    # score, because on a thin catalogue the only recording of a song may BE a
    # cover, and a silent room is worse than a cover.
    shortlist = fresh[: min(len(fresh), limit * _JUDGE_MULTIPLE)]
    if shortlist:
        flagged = await singalong.not_the_record_indexes(
            # ARTIST INCLUDED — see `shared/recording_judge.label`. A `- Topic`
            # upload is titled with the bare song name, which the judge cannot
            # distinguish from any other video of that name. The karaoke
            # catalogue is full of them, and a false positive here demotes a
            # song the room asked for.
            [
                recording_judge.label(
                    str(e.get("title") or ""), str(e.get("artist") or "")
                )
                for e in shortlist
            ]
        )
        for i in flagged:
            entry = shortlist[i]
            entry["singalongScore"] = singalong.combine(
                position=singalong.position_score(0, 1),
                demand=singalong.demand_score(guest_typed=False),
                fame=singalong.fame_score(None),
                is_the_record=False,
            )
        # Re-rank so demoted covers fall behind the originals in the same band.
        fresh = sorted(
            fresh, key=lambda e: -float(e.get("singalongScore") or 0.0)
        )

    out = round_robin_by_key(
        fresh,
        # `artist_key`, NOT `title_key`. `title_key` is the TITLE folder: it
        # deletes spaces and keeps channel branding, so "acdcVEVO", "AC/DC -
        # Topic" and "AC/DC" folded to three different acts and the rotation
        # played all three back to back thinking they were different artists.
        # The `.replace(" - Topic", "")` here was patching ONE case of what
        # `artist_key` already handles for VEVO, "Official" and "- Topic"
        # alike.
        key_fn=lambda e: identity.artist_key(str(e.get("artist") or "")),
        limit=limit,
        rng=random.Random(shuffle_seed),
        # The artists heard just before this batch, so the refill seam is
        # invisible: without it the last song of one batch and the first of the
        # next can share an artist and the room just hears two in a row.
        tail=[identity.artist_key(str(a)) for a in (recent_artists or [])],
        # THE ROTATION MUST SEE QUALITY, or the ranking above is thrown away at
        # the last step. Measured: with one artist group holding 3 known songs
        # (band 3) and 5 deep cuts (band 2), the rotation re-shuffled the whole
        # group and opened on a deep cut 8 times in 12 — the band order never
        # survived.
        #
        # THE BAND, NOT THE RAW SCORE, and that distinction is the whole point.
        # Fame rank gives every song a DIFFERENT score (0.700, 0.688, 0.676…),
        # so sorting on it picks the same winner every single gap — measured,
        # and caught by `test_two_quiet_gaps_do_not_open_with_the_same_song`.
        # A jukebox with an identical opener every night is the loop this
        # feature exists to avoid. Collapsing to the band restores the ties the
        # shuffle needs: quality decides WHICH band, chance decides within it.
        score_of=lambda e: float(
            track_quality.band_of(float(e.get("singalongScore", 0.5)))
        ),
    )

    # PREFER THE ORIGINAL over a cover, for the songs actually served.
    #
    # Applied here rather than in `_banked` because it costs two cached Last.fm
    # reads per song: doing it for the whole 428-row catalogue would be wasted
    # on the ~400 nobody will hear this batch. Concurrent, and every lookup is
    # cached 7 days, so a repeat party pays nothing.
    if out:
        try:
            out = list(
                await asyncio.gather(
                    *(
                        _prefer_original(identity.title_key(str(e.get("title") or "")), menus.get(id(e), [e]), e)
                        for e in out
                    )
                )
            )
        except Exception as exc:
            log.info("jukebox_original_failed", error=str(exc)[:120])


    log.info(
        "jukebox_pool",
        seeds=len(seeds),
        excluded=len(exclude),
        candidates=len(by_quality),
        served=len(out),
    )
    return out
