"""Turning what somebody SAID into what to search for.

WHY A MODULE OF ITS OWN
=======================
These are pure text functions with no I/O, no provider and no store — and they
were sitting in the middle of `search.py`, whose 2,986 lines make them hard to
find and impossible to reach without importing the whole ranker.

That was not merely untidy. `providers/lastfm.py` needs `strip_artist`, and it
was reaching UP into the ranker for it — a provider (the bottom layer)
importing a PRIVATE name from discovery (a layer above), which is the
reach-through this codebase has already had to unpick once. Moving the pure
half down makes the dependency point the right way, and the local import that
hid the cycle can go.

THE CONTRACT THEY SHARE
=======================
Every function here is ADDITIVE OR REVERSIBLE. They propose a cleaner reading;
they never decide what the answer is. `parse.py` states the rule these follow —
"the whole utterance is ALWAYS one of the candidate readings" — because some
words are both a verb and part of a name ("Toca Raul" is a real song).

INSERTION ORDER DECIDES WHICH READING COSTS MONEY. `_fanout_query` spends the
single paid provider search on the FIRST regex-stripped reading, so a clean
reading added at the END still loses the paid slot to the dirty one. That is
recorded here rather than in a caller because it is a property of these
functions, not of any one path.
"""

from __future__ import annotations

import re

from hearqa_ai.home.discovery import identity
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


def strip_artist(text: str, artist: str) -> str:
    """Remove the artist name from a query, leaving the song title.

    PUBLIC, and that is the point of this module existing. `providers/lastfm.py`
    needs it and was importing it as `_strip_artist` from the ranker — a
    provider reaching UP into a layer above it, for a private name.

    Returns the text unchanged when the artist is not present, so a bare title
    ("thunderstruck") is passed straight through.
    """
    norm_artist = identity.normalise(artist)
    norm_text = identity.normalise(text)
    if not norm_artist or norm_artist == norm_text:
        return text
    for candidate in (f"{norm_artist} ", f" {norm_artist}"):
        if candidate in f" {norm_text} ":
            head, _, tail = norm_text.partition(norm_artist)
            stripped = f"{head} {tail}".strip()
            stripped = _drop_orphan_collective(head, stripped)
            return _drop_dangling_connector(stripped) or text
    return text


def _drop_orphan_collective(head: str, stripped: str) -> str:
    """Drop whatever the artist removal stranded BEFORE the title.

    The mirror of `_drop_dangling_connector`, and structural rather than
    lexical — no word list. The argument is about POSITION, not vocabulary:

        query  = "<prefix> <canonical artist> <title>"

    `canonical_artist` returns the name a provider files the act under, which
    is routinely a SUFFIX of how people write it — "Grupo Bom Gosto" is filed
    as "Bom Gosto", "Os Paralamas do Sucesso" as "Paralamas do Sucesso", "The
    Beatles" as "Beatles". Removing only the canonical half leaves the rest of
    the ARTIST'S OWN NAME glued to the front of the title.

    So anything before the artist is part of the artist, not part of the song
    — that holds in every language and needs no list of collective nouns to
    maintain. A word list would cover Portuguese today and fail on the next
    catalogue; this covers all of them, including "the", "los" and "die".

    Measured on the real path, where the failure was silent:

        "Grupo Bom Gosto Curtindo a Vida" / "Bom Gosto" -> "grupo curtindo a vida"
        "Os Paralamas do Sucesso Alagados" / "Paralamas do Sucesso" -> "os alagados"

    That corrupted title is then used to ASK LAST.FM whether the channel
    performs the song. It does not perform "grupo curtindo a vida", so the
    write gate refuses a correct result and the search is re-paid next time —
    100 units per miss.

    Only touches the text that PRECEDED the artist, so a title that genuinely
    opens with such a word is untouched when the artist is written after it
    ("thunderstruck", "os alagados" asked bare). Verified on the live corpus:
    of 3,266 songs, ZERO titles begin with a word this can remove.
    """
    if not head.strip():
        return stripped
    words = stripped.split()
    prefix = head.split()
    # Drop exactly the tokens that sat before the artist, and never everything
    # — a query that is ONLY prefix + artist has no title to salvage.
    while prefix and len(words) > 1 and words[0] == prefix[-1]:
        words.pop(0)
        prefix.pop()
    return " ".join(words)


