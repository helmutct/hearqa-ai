"""Read an utterance several ways at once, and never throw a reading away.

THE PROBLEM
===========
Stripping a command verb is destructive, and some words are BOTH a verb and
part of a name. Portuguese "toca" means "play" — but "Toca Raul" is a real
Zeca Baleiro track, "Toca Me" and "Toca's Miracle" are real Fragma hits, and
"toca raul" is also a Brazilian idiom meaning "play some Raul Seixas". No
amount of cleverness resolves that from the text alone, because the ambiguity
is genuine rather than a gap in the rules.

So the parser must not resolve it. It proposes readings and lets the search
layer decide which one actually matches something real.

THE INVARIANT
=============
**The whole utterance is ALWAYS one of the candidate readings**, enforced in
`build_parse_set` rather than requested in a prompt. That is what keeps
"Toca Raul" reachable even when every other layer — regex, LLM, or a future
one — reads "toca" as a verb. A model can only ADD readings here; it can
never remove the safe one.

WHY NOT JUST STRIP BETTER
=========================
Today's `_HOME_PLAY_PATTERNS` capture a group and discard the verb, and the
verb list is English-only. "toca pink floyd" therefore matches nothing at all
and reaches search with the literal word "toca" attached, which is why it
finds nothing today. Adding Portuguese verbs to a destructive stripper would
fix that case and break "Toca Raul" in the same commit. Emitting both
readings fixes one without breaking the other.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

ParseRole = Literal["verbatim", "stripped", "genre"]
ParseSource = Literal["identity", "regex", "llm", "phonetic"]

# Verbs that can introduce a play command, across the languages the product
# ships in. Used ONLY to propose an additional reading — never to rewrite the
# query — so a false positive here costs one extra candidate rather than a
# destroyed ask.
_PLAY_VERBS = (
    # English
    "play", "listen to", "put on", "start", "turn on",
    # Portuguese — "toca" is the ambiguous one this module exists for
    "toca", "tocar", "coloca", "colocar", "poe", "põe", "bota", "manda",
    # Spanish
    "pon", "poner", "reproduce", "pone",
    # French / German / Italian
    "joue", "mets", "spiel", "spiele", "metti",
)

# Trailing phrases that name WHERE to play rather than WHAT to play, across the
# languages the product ships in. Same contract as the verbs above: they only
# PROPOSE an extra reading, never rewrite the ask.
#
# WHY THIS BELONGS HERE AND NOT AT A CALLER. Measured on production: "toca
# metallica na tv" searched the literal string "metallica na tv" and returned
# "METALLICA - TV APPEARANCES '96-97 (BOX SET DVD)", spending one of the
# product's 100 daily YouTube searches to do it.
#
# The first fix was made in `alexa/router.py`, which fixed the Echo and left the
# APP still returning the DVD — verified after shipping. That is the shape of
# the recurring bug this module exists to prevent: every surface that cleans an
# utterance ITSELF is a surface that can clean it differently, and the ones that
# forget pay quota silently. `_PLAY_VERBS` already learned this lesson — it is
# why one list covers eight locales here instead of a Portuguese list per
# caller.
_WHERE_SUFFIXES = (
    # Portuguese
    "na tv", "na televisao", "na televisão", "no celular", "no telefone",
    "no fone",
    # English
    "on the tv", "on tv", "on the phone",
    # Spanish
    "en la tv", "en el televisor", "en el telefono", "en el teléfono",
)

_WHERE_RE = re.compile(
    r"^(?P<rest>.+?)"
    # An optional "só"/"just"/"solo" ahead of the marker, which is how people
    # actually narrow it and which would otherwise be left dangling.
    r"(?:\s+(?:so|só|solo|just|apenas|somente))?"
    r"\s+(?:" + "|".join(re.escape(w) for w in _WHERE_SUFFIXES) + r")$",
    re.IGNORECASE,
)

#: One-for-one accent folds. Length-preserving BY CONSTRUCTION, which is what
#: lets `strip_destination` cut the original text at an offset the fold found.
_ACCENT_FOLD = (
    ("ã", "a"), ("á", "a"), ("à", "a"), ("â", "a"),
    ("é", "e"), ("ê", "e"),
    ("í", "i"),
    ("ó", "o"), ("õ", "o"), ("ô", "o"),
    ("ú", "u"), ("ü", "u"),
    ("ç", "c"),
)


def strip_destination(text: str) -> str:
    """Remove a trailing "na tv" / "on the phone" from an utterance.

    PUBLIC so the Alexa router can call it instead of keeping its own list.
    It kept one, and the two had already drifted: this covers Portuguese,
    English and Spanish while that held Portuguese only, so an English-locale
    Echo asking to "play metallica on tv" searched those literal words.

    THE FALSE POSITIVE IS REAL BUT RARE, and it was measured rather than
    argued — this paragraph comes from the Alexa copy being retired, because
    the measurement is worth more than the code was. Rita Lee has a song called
    "Uma Noite na TV", and this strips it to "uma noite". Counted on the live
    index:

        titles ending in one of these suffixes:  0 of 5,263

    Against a corruption that is certain whenever somebody says where they want
    to listen, and that COSTS A YOUTUBE SEARCH each time (1 of 100/day for the
    whole product) to return a DVD. Zero measured false positives against a
    measured, quota-burning true positive is not a close call.

    If a listener ever does lose such a title, the fix is to name the artist:
    "toca rita lee uma noite na tv" keeps the artist and the search lands.

    Returns the text unchanged when there is no destination, so a caller can
    apply it unconditionally.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return cleaned
    # FOLDED ONE CHARACTER FOR ONE, deliberately, and not with
    # `identity.normalise`: a recogniser is unreliable about accents, so
    # "na televisão" and "na televisao" must both match — but the offsets have
    # to stay aligned with the original, because the ORIGINAL is what is
    # returned. A fold that changed the length would cut the caller's text in
    # the wrong place.
    folded = cleaned.lower()
    for accented, plain in _ACCENT_FOLD:
        folded = folded.replace(accented, plain)
    m = _WHERE_RE.match(folded)
    if not m:
        return cleaned
    return cleaned[: len(m.group("rest"))].strip()


