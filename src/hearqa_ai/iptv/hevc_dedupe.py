"""Live-channel H.265 duplicate folding — the LIVE-TV counterpart to vod_dedupe.py
(which only handles movies/series and is untouched by this module).

Many Xtream sources carry the SAME live channel twice: a plain entry (H.264 —
decodes fast on every panel) and an explicitly "H265"-tagged sibling (HEVC — heavier
to decode, so first-frame is slower on an entry-level TV panel even when HEVC IS
supported by the panel; see hearqa-tv's learned per-device codec-caps). Today both
show up as two independent, unrelated channels in the list — whichever one the user
(or the UI's default focus) lands on first is what plays, and if that's the H265
one, an otherwise-easy channel first-frames slower than it needs to for no reason:
the H.264 sibling is right there, just never preferred.

This finds those pairs (same source, same base name once the codec token is
stripped) and folds the HEVC one INTO the H.264 sibling's fallback chain: the H.264
entry becomes the one visible/selectable channel, and the HEVC URL is appended as a
LAST-resort fallback (never fully discarded — a codec/feed failure on the H.264 side
can still fail over to it). A channel with no non-HEVC sibling is left completely
untouched — this only ever reduces/reorders duplication, never removes a channel
that has no alternative.
"""
from __future__ import annotations

import re
from typing import Protocol

# Deliberately narrower than enrichment/normalize.py's full quality-tag stripper
# (which also strips HD/SD/4K/language tags for VOD title matching). Stripping more
# here risks folding channels that are genuinely different, intentionally separate
# offerings (e.g. a provider listing both an SD and an HD rendition on purpose).
# H.264-vs-H.265 naming duplicates of the identical feed are the one well-understood,
# safe-to-merge case this targets.
_CODEC_TOKEN_RE = re.compile(r"[\s._-]*\b(h\.?265|hevc|x265|h\.?264|x264|avc)\b[\s._-]*", re.IGNORECASE)
_HEVC_TOKEN_RE = re.compile(r"\b(h\.?265|hevc|x265)\b", re.IGNORECASE)
_MULTISPACE_RE = re.compile(r"\s{2,}")


def is_hevc_tagged(name: str) -> bool:
    """True when the channel's NAME explicitly advertises HEVC/H.265 — a labeling
    convention some providers use, not a real codec probe (source_probe.py already
    does the real per-stream sniff elsewhere for playback decisions)."""
    return bool(_HEVC_TOKEN_RE.search(name or ""))


def base_name(name: str) -> str:
    """Channel name with the codec token removed + whitespace collapsed — the pairing
    key between an H.264 entry and its H265-tagged sibling."""
    stripped = _CODEC_TOKEN_RE.sub(" ", name or "")
    return _MULTISPACE_RE.sub(" ", stripped).strip().casefold()


class _Channel(Protocol):
    """Structural shape this module needs — matches router.py's ChannelRow without
    importing it (keeps this module import-cycle-free and independently testable)."""
    name: str
    url: str
    proxied_url: str | None
    alt_urls: list[str]


def fold_hevc_duplicates(channels: list[_Channel]) -> list[_Channel]:
    """Return a NEW list: every H265-tagged channel that has a non-HEVC sibling with
    the same base name is removed as a standalone entry, and its URL + alt_urls are
    appended (deduped, order preserved) to the sibling's alt_urls — a last-resort
    fallback, since the H.264 primary already plays and is cheaper to decode. Live-TV
    only; VOD (movies/series) never reaches this function."""
    non_hevc_by_key: dict[str, _Channel] = {}
    for c in channels:
        if c.name and not is_hevc_tagged(c.name):
            non_hevc_by_key.setdefault(base_name(c.name), c)

    out: list[_Channel] = []
    for c in channels:
        if c.name and is_hevc_tagged(c.name):
            primary = non_hevc_by_key.get(base_name(c.name))
            if primary is not None and primary is not c:
                for cand in [c.url, c.proxied_url, *c.alt_urls]:
                    if cand and cand != primary.url and cand != primary.proxied_url and cand not in primary.alt_urls:
                        primary.alt_urls.append(cand)
                continue  # folded — not a standalone entry in the output
        out.append(c)
    return out
