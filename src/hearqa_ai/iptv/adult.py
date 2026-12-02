"""Adult-content detection — regex-LIGHT and Unicode-aware.

The mirror of the TV client's ``lib/adult.ts``. We classify on the provider's
category/group NAME (M3U ``group-title`` / Xtream ``category_name``) — the
universal signal — and use it to gate DISCOVERY (SafeSearch), never playback.

Why not a clever regex: an ASCII ``[a-z]`` class silently drops non-Latin text
and a substring match mis-flags innocent names (``sex`` inside ``Sussex``). So:
  1. fold (NFKD + drop combining marks + lowercase) — Unicode-safe;
  2. match a few SPECIFIC phrases by substring (unambiguous);
  3. split into WHOLE tokens and match a CONSERVATIVE set of unambiguous terms.

Keep in sync with ``hearqa-tv/src/lib/adult.ts``.
"""

from __future__ import annotations

import re
import unicodedata

# Specific multi-/special-char markers — safe as substrings.
_ADULT_PHRASES = (
    "+18", "18+", "21+", "+21", "xxx",
    "adults only", "adult only", "for adults", "only adults",
    "adultos", "adulto", "pour adultes", "para adultos", "solo adultos",
    "nur fur erwachsene", "fur erwachsene", "per adulti",
    # Japanese adult-section markers (kana/kanji are NFD-stable, so they survive _fold —
    # unlike Hangul/Devanagari, which decompose; see the folding note below).
    "アダルト", "成人向け", "18禁", "エロ",
)

# Unambiguous whole-word terms. Excludes ambiguous bare tokens (sex/sexy/18/21)
# — those only count inside _ADULT_PHRASES — so "Sex and the City"/"Sussex"/the
# year 2018 are never mis-flagged.
_ADULT_TOKENS = frozenset({
    "adult", "adults", "adulto", "adultos",
    "porn", "porno", "porns", "pornos",
    "erotic", "erotica", "erotico", "erotik", "erotique", "erotismo",
    "hardcore", "hentai", "milf", "fetish", "brazzers", "playboy",
    "nsfw", "xxx",
})

# Token split on any run of non-(letter/number). re.UNICODE keeps non-Latin
# letters intact (the opposite of an ASCII [a-z] class) — a simple, predictable
# split, not a clever matcher.
_SPLIT = re.compile(r"[^\w]+", re.UNICODE)


def _fold(text: str) -> str:
    """NFKD + drop combining marks (category Mn) + lowercase. Unicode-safe."""
    decomposed = unicodedata.normalize("NFKD", text)
    no_marks = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return no_marks.lower()


def is_adult(category_or_group: str | None) -> bool:
    """True when a category/group name denotes adult content."""
    if not category_or_group:
        return False
    folded = _fold(category_or_group)
    if any(p in folded for p in _ADULT_PHRASES):
        return True
    return any(tok and tok in _ADULT_TOKENS for tok in _SPLIT.split(folded))