_VERB_RE = re.compile(
    r"^(?:" + "|".join(re.escape(v) for v in _PLAY_VERBS) + r")"
    r"(?:\s+(?:me|some|a|an|the|um|uma|uns|umas|algo|de|do|da|un|una|el|la))*"
    r"\s+(?P<rest>.+)$",
    re.IGNORECASE,
)

# A strip that leaves a substantial object is likely right ("coloca bohemian
# rhapsody" → "bohemian rhapsody"). One that leaves a single short token is
# much weaker — "toca raul" → "raul" is exactly the case where the verbatim
# reading may be the real answer.
_PRIOR_STRIP_STRONG = 0.85
_PRIOR_STRIP_WEAK = 0.55
# Phonetic alternatives from the speech recogniser, degraded by rank.
_PRIOR_ALT_BASE = 0.70
_PRIOR_ALT_STEP = 0.05


class QueryParse(BaseModel):
    """One candidate reading of what the user said."""

    text: str
    role: ParseRole
    prior: float = Field(ge=0.0, le=1.0)
    source: ParseSource


class ParseSet(BaseModel):
    """Every reading worth trying, best-first.

    Always contains at least the verbatim reading. `open_ended` marks a vibe
    ask ("some jazz") rather than a named thing, which the relevance floor
    must not be applied to.
    """

    utterance: str
    parses: list[QueryParse]
    open_ended: bool = False

    def texts(self) -> list[str]:
        """Just the strings, in order — what the matcher wants."""
        return [p.text for p in self.parses]


def _clean(text: str) -> str:
    return (text or "").strip().rstrip(".!?,").strip()


