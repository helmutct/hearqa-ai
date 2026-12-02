"""Deterministic title cleanup — the cheap, reliable first pass of matching.

Turns a messy playlist/VOD title into (clean_title, year) for a TMDB search, and
flags strings that are clearly NOT titles (live channels) so we never waste a
lookup — or worse, force a wrong match. The guiding rule everywhere: prefer NO
match over a WRONG match.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

# Junk tokens common in VOD provider names — quality, codecs, language, source tags.
_QUALITY_RE = re.compile(
    r"\b(4k|uhd|fhd|hd|sd|2160p?|1080p?|720p?|480p?|h\.?265|hevc|h\.?264|x265|x264|"
    # bare codec numbers (mangled "H 264"/"HDL 264") — never a real title, unlike
    # small sequel numbers/years which stay (264/265 are 3-digit, not year-shaped)
    r"264|265|"
    # source / rip / codec tags (common on provider VOD names — dedup variants of one work)
    r"hdtv|hdrip|web-?rip|webrip|hdcam|hd-?ts|cam-?rip|dvdscr|dvdscreener|xvid|divx|"
    r"remux|aac|ac-?3|dts|hdl|hq|"
    r"hdr|10bit|web-?dl|bluray|blu-?ray|bdrip|dvdrip|dual|dublado|legendado|leg|dub|nacional|"
    r"ptbr|pt-br|pt|en|us|br)\b",
    re.IGNORECASE,
)
_BRACKET_RE = re.compile(r"\[[^\]]*\]")          # [Geo-blocked], [Not 24/7]
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_SXXEYY_RE = re.compile(r"\bS\d{1,2}\s?E\d{1,3}\b", re.IGNORECASE)
_SEP_RE = re.compile(r"[._]+")
_PAREN_RE = re.compile(r"\([^)]*\)")
_MULTISPACE_RE = re.compile(r"\s{2,}")

# STRUCTURAL markers that a string is a live CHANNEL, not a title — skip enrichment.
# Universal/multilingual indicators ONLY, never country-specific broadcaster brands:
# a hand-list of one market's channels (globo/sbt/sportv…) is exactly the overfitting
# to avoid. A real channel that slips through is still caught by the confidence gate +
# LLM judge in matcher.resolve (missing > wrong), so this is a cheap COST fast-path,
# not the correctness boundary — keeping it brand-free works for any source, any region.
_CHANNEL_HINTS = re.compile(
    r"\b(pluto\s?tv|samsung\s?tv|xumo|canal|channel|cha[iî]ne|kanal|"
    r"tv\s?ao\s?vivo|ao\s?vivo|en\s?vivo|en\s?directo|live\s?tv|24\s?/?\s?7|24x7)\b",
    re.IGNORECASE,
)


def extract_year(raw: str) -> str | None:
    """The last plausible 4-digit year in the string (titles put it after the name)."""
    years = _YEAR_RE.findall(raw)
    return years[-1] if years else None


def normalize_title(raw: str) -> tuple[str, str | None]:
    """(clean_title, year) for the cheap Tier-1 search. Strips brackets/parens,
    year, SxxEyy, quality/codec/language tokens, separators; collapses whitespace.

    Deliberately SIMPLE: this is only the fast path. When it over-strips (e.g. a
    title that IS a year), Tier-2's LLM judge — which sees the RAW title — catches
    it, so we don't pile on brittle per-case regex rules here."""
    year = extract_year(raw)
    s = _BRACKET_RE.sub(" ", raw)
    s = _PAREN_RE.sub(" ", s)
    s = _SXXEYY_RE.sub(" ", s)
    s = _SEP_RE.sub(" ", s)
    if year:
        s = re.sub(rf"\b{year}\b", " ", s)
    s = _QUALITY_RE.sub(" ", s)
    s = _MULTISPACE_RE.sub(" ", s).strip(" -|:")
    return s.strip(), year


def light_clean(raw: str) -> str:
    """A GENTLE clean for the Tier-2 search query: strip only the technical noise
    (quality/codec/language tags, brackets, separators) but KEEP numbers/years and
    the rest of the title intact — so '2067', '2001 Uma Odisseia', '65 Ameaça
    Pré-Histórica' survive for the LLM judge to match. No year stripping, no
    per-title special cases."""
    s = _BRACKET_RE.sub(" ", raw)
    s = _PAREN_RE.sub(" ", s)
    s = _SXXEYY_RE.sub(" ", s)
    s = _SEP_RE.sub(" ", s)
    s = _QUALITY_RE.sub(" ", s)
    return _MULTISPACE_RE.sub(" ", s).strip(" -|:")


def dedupe_key(name: str) -> str:
    """A stable key for collapsing duplicate VOD entries of the SAME work — strips
    quality/language tags (so '2067', '2067 LEG', '2067 1080p' collapse) but keeps
    the title's numbers/year (so distinct works like '2067' vs '2012' stay apart).
    Lower-cased. NOT an identity claim — just safe grouping."""
    s = _BRACKET_RE.sub(" ", name.lower())
    s = _PAREN_RE.sub(" ", s)
    s = _QUALITY_RE.sub(" ", s)
    return _MULTISPACE_RE.sub(" ", s).strip(" -|:")


# Distinguishing tag → human label, so a duplicate set surfaces as a real CHOICE
# (Dubbed / Subtitled / 4K) rather than being silently dropped. Multilingual so
# it's source-agnostic, not tuned to one provider's convention.
_VERSION_LABELS = {
    "leg": "Subtitled", "legendado": "Subtitled", "sub": "Subtitled", "subbed": "Subtitled",
    "subtitled": "Subtitled", "vose": "Subtitled", "vostfr": "Subtitled", "leg.": "Subtitled",
    "dub": "Dubbed", "dublado": "Dubbed", "dubbed": "Dubbed", "nacional": "Dubbed",
    "dual": "Dual audio", "latino": "Latin Spanish", "lat": "Latin Spanish",
    "castellano": "Castilian", "original": "Original",
    "4k": "4K", "uhd": "4K", "2160p": "4K", "fhd": "Full HD", "1080p": "Full HD",
    "1080": "Full HD", "hd": "HD", "720p": "HD", "720": "HD", "sd": "SD",
}


def version_label(name: str) -> str:
    """The friendly label that distinguishes a duplicate ('2067 LEG' → 'Subtitled',
    '2067 4K' → '4K'). Reads the quality/language tags the dedupe_key stripped;
    returns '' when there's nothing distinguishing (a plain duplicate)."""
    found: list[str] = []
    seen: set[str] = set()
    for tok in _QUALITY_RE.findall(name.lower()):
        lab = _VERSION_LABELS.get(tok)
        if lab and lab not in seen:
            seen.add(lab)
            found.append(lab)
    return " · ".join(found)


def looks_like_channel(raw: str) -> bool:
    """A live channel (e.g. 'Pluto TV Cine Terror', 'Globo RJ') — not a title."""
    return bool(_CHANNEL_HINTS.search(raw or ""))


def title_similarity(a: str, b: str) -> float:
    """0–1 similarity of two normalized titles (stdlib, no dep)."""
    return SequenceMatcher(None, (a or "").lower().strip(), (b or "").lower().strip()).ratio()