# Words that join a title to its artist ("shallow BY lady gaga", "sozinho DE
# caetano"). Removing the artist leaves one stranded at the END, and that one
# leftover token was enough to miss the index and re-pay 100 units.
_TRAILING_CONNECTORS = frozenset({
    "by", "de", "do", "da", "of", "feat", "ft", "with", "e", "y", "and", "x",
    "por", "van", "von", "di",
})


def _drop_dangling_connector(title: str) -> str:
    """Remove a connector word left stranded at the END of a stripped title.

    TRAILING ONLY, and that restriction is the whole safety argument. These
    words appear legitimately INSIDE real titles — "Shape of You", "Dollars and
    Cents", "You And Whose Army?", "Frio da Madrugada" are all real rows in the
    live index — so a rule that removed them anywhere would corrupt the keys of
    exactly the songs it was meant to help.

    Checked against every title in the live index: 10 contain a connector
    mid-string, and ZERO end with one. A trailing connector is therefore not a
    title ending; it is debris from removing the artist that followed it.

    Loops because "shallow by feat" style debris can stack, and stops at the
    last remaining word so a title that IS a connector ("Y", a real Bad Bunny
    album track) can never be erased down to nothing.
    """
    words = title.split()
    while len(words) > 1 and words[-1] in _TRAILING_CONNECTORS:
        words.pop()
    return " ".join(words)


def _readings_for(
    query: str,
    alternatives: list[str] | None,
    llm_alternatives: list[str] | None = None,
) -> list[str]:
    """Every way to read this utterance, best first.

    Costs nothing to widen: `song_store.get_many` is one BatchGet
    regardless of how many keys it is given, so checking "toca pink floyd"
    AND "pink floyd" is the same round trip as checking either alone. That
    is what lets a Portuguese command hit an entry that was resolved from
    the English name.

    Falls back to the bare query if parsing fails — a defect in the reader
    must never take out search itself.
    """
    try:
        from hearqa_ai.intent.parse import build_parse_set

        readings = build_parse_set(
            query, alternatives=alternatives, llm_readings=llm_alternatives
        ).texts()
        return readings or [query]
    except Exception as exc:  # pragma: no cover — defensive
        log.debug("home_readings_failed", error=str(exc))
        return [query]


def _fanout_query(
    query: str,
    alternatives: list[str] | None,
    llm_alternatives: list[str] | None = None,
) -> str:
    """The ONE reading worth spending a provider fan-out on.

    Not every reading — a second fan-out costs another 100 YouTube units,
    and quota is what caps the product. The index lookup upstream is where
    breadth is free; this is where it is expensive.

    Prefers a CONFIDENT verb strip, because a command verb is pure noise to
    a search engine: "toca pink floyd" scores worse than "pink floyd", the
    extra token matching nothing while diluting the tokens that matter.
    Falls back to the utterance as spoken when the strip was weak — in
    "toca raul" the whole string may BE the song title, and searching
    "raul" would quietly discard that possibility.

    ACCEPTS A MODEL-SUPPLIED READING TOO, and that is the whole point of the
    audio-intent path. When the recogniser mangles a foreign name there is no
    regex strip worth having — you cannot strip a verb off a string that was
    never heard correctly. The intent model reads the audio directly and
    returns the artist in its own script, so `("toca raul seixas", llm=["raul
    seixas"])` must be able to reach YouTube. Under a `regex`-only filter it
    structurally never could, however perfect the name.

    `phonetic` stays excluded, deliberately. Those are the recogniser's other
    guesses at the same sound — letting one win the PAID slot is how 100
    YouTube units get spent on "pinque floid". They still get the free index
    lookup upstream, which is where a lucky alternative belongs.

    ORDER IS THE TIE-BREAK, and it favours the regex — but note WHERE that
    comes from. `build_parse_set` returns parses in INSERTION order, not sorted
    by prior, and it adds the verb strip before the model's readings. So the
    precedence is positional: moving the `llm_readings` loop above the regex
    block in `parse.py` would silently reverse it, with the priors unchanged.
    `test_a_confident_regex_strip_still_wins` is what catches that.

    Returns the original query on any failure. A bad rewrite is worse than
    no rewrite.
    """
    try:
        from hearqa_ai.intent.parse import build_parse_set

        parses = build_parse_set(
            query, alternatives=alternatives, llm_readings=llm_alternatives
        ).parses
        strong = [
            p for p in parses
            if p.role == "stripped" and p.source in ("regex", "llm") and p.prior >= 0.80
        ]
        return strong[0].text if strong else query
    except Exception as exc:  # pragma: no cover — defensive
        log.debug("home_fanout_query_failed", error=str(exc))
        return query
