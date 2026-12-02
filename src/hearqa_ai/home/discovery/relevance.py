"""Does this result actually match what the user asked for?

The ranker in ``search.py`` answers a different question: *is this a
well-produced upload?* Version ladder, official-channel boost, category and
duration penalties — every one of those describes the video in isolation.
The single query-aware term, ``_entity_match_boost``, is boost-only by
design ("no match → 1.0"), so on a garbled query it returns 1.0 for every
candidate and switches itself off precisely when it is needed.

What is left is a "which of these is the most professionally produced"
contest. A VEVO official video scores around 1.42, a ``- Topic`` upload
around 1.02, and that 39% gap sails past the only gate — a *relative*
margin on an *unbounded* scale. So the worse the input, the more confident
the system sounds: a mangled query returns a pool of uniformly-wrong
results, one of which is polished, which maximises the gap.

This module supplies the missing axis. **Relevance is a veto; quality is a
preference.** They must not trade off against each other — that trade-off
resolving the wrong way is the entire defect. Gate on relevance first, then
let the existing quality score rank whatever survives.

The policy is the one a channel-tuner in this codebase already got right
before this module existed: *"one clear winner when the top score is > 0.85
AND ahead of the runner-up by > 0.10; otherwise surface candidates."*
Absolute floor AND relative margin, on a bounded scale — a margin alone
crowns a winner in a pool where everything is wrong.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from hearqa_ai.home.discovery import identity
from hearqa_ai.home.schemas import MediaEnvelope

MatchTier = Literal["exact", "strong", "weak", "none"]

# Per-token fuzzy cutoff. Calibrated against the realistic failure mode —
# a non-native speaker's pronunciation mangling a word within itself,
# rather than dropping or reordering words:
#
#     rapsody  ~ rhapsody   0.93   accent-garbled, must match
#     boemian  ~ bohemian   0.93   accent-garbled, must match
#     sabotash ~ sabotage   0.88   accent-garbled, must match
#     stairwei ~ stairway   0.88   accent-garbled, must match
#     rolling  ~ rollins    0.86   DIFFERENT WORD, false accept
#     child    ~ chill      0.60   different word, correctly rejected
#     rhapsody ~ november   0.25   unrelated, correctly rejected
#
# Note `rolling ~ rollins` sits above the cutoff. That false accept is
# irreducible for pure string similarity, and it is why this number is not
# the safety mechanism on its own: coverage across ALL query tokens, plus
# the margin gate, plus abstaining to a choice of candidates each carry
# part of the weight. One accidental token match yields a near-tie, not a
# confident winner. The design is layered on purpose.
_TOKEN_FUZZ = 0.80

# Below this length a fuzzy match is meaningless — "you"/"your", "me"/"my"
# and "the"/"then" all pass a ratio test while being different words.
_MIN_FUZZ_LEN = 4

# A single-token query has no cross-token evidence to corroborate a match,
# so one spurious hit would score a full 1.0. Demand a closer match.
_SINGLE_TOKEN_FUZZ = 0.85

_STRONG_COVERAGE = 0.75
_WEAK_COVERAGE = 0.50

# Ceiling for a right-artist, wrong-song result. Deliberately BELOW the
# auto-play floor (0.35) so such a result can never play unasked, but not
# zero — being on the right artist's channel is genuine information, and
# the track belongs in the candidate list the user chooses from.
_WRONG_SONG_CEILING = 0.30

# Superlative phrases that describe a SELECTION rather than name a title,
# matching the seed shapes radio actually generates: "top hits", "greatest
# hits", "top rock hits", "best jazz songs".
#
# FULL-MATCH anchored, and the trailing noun is restricted to plurals that
# denote a collection. Both constraints are load-bearing, because real songs
# start with these words too:
#
#   "Greatest Love of All"    — allowing a trailing "of" swallowed it
#   "Top Gun Anthem"          — allowing "anthem" swallowed it
#   "The Best of Both Worlds" — safe, since "worlds" is not a collection noun
#   "Best I Ever Had"         — safe, no trailing collection noun at all
#
# A false positive here is worse than a false negative: it exempts a real
# ask from the relevance gate, which is the bug this whole module exists to
# prevent. So the pattern stays deliberately narrow — a station seed that
# slips through is merely gated, and `_looks_generic`/`_GENRE_MOOD_RE`
# already catch the rest.
# The SINGULAR track noun. Not a quality filter — it removes a BYPASS, so
# that "the billie jean song" is held to the relevance floor like any other
# named-track ask. Multilingual because the ask is: pt "a musica X",
# es "la cancion X". Grammar, not content: no artist or title appears here,
# so it generalises to every song ever recorded rather than to the ones I
# happened to look at.
# English only, deliberately. The first version included the pt/es nouns
# (musica / canción) and immediately broke "musicas brasileiras" — a
# Portuguese STATION ask — because Portuguese pluralises to "musicas" and a
# naive singular match cannot see that. Getting plural morphology right
# across five languages in one pattern is exactly the fragility that makes a
# rule stop generalising, so this covers only the case where the grammar is
# unambiguous and the harm is proven. A pt/es speaker asking "a musica X"
# still gets the (safe) open-ended treatment rather than a wrong autoplay.
_SINGULAR_TRACK_NOUN_RE = re.compile(r"\b(?:song|track)\b", re.IGNORECASE)

_SUPERLATIVE_SEED_RE = re.compile(
    r"^(?:top|best|greatest|popular|essential|classic|ultimate)"
    r"(?:\s+[\w']+){0,2}"
    r"\s+(?:hits|songs|tracks|classics|anthems)$",
    re.IGNORECASE,
)

# Tokens that carry no identifying information. Deliberately a closed set
# of articles and conjunctions, NOT a keyword list — anything domain-shaped
# here would quietly become an unmaintainable stopword lexicon.
_CONTENT_FREE = frozenset(
    {
        "the", "a", "an", "of", "and",
        "o", "os", "as", "um", "uma", "de", "da", "do", "e",
        "la", "el", "los", "las", "le", "les", "un", "une", "y",
        "der", "die", "das", "und",
    }
)


@dataclass(frozen=True)
class Relevance:
    """How well a result matches the query, on a bounded [0, 1] scale."""

    score: float
    tier: MatchTier
    coverage: float
    title_covered: float = 0.0
    """How much of the query the TITLE alone accounts for, [0, 1].

    WHY THIS IS SEPARATE FROM `score`
    =================================
    The score deliberately pools title and channel tokens, because the thing a
    user names may be either — "pink floyd" is a channel for one result and a
    title prefix for another. That pooling is correct and load-bearing: "play
    pink floyd" must match every track on that channel.

    But it makes an ARTIST match indistinguishable from a TITLE match, and for
    an ambiguous name those are different songs. Measured on production: "trem
    bala" is both Ana Vilela's song AND a band, so the band's uploads
    ("Se Não Valorizar", "Juliana") scored 1.00 on the channel alone — and the
    music player, which auto-plays its single answer, played one of them.

    Exposing WHERE the match came from lets each surface decide without
    changing the score every existing threshold is calibrated against:
      * the music player prefers a title hit when both are available, because
        naming a song is the common case and auto-playing the wrong one is the
        worst outcome it has;
      * "play pink floyd" is unaffected — nothing there competes with it.
    """


def _tokens(text: str) -> list[str]:
    """Normalised tokens. Reuses `identity.normalise`, which is the
    strongest folder in the music path — NFKD accent-folding plus decoration
    stripping, so "(Official Video)" and "[HD]" cannot satisfy a query token
    or dilute coverage."""
    return [t for t in identity.normalise(text).split() if t]


def _content_tokens(text: str) -> list[str]:
    toks = _tokens(text)
    meaningful = [t for t in toks if t not in _CONTENT_FREE]
    # A query that is ALL articles ("the the") keeps them rather than
    # becoming empty and unscoreable.
    return meaningful or toks


def _token_hit(token: str, haystack: set[str], cutoff: float) -> float:
    """1.0 for an exact hit, the best fuzzy ratio at or above `cutoff`,
    else 0.0."""
    if token in haystack:
        return 1.0
    if len(token) < _MIN_FUZZ_LEN:
        return 0.0
    best = 0.0
    for candidate in haystack:
        # A length gap wider than 3 is a different word, not a mispronounced
        # one; skipping those keeps the comparison cheap as well as correct.
        if len(candidate) < _MIN_FUZZ_LEN or abs(len(candidate) - len(token)) > 3:
            continue
        ratio = SequenceMatcher(None, token, candidate).ratio()
        if ratio > best:
            best = ratio
    return best if best >= cutoff else 0.0


def relevance_of(query: str, envelope: MediaEnvelope) -> Relevance:
    """Bounded [0, 1] match between a query and one result.

    Matches against the title AND the channel, because the thing a user
    names may be either: "pink floyd" is the channel for one result and the
    title prefix of another.
    """
    q_tokens = _content_tokens(query)
    if not q_tokens:
        return Relevance(0.0, "none", 0.0)

    title = envelope.title or ""
    channel = envelope.subtitle or ""
    hay_title = set(_tokens(title))
    hay_channel = set(_tokens(channel))
    hay = hay_title | hay_channel
    if not hay:
        return Relevance(0.0, "none", 0.0)

    cutoff = _SINGLE_TOKEN_FUZZ if len(q_tokens) == 1 else _TOKEN_FUZZ
    hits = [_token_hit(t, hay, cutoff) for t in q_tokens]
    coverage = sum(hits) / len(q_tokens)
    exact = all(h == 1.0 for h in hits)

    q_set = set(q_tokens)
    score = coverage

    # The query IS the artist — either the channel name or the "Artist - "
    # title prefix. That is the strongest signal available and outranks
    # partial title coverage.
    if hay_channel and q_set <= hay_channel:
        score = max(score, 0.95)
    if " - " in title:
        prefix = set(_tokens(title.split(" - ", 1)[0]))
        if prefix and q_set <= prefix:
            score = max(score, 0.95)

    # SONG TOKENS MUST MATCH THE TITLE.
    #
    # Pooling title and channel tokens let the artist name alone carry the
    # score: every track on the "Aphex Twin" channel scored 0.667 for
    # "Aphex Twin Xtal" — two of three tokens from the channel — so a
    # completely different song ("Alberto Balsalm") cleared the floor and
    # auto-played.
    #
    # When the query names an artist AND something else, that something
    # else is the song, and it has to appear in the TITLE. The artist part
    # is already accounted for by being on that artist's channel.
    #
    # Only applies when the channel genuinely explains part of the query —
    # otherwise this is a plain title match and the pooled score is right.
    if hay_channel and not q_set <= hay_channel:
        from_channel = {t for t in q_tokens if _token_hit(t, hay_channel, cutoff)}
        song_tokens = [t for t in q_tokens if t not in from_channel]
        if from_channel and song_tokens:
            title_hits = [_token_hit(t, hay_title, cutoff) for t in song_tokens]
            song_coverage = sum(title_hits) / len(song_tokens)
            # Cap at how well the SONG part matched. A right-artist,
            # wrong-song result is still worth showing (the artist is a
            # real signal), just never worth auto-playing.
            score = min(score, max(song_coverage, _WRONG_SONG_CEILING))

    score = min(1.0, score)

    if exact and coverage == 1.0:
        tier: MatchTier = "exact"
    elif coverage >= _STRONG_COVERAGE:
        tier = "strong"
    elif coverage >= _WEAK_COVERAGE:
        tier = "weak"
    else:
        tier = "none"

    # How much of the query the TITLE alone explains. Computed here rather
    # than by callers so there is ONE definition of "the title matched".
    title_hits = [_token_hit(t, hay_title, cutoff) for t in q_tokens]
    title_covered = sum(title_hits) / len(q_tokens)

    return Relevance(score, tier, coverage, title_covered)


def looks_open_ended(query: str) -> bool:
    """True when the query describes a VIBE rather than naming a thing.

    This is the distinction the whole gate depends on. "bohemian rhapsody"
    has one right answer and a wrong one is unforgivable. "best rock songs"
    has thousands of right answers and no expected title at all — relevance
    against any individual track is near zero by construction, so applying
    a floor there would empty every station.

    Reuses the intent module's regexes rather than restating them: both are
    already multilingual (samba / pagode / sertanejo / musica) and the
    genre matcher is deliberately anchored, so "punk" as a substring cannot
    hijack "Daft Punk". A second copy would drift from the original.
    """
    if not query:
        return False
    # Local import: intent imports nothing from discovery, but keeping this
    # lazy avoids adding a package-level edge between the two for one call.
    from hearqa_ai.intent.agent import _GENRE_MOOD_RE, _STATION_NOUN_RE

    cleaned = identity.normalise(query)
    if not cleaned:
        return False
    # A bare genre or mood IS the station ("jazz", "lofi", "pagode").
    if _GENRE_MOOD_RE.match(cleaned):
        return True
    # A station noun anywhere makes it open-ended ("best rock SONGS",
    # "lofi RADIO", "some MUSIC") — you cannot name one specific track and
    # still ask for "songs".
    #
    # ...except in the SINGULAR. "the billie jean song" names exactly one
    # track, and the shared _STATION_NOUN_RE matches `songs?`, so the bare
    # word "song" was silently exempting those asks from the relevance
    # floor. Caught live: "billie jean michael jackson song" auto-played
    # "Disco Biscuits Live at Tweeter Center" — relevance 0.00, the exact
    # wrong-song autoplay the floor exists to stop, waved through because
    # one word made the query look like a station.
    #
    # Plural stays open-ended, and the split is clean in both directions:
    # every "…songs" phrasing is a selection ("sad songs", "top songs
    # 2024"), every "…song" phrasing names one thing ("that song bohemian
    # rhapsody"). Fixed HERE rather than in _STATION_NOUN_RE because intent
    # ROUTING is right to treat both as music; only the relevance gate
    # cares whether one specific title is expected.
    if _STATION_NOUN_RE.search(cleaned) and not _SINGULAR_TRACK_NOUN_RE.search(cleaned):
        return True
    # A superlative phrase describes a SELECTION, not a title: "top hits",
    # "greatest hits", "best of the 80s". Radio builds seeds in exactly
    # these shapes (`_DEFAULT_STATION_SEEDS`, `f"top {tag} hits"`), and
    # "top hits" carries no station noun and is not a bare genre — so
    # without this it would be gated and every default station starved.
    return bool(_SUPERLATIVE_SEED_RE.match(cleaned))


def diversify(
    envelopes: list[MediaEnvelope], k: int = 3
) -> list[MediaEnvelope]:
    """Pick up to ``k`` results that are DIFFERENT SONGS, best first.

    When the ranker declines to guess, the user gets a short list to choose
    from — and that list is only useful if the options are genuinely
    distinct. Three uploads of the same wrong song is not a choice, it is
    the same wrong answer three times.

    Difference is measured on the SONG TITLE alone, deliberately NOT on
    `_song_key`. That key includes the artist, which is right for dedup —
    it keeps Adele's "Hello" apart from Lionel Richie's — but wrong here:
    the same song uploaded by an official channel, a lyrics channel and a
    remaster account yields three different keys and would fill all three
    slots with one song. That is the failure this function exists to
    prevent, so the looser comparison is the correct one.

    The cost is that a genuine cover by a different artist can be
    suppressed. Acceptable: someone who asked vaguely enough to reach this
    list is better served by three different songs than by three takes on
    one.
    """
    picked: list[MediaEnvelope] = []
    seen: set[str] = set()
    for env in envelopes:
        if len(picked) >= k:
            break
        key = _title_identity(env) if env.kind == "music" else ""
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        picked.append(env)
    return picked


def _title_identity(envelope: MediaEnvelope) -> str:
    """Normalised song title, with any "Artist - " prefix removed.

    `identity.normalise` already strips the decoration that makes
    the same song look like three ("(Official Video)", "[HD]",
    "Remastered"), so this only has to drop the artist prefix on top.
    """
    title = envelope.title or ""
    # TWO FIXES HERE, BOTH MEASURED, BOTH INVISIBLE BY READING.
    #
    # 1. SPLIT ONLY BEFORE THE FIRST BRACKET. A live upload carries a venue and
    #    a date in its parentheses — "Metallica: Nothing Else Matters (Santa
    #    Clara, CA - June 14, 2017)" — and that INNER " - " cut the title down
    #    to "june 14 2017". Two uploads of one recording folded to different
    #    keys and both filled a slot.
    #
    # 2. EVERY DASH A CHANNEL ACTUALLY USES. The separator was matched as an
    #    ASCII hyphen alone, so "Queen – Bohemian Rhapsody" (EN DASH, U+2013 —
    #    what YouTube's own official channel uses) kept its "Queen" prefix
    #    while "Queen - Bohemian Rhapsody" lost it. Same recording, two keys,
    #    both offered. A codepoint difference no amount of reading reveals.
    for dash in ("-", "–", "—"):
        sep = f" {dash} "
        head = title.split("(", 1)[0].split("[", 1)[0]
        if sep in head:
            title = title.split(sep, 1)[1]
            break
    return identity.normalise(title)


def best_relevance(
    queries: list[str], envelope: MediaEnvelope
) -> Relevance:
    """Best match across every reading of the utterance.

    Takes the MAXIMUM rather than the score for whichever reading retrieved
    the result: a result found via "raul" that perfectly matches "toca raul"
    is a perfect match, and the retrieval path is irrelevant to whether the
    user's ask was satisfied.
    """
    best = Relevance(0.0, "none", 0.0)
    for q in queries:
        r = relevance_of(q, envelope)
        if r.score > best.score:
            best = r
    return best
