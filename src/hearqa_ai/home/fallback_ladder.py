"""What to offer when the ask could not be answered.

ONE RULE, TWO RENDERERS
=======================
The music app shows three cards; Alexa speaks one. That asymmetry is not a
preference — it is what the research says, and it is why the RULE lives here
while the RENDERING lives at each surface. Two implementations of "what else
could they have meant" would drift, and this codebase has paid for that shape
repeatedly.

WHY THREE ON A SCREEN AND ONE IN A SPEAKER

  Screen. Spotify, YouTube Music and Deezer do not show a short fixed list —
  they show categorised, filterable results, because a screen can be scanned.
  And Baymard's finding is the one that matters for a dead end: a user reads a
  short list as THE WHOLE CATALOGUE. So "I couldn't find that" with nothing
  beside it does not say "you mistyped the title", it says "this app does not
  have Marília Mendonça".

  Speaker. Amazon's design guide allows up to five list items only when they
  are "distinctive, one-word" — a song title is neither — and otherwise says
  to give "one to a few options, depending on the length or complexity". Their
  own worked example for an ambiguous match offers TWO and keeps the session
  open. Reading three songs aloud makes the listener forget the first before
  the third arrives.

  And Amazon names the current bug outright: "Don't make an assumption and
  select for them when there's more than one plausible match."

WHAT THIS LADDER REFUSES TO DO
==============================
It does not auto-play any of these. Offering is not choosing — that is the
whole distinction Amazon codifies, and it is what keeps "he wants to hear what
he asked for" true: a near-miss is a QUESTION, never an answer.

Every rung reads a store. Rungs 1 and 3 are pure DynamoDB; rung 2 reuses the
already-cached attribution. None of them re-runs the search that just failed —
paying twice for the same answer is the one thing a not-found path must not do.
(A relaxed search is a different question and may legitimately spend; that is
`search.py`'s call, not this module's.)
"""

from __future__ import annotations

from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: How many options a SCREEN gets. Three is a floor rather than a ceiling: the
#: full result list still renders beneath them, because a short list on its own
#: reads as an empty catalogue.
SCREEN_OPTIONS = 3

#: How many a SPEAKER gets. Amazon's ambiguous-match example uses two; one is
#: better when confidence is high, because it becomes a yes/no question
#: (`Dialog.ConfirmSlot`) instead of a menu.
SPOKEN_OPTIONS = 2


async def offers_for(
    query: str,
    *,
    user_sub: str | None = None,
    limit: int = SCREEN_OPTIONS,
) -> tuple[list[MediaEnvelope], str]:
    """Things the listener might have meant, best first, plus the reason.

    Returns `([], "")` when there is genuinely nothing to offer — an honest
    dead end is still better than a wrong guess, and the caller says so in its
    own words.

    The `reason` names which rung answered, so a surface can word itself
    honestly ("did you mean one of these?" is a different sentence from "want
    some Marília Mendonça instead?").
    """
    cleaned = (query or "").strip()
    if not cleaned:
        return [], ""

    artist = await _artist_in(cleaned)
    if artist:
        # RUNG 1 — the artist's own catalogue.
        #
        # THE COMMONEST NOT-FOUND BY FAR: the title is misheard or misspelled
        # and the artist is perfectly recognisable ("marilia mendonca
        # infielll"). Offering three of her songs is a real answer, and it
        # costs one DynamoDB query.
        banked = await _catalogue_of(artist, limit)
        if banked:
            return banked[:limit], "artist"

    if user_sub:
        # RUNG 2 — what they were listening to.
        #
        # Not a guess about the ask at all, and that is why it is last among
        # the useful rungs: it answers "give me something" rather than "did you
        # mean this". Reaches for it only when the ask itself is unreadable.
        recent = await _recent_for(user_sub)
        if recent:
            return recent[:limit], "recent"

    return [], ""


async def _artist_in(query: str) -> str | None:
    """The performer this query names, if any. Cache-only, so it never waits.

    `cached_canonical_artist` is the same read `search.py` uses to decide who
    performs a title — one rule for one question, and `radio.py:1757` already
    made the cache-only choice here for the same reason: this sits on a path
    where somebody is waiting.
    """
    try:
        from hearqa_ai.home.providers.lastfm import cached_canonical_artist

        found = await cached_canonical_artist(query)
        if found:
            return found
    except Exception:  # noqa: BLE001 - a fallback must never raise
        pass

    # The query may NAME the artist directly ("marilia mendonca infielll"),
    # which attribution cannot answer because it looks up titles. The index
    # can: `by_artist` returns rows for a real artist and nothing for a title.
    try:
        from hearqa_ai.home.discovery import identity, song_store

        for reading in _artist_readings(query):
            key = identity.artist_key(reading)
            if key and await song_store.by_artist(key, limit=1):
                return reading
    except Exception:  # noqa: BLE001
        pass
    return None


def _artist_readings(query: str) -> list[str]:
    """Prefixes of the query that might be an artist name.

    LONGEST FIRST, so "marilia mendonca" wins over "marilia". Bounded to three
    words because artist names longer than that are rare and each reading is a
    store read — the cost has to stay flat.
    """
    words = query.split()
    return [" ".join(words[:n]) for n in range(min(3, len(words)), 0, -1)]


async def _catalogue_of(artist: str, limit: int = SCREEN_OPTIONS) -> list[MediaEnvelope]:
    """The artist's banked songs, best first. Zero YouTube quota."""
    try:
        from hearqa_ai.home import artist as artist_page
        from hearqa_ai.home.discovery import identity, song_store
        from hearqa_ai.home.discovery.relevance import diversify
        from hearqa_ai.home.discovery.search import envelope_from_stored_song

        rows = await song_store.by_artist(identity.artist_key(artist), limit=20)
        pool = [
            envelope_from_stored_song(row["candidates"][0])
            for row in rows
            if row.get("candidates")
        ]
        # The same relevance floor the artist page uses. The index is permanent
        # and cross-user, so a row misfiled under this artist would otherwise
        # be offered forever.
        pool = artist_page.matching(artist, pool)
        ordered = await artist_page.famous_first(artist, pool)
        # THREE OF THE SAME SONG IS NOT A CHOICE, it is one wrong answer three
        # times — measured here before this line existed: asking for
        # "queen bohemian rapsodyyy" offered Bohemian Rhapsody, Bohemian
        # Rhapsody and Bohemian Rhapsody, because one recording has several
        # uploads and each is its own index row.
        #
        # `diversify` is the rule for exactly this and it folds on the
        # NORMALISED TITLE rather than the song key, which is what collapses
        # an official video, a lyrics upload and a remaster into one slot.
        return diversify(ordered, k=max(limit, SCREEN_OPTIONS))
    except Exception as exc:  # noqa: BLE001
        log.info("fallback_catalogue_failed", artist=artist[:40], error=str(exc)[:120])
        return []


async def _recent_for(user_sub: str) -> list[MediaEnvelope]:
    """What this listener played recently. Per-user, so never cross-contaminating."""
    try:
        from hearqa_ai.home.play_history import recent_played

        return await recent_played(user_sub, limit=SCREEN_OPTIONS)
    except Exception:  # noqa: BLE001
        return []


__all__ = ["SCREEN_OPTIONS", "SPOKEN_OPTIONS", "offers_for"]
