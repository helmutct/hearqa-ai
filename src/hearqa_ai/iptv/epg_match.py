"""Normalized channel ↔ EPG matching — the country-agnostic auto-fix.

A playlist's ``tvg-id`` and an EPG's ``<channel id>`` frequently describe the
same channel with different *formatting*: spaces vs none, accents, an HD/SD
suffix, a trailing country code, case. Exact string matching then attaches no
guide even though both sides clearly mean "Band Amazonas". This module bridges
that with a deterministic normalization key so a country EPG attaches to a
country playlist **without any user interaction**, and the same logic works for
every country (the quirks differ per country — accents in BR/PT, etc. — but the
normalization handles them uniformly).

Design (resolution tiers, strongest first — exact always wins so we never
mis-attach when ids already agree):
1. **exact** — playlist tvg-id == an EPG ``<channel id>``.
2. **norm** — normalized id/name string-equality (spaces/accents/HD/country).
3. **fuzzy** — SequenceMatcher similarity ≥ threshold (catches near-misses the
   exact-normalized key can't, e.g. ``"Globo RJ"`` ↔ ``"Globo Rio de Janeiro"``).
   Conservative cutoff (≈0.86) so we never attach a wrong guide.

Tiers 1-2 are pure/deterministic; tier 3 is deterministic similarity (no I/O).
An optional LLM tier for the remaining long tail lives in ``epg_llm_match.py``.

Example: globetvapp EPG ``"Band Amazonas.br"`` ↔ playlist tvg-id
``"BandAmazonas.br"`` or tvg-name ``"Band Amazonas"`` → all normalize to
``"bandamazonas"`` → matched.
"""

from __future__ import annotations

import difflib
import re
import unicodedata

# Quality / variant tokens that shouldn't affect identity matching.
_QUALITY_RE = re.compile(
    r"\b(fhd|uhd|hd|sd|4k|8k|h265|h264|hevc|hq|alt|alt\d|backup|alternate|raw)\b"
)
_COUNTRY_SUFFIX_RE = re.compile(r"\.[a-z]{2,3}$")  # ".br", ".us", ".uk"…
# Split/strip on NON-word runs (re.UNICODE → \w keeps non-Latin letters), NOT an
# ASCII [^a-z0-9] class. The old class silently deleted Cyrillic/Arabic/CJK names
# → empty key → those sources' guides could never match. For ASCII text this is
# identical (both split on space/punctuation), so Latin matching is unchanged.
_NONALNUM_RE = re.compile(r"[\W_]+", re.UNICODE)


