"""Extended-M3U playlist parser — Python port of the frontend version.

Handles the channel-list flavour:
    #EXTINF:<duration> tvg-id="..." tvg-logo="..." group-title="...",Name
    <stream url>

Drops HLS-specific tags (#EXT-X-*) silently. Resilient to malformed
entries — a bad #EXTINF doesn't break the rest of a 50k-line playlist
(matters for community-maintained iptv-org lists).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

# Attribute scanner tolerant of real-world variance: double OR single quotes,
# and key names with dashes or underscores. Keys are normalized (lowercased,
# underscores → dashes) so `tvg_logo`, `TVG-LOGO`, `tvg-logo` all collapse to
# one. Value comes from whichever quote group matched.
_ATTR_RE = re.compile(r'([\w-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')


def _first(attrs: dict[str, str], *keys: str) -> str:
    """First non-empty value among alias keys (already normalized)."""
    for k in keys:
        v = attrs.get(k)
        if v and v.strip():
            return v.strip()
    return ""


@dataclass(slots=True)
class IptvChannel:
    """One channel from an M3U playlist.

    tvgId is the EPG join key — channels without one can't carry
    programme data. Caller decides whether to hide them or surface them
    as "no EPG."
    """

    tvg_id: str
    name: str
    logo: str | None
    group: str
    country: str | None
    language: str | None
    url: str
    # Container/protocol inferred from the URL ("hls" | "ts" | "dash" | "unknown").
    # Lets the TV (AVPlay) be told the streaming type instead of guessing — a
    # classic cause of audio-only / failed prepare on the wrong guess.
    stream_format: str = "unknown"
    # Alternate stream URLs for the SAME channel (duplicate playlist entries =
    # different qualities/servers). Kept as fallbacks so the player can fail over
    # when the primary feed dies — the reliability win for weak sources.
    alt_urls: list[str] = field(default_factory=list)
    # Catch-up / replay TV (Xtream only): whether the provider keeps an archive of
    # past programmes for this channel + how many days back, plus the raw stream id
    # needed to build a timeshift URL. None/0 for plain M3U (no catch-up).
    stream_id: str | None = None
    tv_archive: bool = False
    tv_archive_days: int = 0


def infer_stream_format(url: str) -> str:
    """Best-effort container/protocol from a stream URL's path/extension."""
    u = (url or "").lower().split("?", 1)[0]
    if u.endswith(".m3u8") or u.endswith(".m3u") or "/hls/" in u:
        return "hls"
    if u.endswith(".mpd"):
        return "dash"
    if u.endswith(".ts"):
        return "ts"
    return "unknown"


def parse_m3u(text: str) -> list[IptvChannel]:
    """Parse an extended-M3U body into channels. Returns [] for an empty
    or malformed file (never raises)."""
    return list(iter_m3u_channels(text))


def iter_m3u_channels(text: str) -> Iterator[IptvChannel]:
    """Streaming variant — yields channels one at a time so the caller
    can write to DynamoDB BatchPut without holding the full list in
    memory. Critical for 50k-line iptv-org playlists on a Lambda's
    250 MB cap."""
    pending: dict[str, str] | None = None
    # Some playlists carry the group on a separate `#EXTGRP:` line that precedes
    # the #EXTINF instead of a `group-title` attribute — remember it.
    ext_group: str = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTM3U"):
            continue
        if line.startswith("#EXTINF"):
            pending = _parse_extinf(line)
            continue
        if line.startswith("#EXTGRP"):
            # `#EXTGRP:News` — applies to the next channel if it has no group.
            ext_group = line.split(":", 1)[1].strip() if ":" in line else ""
            continue
        if line.startswith("#"):
            # Unknown tag (HLS #EXT-X-*, #KODIPROP, #EXTVLCOPT user-agent…) — skip.
            continue
        if pending is None:
            # URL line without a preceding EXTINF — malformed entry.
            continue
        yield IptvChannel(
            tvg_id=pending.get("tvg_id", ""),
            name=pending.get("name", "Unknown"),
            logo=pending.get("logo"),
            group=pending.get("group") or ext_group,
            country=pending.get("country"),
            language=pending.get("language"),
            url=line,
            stream_format=infer_stream_format(line),
        )
        pending = None
        ext_group = ""