def build_parse_set(
    utterance: str,
    *,
    alternatives: list[str] | None = None,
    llm_readings: list[str] | None = None,
) -> ParseSet:
    """Propose every reading worth searching, without discarding any.

    `alternatives` are the speech recogniser's other hypotheses; `llm_readings`
    are optional extra readings from the intent model. Both may be empty, and
    neither can displace the verbatim reading.
    """
    base = _clean(utterance)
    if not base:
        return ParseSet(utterance="", parses=[], open_ended=False)

    parses: list[QueryParse] = []
    seen: set[str] = set()

    def add(text: str, role: ParseRole, prior: float, source: ParseSource) -> None:
        t = _clean(text)
        if not t:
            return
        key = t.casefold()
        if key in seen:
            return
        seen.add(key)
        parses.append(QueryParse(text=t[:200], role=role, prior=prior, source=source))

    # INVARIANT: the whole utterance is ALWAYS a candidate, and it goes first.
    # This single line is what keeps "Toca Raul" findable no matter what any
    # other layer concludes about the word "toca".
    add(base, "verbatim", 1.0, "identity")

    # A verb-stripped reading, offered ALONGSIDE the verbatim one rather than
    # replacing it. Whether it deserves more or less confidence than the whole
    # string depends on how much survives the strip.
    # THE DESTINATION COMES OFF FIRST, and the order is the whole point.
    #
    # `_fanout_query` picks the FIRST regex-stripped reading to spend the paid
    # provider search on — its own docstring says "ORDER IS THE TIE-BREAK" and
    # that `build_parse_set` returns parses in INSERTION order. So a
    # destination-stripped reading added at the end still loses the paid slot
    # to the one that carries "na tv", which is exactly the search that
    # returned a DVD. Stripping here makes the clean reading inherit the
    # position that already wins.
    #
    # Still ADDITIVE: `base` was already added verbatim above, so a song truly
    # called "Uma Noite na TV" keeps its whole-string reading at full
    # confidence and merely gains a sibling.
    where = _WHERE_RE.match(base)
    without_where = _clean(where.group("rest")) if where else ""
    if without_where and without_where != base:
        add(without_where, "stripped", _PRIOR_STRIP_WEAK, "regex")

    m = _VERB_RE.match(without_where or base)
    if m:
        rest = _clean(m.group("rest"))
        if rest:
            substantial = len(rest.split()) >= 2 or len(rest) >= 6
            add(
                rest,
                "stripped",
                _PRIOR_STRIP_STRONG if substantial else _PRIOR_STRIP_WEAK,
                "regex",
            )

    # Readings proposed by the intent model. Validated by the caller against
    # the utterance's own tokens before arriving here, so a model cannot
    # invent an entity that was never spoken.
    for reading in llm_readings or []:
        add(reading, "stripped", 0.80, "llm")

    # Recogniser alternatives — the SAME utterance heard differently. These
    # are where an accent-mangled foreign name usually gets recovered, since
    # the correct reading is often present but not ranked first.
    #
    # STRIPPED TOO, not only verbatim. The two problems compound in exactly the
    # case this product serves: a Portuguese speaker asking for an English band
    # says "toca pinque floid", and the recogniser offers "toca pink floyd" as
    # a lower-ranked hypothesis. Adding only the verbatim alternative left
    # every reading carrying the verb, and measured against a real winner
    # (Pink Floyd — Wish You Were Here) they ALL fell under the autoplay floor:
    #
    #     toca pinque floid  0.267      pinque floid  0.300
    #     toca pink floyd    0.300      floor         0.35
    #
    # The recogniser had already recovered the name; the verb then buried it.
    # `pink floyd` — the reading that scores 1.000 — was never proposed at all,
    # because stripping was applied to the top hypothesis only.
    for i, alt in enumerate(alternatives or []):
        prior = max(0.3, _PRIOR_ALT_BASE - i * _PRIOR_ALT_STEP)
        add(alt, "verbatim", prior, "phonetic")
        # Same treatment the top hypothesis gets, at a slightly lower prior so
        # it never outranks the reading it was derived from. Still additive:
        # the un-stripped alternative remains a candidate, so an alternative
        # that IS a verb-titled song ("toca raul") is not lost either.
        alt_m = _VERB_RE.match(_clean(alt))
        if alt_m:
            alt_rest = _clean(alt_m.group("rest"))
            if alt_rest:
                add(alt_rest, "stripped", max(0.3, prior - 0.05), "phonetic")

    return ParseSet(
        utterance=base,
        parses=parses,
        open_ended=_is_open_ended(base, parses),
    )


def _is_open_ended(base: str, parses: list[QueryParse]) -> bool:
    """True when this asks for a vibe rather than naming a thing.

    Checked against the STRIPPED reading as well as the whole utterance: in
    "coloca um pagode" the genre only becomes visible once the verb is gone,
    and a station ask that reads as a specific one would be wrongly subjected
    to the relevance floor.
    """
    from hearqa_ai.home.discovery.relevance import looks_open_ended

    if looks_open_ended(base):
        return True
    return any(p.role == "stripped" and looks_open_ended(p.text) for p in parses)


def valid_readings(utterance: str, readings: list[str]) -> list[str]:
    """Keep only readings actually contained in what was said.

    A model asked for alternative readings can hallucinate an entity — given
    "toca raul" it might helpfully offer "pink floyd". Every returned reading
    must therefore be a subset of the utterance's own tokens — the same
    ground-truth validation the channel matcher in this codebase used, and it
    means the model can reinterpret what was said but never replace it.
    """
    utt_tokens = {t for t in re.split(r"\W+", (utterance or "").casefold()) if t}
    if not utt_tokens:
        return []
    out: list[str] = []
    for reading in readings or []:
        tokens = {t for t in re.split(r"\W+", (reading or "").casefold()) if t}
        if tokens and tokens <= utt_tokens:
            out.append(reading.strip())
    return out