def _fold(value: str) -> str:
    """Lowercase + accent-fold, Unicode-SAFE. NFKD decomposes, then we drop only
    combining marks (category Mn) — so Latin "São.br" → "sao.br" exactly as the old
    ascii-ignore did (its 100% matches are preserved), while non-Latin letters
    (which have no ASCII form) SURVIVE instead of being deleted to nothing."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn").lower()

# Quality / junk tokens dropped when reducing a name to its identity "core".
_QUALITY_TOKENS = frozenset({
    "fhd", "uhd", "hd", "sd", "4k", "8k", "h265", "h264", "hevc", "hq",
    "alt", "backup", "alternate", "raw", "local",
})
# Shortest core we'll trust for a suffix-containment match. 3 keeps real
# broadcaster acronyms (SBT, RBC, CNN, BBC) while rejecting 1-2 char noise.
_MIN_CORE_LEN = 3


def core_tokens(value: str) -> tuple[str, ...]:
    """Identity TOKENS for a channel name: country-strip → ascii → split into
    word tokens → drop quality tokens AND standalone single-char tokens. The
    single-char drop rescues real-world junk like the YouTube marker "SBT Ⓨ"
    (NFKD turns Ⓨ into "Y" → tokens ("sbt",) not ("sbt","y")). Returns a tuple so
    the containment tier can match on TOKEN boundaries (precise) rather than raw
    substrings (which would wrongly match "sbt" inside "esportesbt")."""
    if not value:
        return ()
    s = _fold(value).strip()
    s = _COUNTRY_SUFFIX_RE.sub("", s)
    toks = [t for t in _NONALNUM_RE.split(s) if t]
    return tuple(t for t in toks if len(t) > 1 and t not in _QUALITY_TOKENS)


def norm_core(value: str) -> str:
    """The joined form of :func:`core_tokens` (kept for callers/tests that want a
    single string key)."""
    return "".join(core_tokens(value))


def norm_key(value: str) -> str:
    """Normalize a channel id / name to a match key.

    Lowercase → strip accents (NFKD) → drop a trailing country code → drop
    quality tokens → strip all non-alphanumerics. Returns "" for empty/garbage.
    """
    if not value:
        return ""
    s = _fold(value).strip()
    s = _COUNTRY_SUFFIX_RE.sub("", s)
    s = _QUALITY_RE.sub(" ", s)
    s = _NONALNUM_RE.sub("", s)
    return s


class EpgIndex:
    """Index of an EPG's channels for exact + normalized resolution."""

    def __init__(self) -> None:
        self.exact: set[str] = set()
        self._by_id_norm: dict[str, str] = {}
        self._by_name_norm: dict[str, str] = {}
        # Combined norm-key → channel_id for the fuzzy tier (ids + names).
        self._norm_to_id: dict[str, str] = {}
        # Per-channel core TOKENS (country-stripped, junk-dropped) for the
        # containment tier: (channel_id, id_tokens, name_tokens). A list because
        # containment is a scan, not a dict lookup — EPGs are ≤ a few thousand.
        self._cores: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []

    def add(self, channel_id: str, display_name: str | None = None) -> None:
        if not channel_id:
            return
        self.exact.add(channel_id)
        nk = norm_key(channel_id)
        if nk:
            # First writer wins → deterministic across refreshes.
            self._by_id_norm.setdefault(nk, channel_id)
            self._norm_to_id.setdefault(nk, channel_id)
        if display_name:
            nn = norm_key(display_name)
            if nn:
                self._by_name_norm.setdefault(nn, channel_id)
                self._norm_to_id.setdefault(nn, channel_id)
        self._cores.append((channel_id, core_tokens(channel_id), core_tokens(display_name or "")))

    def __bool__(self) -> bool:
        return bool(self.exact)

    def resolve(self, tvg_id: str | None, name: str | None = None) -> str | None:
        """Return the EPG channel id this playlist channel maps to, or None.

        Order: exact tvg-id → normalized tvg-id (vs ids, then vs names) →
        normalized name (vs ids, then vs names). Pure/deterministic (no fuzzy)."""
        channel_id, _ = self.resolve_tiered(tvg_id, name, enable_fuzzy=False)
        return channel_id

    def resolve_fuzzy(
        self, tvg_id: str | None, name: str | None = None, threshold: float = 0.86,
    ) -> str | None:
        """Similarity match (SequenceMatcher ≥ threshold) — the near-miss tier.

        Only meaningful AFTER exact/normalized miss. Uses
        ``difflib.get_close_matches`` (quick-ratio prefiltered) so it stays cheap
        even on large EPGs. Conservative cutoff so a wrong guide is never
        attached. Returns the best EPG channel id, or None."""
        candidates = list(self._norm_to_id.keys())
        if not candidates:
            return None
        best_id: str | None = None
        best_score = threshold
        for q in (norm_key(tvg_id or ""), norm_key(name or "")):
            if not q:
                continue
            close = difflib.get_close_matches(q, candidates, n=1, cutoff=threshold)
            if not close:
                continue
            score = difflib.SequenceMatcher(None, q, close[0]).ratio()
            if score >= best_score:
                best_score = score
                best_id = self._norm_to_id.get(close[0])
        return best_id

    def resolve_contains(
        self, tvg_id: str | None, name: str | None = None,
    ) -> str | None:
        """Containment tier — the playlist channel's identity tokens are a
        TOKEN-suffix of an EPG channel's tokens. High-precision fix for
        region/headend prefixes: ``São.Paulo/SP..Record.News`` → tokens
        ``(sao,paulo,sp,record,news)`` has the playlist's ``(record,news)`` as a
        trailing token run. Token-boundary (not raw substring) matching means
        ``(sbt,)`` matches ``(...,sbt)`` but NOT a single token ``esportesbt`` —
        so it can't mis-fire on embedded substrings. Precision guards:
          - needle must total ≥ ``_MIN_CORE_LEN`` chars (no 1-2 char noise);
          - among EPG matches, the one with the FEWEST leading extra tokens wins
            (closest to the needle); a single-token needle that is itself a whole
            EPG token-run is the strongest;
          - if the best match is AMBIGUOUS (two different channels equally close),
            we refuse rather than guess wrong.
        Returns the EPG channel id, or None."""
        needle_sets: list[tuple[str, ...]] = []
        for raw in (core_tokens(tvg_id or ""), core_tokens(name or "")):
            if raw:
                needle_sets.append(raw)
                # "TV " is cosmetic in many markets (playlist "TV Cultura" vs EPG
                # "Cultura") — also try the run with a leading "tv" token dropped.
                if len(raw) >= 2 and raw[0] == "tv":
                    needle_sets.append(raw[1:])
        # De-dup + length guard (sum of token chars).
        needles = {n for n in needle_sets if sum(len(t) for t in n) >= _MIN_CORE_LEN}
        if not needles:
            return None
        # Collect every token-suffix match as (leading_extra, haystack_tokens, id).
        matches: list[tuple[int, tuple[str, ...], str]] = []
        for cid, id_tokens, name_tokens in self._cores:
            for hay in (id_tokens, name_tokens):
                if not hay:
                    continue
                for nd in needles:
                    n = len(nd)
                    if n and len(hay) >= n and hay[len(hay) - n:] == nd:
                        matches.append((len(hay) - n, hay, cid))
        if not matches:
            return None
        # Closest = fewest leading (region/prefix) tokens.
        min_extra = min(m[0] for m in matches)
        top = [m for m in matches if m[0] == min_extra]
        # Genuine ambiguity (DIFFERENT channels equally close) → refuse to guess.
        # HD/SD/variant duplicates of the SAME channel share the same token tuple,
        # so they don't count as ambiguous — we just pick one deterministically.
        if len({m[1] for m in top}) > 1:
            return None
        return sorted(top, key=lambda m: (len(m[2]), m[2]))[0][2]

    def resolve_tiered(
        self,
        tvg_id: str | None,
        name: str | None = None,
        *,
        enable_fuzzy: bool = False,
        fuzzy_threshold: float = 0.86,
    ) -> tuple[str | None, str | None]:
        """Resolve and report WHICH tier matched (for coverage diagnostics).

        Returns ``(channel_id, method)`` where method ∈
        {"exact","norm","contains","fuzzy",None}. Order is strongest-first so we
        never mis-attach when a cleaner tier already agreed."""
        if tvg_id and tvg_id in self.exact:
            return tvg_id, "exact"
        if tvg_id:
            nk = norm_key(tvg_id)
            if nk:
                hit = self._by_id_norm.get(nk) or self._by_name_norm.get(nk)
                if hit:
                    return hit, "norm"
        if name:
            nn = norm_key(name)
            if nn:
                hit = self._by_id_norm.get(nn) or self._by_name_norm.get(nn)
                if hit:
                    return hit, "norm"
        # Containment (region/headend prefix) — deterministic, high precision.
        hit = self.resolve_contains(tvg_id, name)
        if hit:
            return hit, "contains"
        if enable_fuzzy:
            hit = self.resolve_fuzzy(tvg_id, name, fuzzy_threshold)
            if hit:
                return hit, "fuzzy"
        return None, None


__all__ = ["EpgIndex", "norm_key"]