def _parse_extinf(line: str) -> dict[str, str]:
    """Parse a `#EXTINF:` line into a flat attribute dict."""
    comma = line.find(",")
    head = line[:comma] if comma >= 0 else line
    tail = line[comma + 1:].strip() if comma >= 0 else ""

    attrs: dict[str, str] = {}
    for match in _ATTR_RE.finditer(head):
        # Normalize the key: lowercase + underscores→dashes, so tvg_logo /
        # TVG-LOGO / tvg-logo all map to one. Value = whichever quote matched.
        key = match.group(1).lower().replace("_", "-")
        attrs[key] = match.group(2) if match.group(2) is not None else (match.group(3) or "")

    # Each field accepts the common provider aliases (deterministic + instant —
    # far more reliable than asking an LLM to read structured key=value pairs).
    country = _first(attrs, "tvg-country", "tvg-countries", "country").upper()[:2] or None
    return {
        "tvg_id": _first(attrs, "tvg-id", "tvg-chno-id", "channel-id"),
        # Display name: the text after the comma is the canonical channel name in
        # the M3U spec; fall back to tvg-name only if the tail is empty.
        "name": (tail or _first(attrs, "tvg-name", "tvg-title") or "Unknown").strip(),
        "logo": _first(attrs, "tvg-logo", "logo", "tvg-logo-small") or None,
        "group": _first(attrs, "group-title", "group"),
        "country": country,
        "language": _first(attrs, "tvg-language", "tvg-lang", "language") or None,
    }


def dedupe_by_tvg_id(channels: Iterable[IptvChannel]) -> list[IptvChannel]:
    """Drop duplicate channels (same tvg_id + URL). Some community
    playlists list the same channel multiple times under different
    group-titles; first occurrence wins."""
    seen: set[tuple[str, str]] = set()
    out: list[IptvChannel] = []
    for ch in channels:
        key = (ch.tvg_id, ch.url)
        if key in seen:
            continue
        seen.add(key)
        out.append(ch)
    return out


_MAX_ALTS = 6


def _norm_name(name: str) -> str:
    # Unicode-SAFE dedup key. The old ascii-only [^a-z0-9] strip deleted every
    # Cyrillic/Arabic/CJK letter → distinct non-Latin channels collapsed to the
    # same "" key and got wrongly merged (data loss). NFKD + drop combining marks
    # keeps Latin output identical ("Globo RJ" → "globorj") while preserving
    # non-Latin letters; [\W_] with re.UNICODE strips only true separators.
    decomposed = unicodedata.normalize("NFKD", name or "")
    folded = "".join(c for c in decomposed if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"[\W_]+", "", folded, flags=re.UNICODE)


def _merge_key(ch: IptvChannel) -> tuple:
    # tvg-id is the reliable identity; without one, merge multi-quality variants
    # by normalized name + group (conservative — different groups stay separate,
    # so distinct channels that share a name aren't wrongly merged). VOD/movie
    # entries have unique names → unique keys → never merged.
    if ch.tvg_id:
        return ("id", ch.tvg_id)
    return ("nm", _norm_name(ch.name), ch.group or "")


def merge_variants(channels: Iterable[IptvChannel]) -> list[IptvChannel]:
    """Collapse duplicate entries for the SAME channel into ONE channel that
    carries the others as ``alt_urls`` fallbacks.

    Real playlists (especially Xtream ``m3u_plus``) list a channel several times
    for different qualities/servers. Treated as duplicates-to-drop that's lost
    reliability; treated as fallbacks it's the recovery path when a feed dies —
    and it also yields a clean list (no 10× "Globo") + unique storage keys
    (fixes the BatchWriteItem duplicate-key crash) + far fewer rows to write.
    First occurrence is the primary; order preserved."""
    by_key: dict[tuple, IptvChannel] = {}
    order: list[tuple] = []
    for ch in channels:
        key = _merge_key(ch)
        cur = by_key.get(key)
        if cur is None:
            by_key[key] = ch
            order.append(key)
            continue
        # Same channel, a different URL → keep it as a fallback.
        if ch.url and ch.url != cur.url and ch.url not in cur.alt_urls and len(cur.alt_urls) < _MAX_ALTS:
            cur.alt_urls.append(ch.url)
    return [by_key[k] for k in order]
