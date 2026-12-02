"""What a person reads, applied where envelopes leave the service.

WHY THIS IS ONE FUNCTION AND NOT EIGHT
======================================
Eight music endpoints return envelopes — radio, play, for-you, artist, liked,
daily mixes, cold rail, playlists. Folding names in each of them is exactly how
this codebase ended up with three channel-branding regexes and two `_fold`s
that disagreed on 28% of the index (`identity.py` records the count). One call
at the boundary cannot drift from itself.

`party/router.py` has folded its names since the karaoke queue shipped; music
never did. Measured on the deployed app, a listener saw:

    Queen – Bohemian Rhapsody (Official Video Remastered)
    Queen Official

where they expect "Bohemian Rhapsody" by "Queen".

ON THE WAY OUT, NEVER AT WRITE TIME
===================================
Two reasons, both load-bearing:

  * Stored rows keep PROVIDER TRUTH. The station pool, the song index and the
    search cache have no TTL worth rebuilding, so a wrong fold applied at write
    time would need a migration; applied here it is fixed by a redeploy.
  * `identity.artist_key` groups on the REAL channel. `_spaced` rotates by it
    and `test_radio_spacing` pins that seam — folding before ordering would
    make "Cartola" and "Cartola - Topic" two artists again, which is the
    duplicate-artist bug the rotation exists to prevent.

DISPLAY ONLY. `id`, `src` and `provider` pass through untouched: they are what
playback and every dedup key reference, and a name change that reached them
would break both.
"""

from __future__ import annotations

from hearqa_ai.home.discovery import identity
from hearqa_ai.home.schemas import MediaEnvelope


def strip_leading_artist(title: str, artist: str) -> str:
    """"Queen – Bohemian Rhapsody" -> "Bohemian Rhapsody", given "Queen".

    A YouTube title carries the artist because a title is all a viewer sees
    there. In a list with its own artist line it is redundant — and it costs
    the part that matters: on a phone "Diego e Victor Hugo - Tubarões (Ao
    Vivo)" truncates before the song name.

    NOT `identity.clean_title`, which answers a different question. That is an
    IDENTITY fold: it lowercases, strips accents and removes "(Ao Vivo)", so it
    would display "tubaroes" where a listener needs "Tubarões (Ao Vivo)". The
    same split as `clean_display_title` vs `search._SONG_NOISE_RX` — a fold for
    matching and a fold for reading are not interchangeable.

    ONLY A LEADING, SEPARATED MATCH. `title.startswith(artist)` alone would
    turn "Kissing a Fool" into "ing a Fool" for the band Kiss; requiring a
    separator after the name is what makes it safe. A DIFFERENT artist in the
    title ("David Bowie - Under Pressure" on a Queen station) is information
    about a collaboration, not repetition, so it stays.

    Returns the title unchanged when stripping would empty it — a self-titled
    song ("Radiohead" by Radiohead) is a real case, and a blank row is worse
    than a redundant one.
    """
    name = identity.strip_channel_branding(artist or "").strip()
    text = (title or "").strip()
    if not name or not text:
        return title

    folded_name = identity.normalise(name)
    if not folded_name:
        return title

    # Walk forward until the prefix FOLDS to the artist's name, then cut the
    # ORIGINAL text there — so the result keeps the accents and capitalisation
    # a person reads, while the comparison ignores them. Walking rather than
    # slicing at `len(name)` because fold-equal strings differ in length
    # ("Zezé Di Camargo" folds to "zeze di camargo").
    #
    # No separate "does it start with the name" pre-check and no empty-result
    # guard: this loop already enforces both — a title that merely begins with
    # the letters ("Kissing a Fool" for Kiss, "Queensryche" for Queen) never
    # folds to exactly the name at any cut point, and a title that is only the
    # name has no separator after it. Mutation-tested: both were unreachable,
    # and an unreachable guard is one to delete rather than contrive a test for
    # (`shared/sequencing.py` records the same call).
    for cut in range(1, len(text) + 1):
        if identity.normalise(text[:cut]) != folded_name:
            continue
        rest = text[cut:].lstrip()
        # THE SEPARATOR IS THE PROOF. Without it "Queen Of The Night" becomes
        # "f The Night" and "Air Traffic Control" becomes "raffic Control" —
        # measured. A title may legitimately open with the artist's name as an
        # ordinary word; only a separator says "artist, then song".
        if rest[:1] not in {"-", "–", "—", ":", "|"}:
            return title
        return rest[1:].strip() or title
    return title


def for_display(items: list[MediaEnvelope]) -> list[MediaEnvelope]:
    """The same tracks, named as a person would write them.

    Strips what describes the UPLOAD — "(Official Video)", "(Remastered 2020)",
    "- Topic", "VEVO" — and keeps what describes the RECORDING. "Ao Vivo",
    "Acústico" and "Remix" survive: they are different performances, and a
    listener who chose the live cut has to be able to see that they got it.
    """
    out: list[MediaEnvelope] = []
    for env in items:
        artist = identity.clean_display_artist(env.subtitle or "") or env.subtitle
        # NOISE FIRST, then the repeated artist. "(Official Video)" sits at the
        # END and the artist at the START, so the order does not matter for
        # correctness — but stripping noise first keeps the artist match from
        # having to reason about a trailing parenthesis.
        title = identity.clean_display_title(env.title or "") or env.title
        title = strip_leading_artist(title or "", artist or "")
        out.append(env.model_copy(update={"title": title, "subtitle": artist}))
    return out


async def with_resolved_artist(env: MediaEnvelope) -> MediaEnvelope:
    """Replace a channel-name subtitle with the RESOLVED artist, when we have one.

    THE BUG, seen in a real queue on a phone: a Raul Seixas track displayed as
    "O Dia em que a Terra Parou — Warner Music Brasil". The subtitle of a live
    YouTube search result is the raw `channelTitle`, and for anything uploaded
    by a label, aggregator or compilation channel that is a company, not the
    performer.

    WHY NOT PARSE THE TITLE. The obvious fix — take the "Artist - " prefix — was
    MEASURED against the stored corpus and rejected: only 34% of 6,574
    candidates have a " - " at all, and of those the prefix matches the known
    artist just 356 times (under 16%). The failures are not edge cases:
    "SENSAÇÃO DE PODER - MC LEOZIN" is Title-Artist, the reverse order, and
    "Perfect - Ed Sheeran" is a 2CELLOS cover credited to the composer. A
    display built on that would be wrong more often than the channel name.

    WHY NOT A LIST OF LABELS. Naming Warner, Sony, Universal… fixes the one row
    that was noticed and nothing else; the next aggregator channel reads exactly
    the same to the user.

    So this uses what the pipeline ALREADY resolved. `cached_canonical_artist`
    is a cache READ — no provider call, no quota — and returns None for
    "not attributed yet", never a guess. No attribution means the channel name
    stays, which is the pre-existing behaviour rather than a blank line.
    """
    from hearqa_ai.home.providers.lastfm import cached_canonical_artist

    title = (env.title or "").strip()
    if not title:
        return env
    try:
        resolved = await cached_canonical_artist(title)
    except Exception:
        # Display must never fail a play. Falling through leaves the channel
        # name, exactly as before this function existed.
        return env
    if not resolved:
        return env
    return env.model_copy(update={"subtitle": resolved})


__all__ = ["for_display", "strip_leading_artist", "with_resolved_artist"]
