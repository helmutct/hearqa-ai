"""Internet Archive Search API provider.

Free, no API key required. Catalog includes:
  - Public-domain feature films (movies)
  - LibriVox audiobook mirrors
  - Live music archive (concert recordings, CC-licensed)
  - Public-domain shorts + documentaries

Search via `https://archive.org/advancedsearch.php`. For playback we
use the direct file URL (`https://archive.org/download/{id}/{file}`)
which serves MP4 / MP3 with normal `Accept-Ranges` so the existing
DirectFileAdapter on the frontend handles streaming.

Why we resolve the file name in a second call:
  - The search endpoint returns identifier + metadata only.
  - For each result we need ONE direct-streamable file URL. We call
    the /metadata/{id} endpoint to list files + pick the first
    MP4 (movie) / MP3 (audiobook / music).
  - This is the canonical IA pattern; a single search call can't
    return the playable URL because IA items contain multiple files.

The /metadata call is hashed + capped (≤ 5 per fan-out) so the API
isn't overwhelmed. Failures fall through silently — IA results without
a resolvable file URL are dropped.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from hearqa_ai.home.schemas import CaptionTrack, MediaEnvelope, MediaKind, ProviderRef
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

SEARCH_BASE = "https://archive.org/advancedsearch.php"
METADATA_BASE = "https://archive.org/metadata"
DOWNLOAD_BASE = "https://archive.org/download"
IA_PROVIDER = ProviderRef(id="internet-archive", label="Internet Archive")

# Which IA mediatypes we accept. ETREE = live concerts; movies = feature
# films + shorts; audio = music + audiobooks + spoken-word.
ACCEPT_MEDIATYPES = {"movies", "audio", "etree"}


# IA collections that are SPOKEN WORD, not music. The `audio` mediatype
# covers music, audiobooks, radio drama, lectures and podcasts alike, so
# without this everything that isn't obviously an audiobook was labelled
# "music" — and a music search could hand back a radio play.
#
# Measured live: asking for "80s music" played "Dragnet the 50's radio
# show", with "The Six Shooter" as an alternative. Both are 1950s radio
# dramas. Nothing downstream could catch it: the non-music filter reads
# YouTube's categoryId, which an Internet Archive item simply does not
# have, and the title carries no marker a pattern could find.
#
# Collection membership is IA's OWN metadata rather than a guess about
# the title, so it stays correct for titles in any language.
_SPOKEN_WORD_COLLECTIONS = frozenset({
    "oldtimeradio",
    "radioprograms",
    "podcasts",
    "audio_bookspoetry",
    "librivoxaudio",
    "audio_news",
    "audio_religion",
    "audio_podcast",
    "lecture",
    "opensource_audio_lectures",
})


def _mediatype_to_kind(
    mediatype: str, title: str, collections: list[str] | str | None = None
) -> MediaKind:
    """Map an IA item to the kind a listener would call it.

    `collections` is authoritative when present — a title heuristic cannot
    tell a radio drama from a song, and IA already knows the answer.
    """
    if mediatype == "movies":
        return "movie"
    if isinstance(collections, str):
        collections = [collections]
    if collections and _SPOKEN_WORD_COLLECTIONS.intersection(
        c.lower() for c in collections if isinstance(c, str)
    ):
        return "audiobook"
    if "audiobook" in title.lower() or "librivox" in title.lower():
        return "audiobook"
    return "music"


def _pick_playable_file(files: list[dict[str, Any]], kind: MediaKind) -> str | None:
    """Pick one direct-streamable file from an IA item's manifest.

    Preference:
      - movie / video : highest-quality MP4 (h264 stream the browser plays)
      - audiobook / music : first MP3 (LibriVox standard format)
    """
    if kind == "movie":
        mp4s = [f for f in files if (f.get("format") or "").startswith("h.264") or (f.get("name") or "").lower().endswith(".mp4")]
        if not mp4s:
            return None
        # Pick the biggest (assumed highest-quality master vs derivative)
        mp4s.sort(key=lambda f: int(f.get("size") or 0), reverse=True)
        return mp4s[0].get("name")
    # audiobook / music
    mp3s = [f for f in files if (f.get("name") or "").lower().endswith(".mp3")]
    if mp3s:
        return mp3s[0].get("name")
    return None


# Map common IA subtitle filename language hints → ISO 639-1.
_LANG_HINTS = {
    "english": "en", "eng": "en", "en": "en",
    "spanish": "es", "espanol": "es", "spa": "es", "es": "es",
    "portuguese": "pt", "portugues": "pt", "por": "pt", "pt": "pt",
    "french": "fr", "francais": "fr", "fra": "fr", "fre": "fr", "fr": "fr",
    "german": "de", "deu": "de", "ger": "de", "de": "de",
    "japanese": "ja", "jpn": "ja", "ja": "ja",
    "korean": "ko", "kor": "ko", "ko": "ko",
    "hindi": "hi", "hin": "hi", "hi": "hi",
}


def _guess_lang(name: str) -> str:
    low = name.lower()
    for hint, code in _LANG_HINTS.items():
        if hint in low:
            return code
    return "en"  # IA sidecars are overwhelmingly English; safe default


def _pick_caption_tracks(files: list[dict[str, Any]], identifier: str) -> list[CaptionTrack]:
    """Collect WebVTT sidecar captions from an IA item's file manifest.

    Browsers only render WebVTT in a <track>, so we emit .vtt only (.srt is
    skipped — converting it server-side is a Phase 7 concern). Most items
    have none; when present this lights up captions for direct-file playback."""
    tracks: list[CaptionTrack] = []
    for f in files:
        name = (f.get("name") or "")
        if not name.lower().endswith(".vtt"):
            continue
        lang = _guess_lang(name)
        tracks.append(
            CaptionTrack(
                url=f"{DOWNLOAD_BASE}/{identifier}/{name}",
                lang=lang,
                label=name.rsplit("/", 1)[-1].rsplit(".", 1)[0] or lang.upper(),
                kind="subtitles",
            )
        )
    return tracks


async def _resolve_file_url(
    client: httpx.AsyncClient, identifier: str, kind: MediaKind
) -> tuple[str | None, list[CaptionTrack]]:
    try:
        resp = await client.get(f"{METADATA_BASE}/{identifier}", timeout=6.0)
        resp.raise_for_status()
        meta = resp.json()
        files = meta.get("files") or []
        filename = _pick_playable_file(files, kind)
        if not filename:
            return None, []
        captions = _pick_caption_tracks(files, identifier) if kind == "movie" else []
        return f"{DOWNLOAD_BASE}/{identifier}/{filename}", captions
    except httpx.HTTPError:
        return None, []


# archive.org is a donated-infrastructure service with a real concurrency
# ceiling, and one search here is not one request: it is a search PLUS up to
# five /metadata calls to resolve playable file URLs. A caller that fans out
# over eight seeds therefore opens ~48 connections at once, and archive.org
# answers by stalling all of them.
#
# Measured on production traffic: sequentially each seed returned 4-5 results
# in ~2.5s; the same eight run concurrently returned ZERO, every one a
# ReadTimeout, and 29 `ia_search_failed` warnings appeared in 90 minutes of
# logs. The fallback everything depends on when YouTube is out was failing
# precisely when it was needed most.
#
# Bounding concurrency here rather than at each call site is deliberate: the
# limit belongs to archive.org, not to whichever feature happens to fan out.
_IA_CONCURRENCY = asyncio.Semaphore(3)

# Generous on purpose. Queueing behind the semaphore is time spent WAITING,
# not time archive.org is slow, and 8s (tuned when calls were unbounded and
# therefore unqueued) started expiring on seeds that were merely third in
# line. A fallback that gives up early is the same as no fallback.
_IA_TIMEOUT = 8.0


async def search_internet_archive(
    query: str,
    *,
    limit: int = 10,
    country: str | None = None,
) -> list[MediaEnvelope]:
    """Search Internet Archive for public-domain + CC-licensed content."""
    _ = country  # IA is globally accessible — no region gating
    params = {
        "q": f'({query}) AND (mediatype:movies OR mediatype:audio OR mediatype:etree)',
        "fl[]": ["identifier", "title", "creator", "mediatype", "description", "year",
                 # Distinguishes a song from a radio drama — see _SPOKEN_WORD_COLLECTIONS.
                 "collection"],
        "rows": min(limit, 25),
        "output": "json",
        "sort[]": "downloads desc",
    }
    try:
        async with _IA_CONCURRENCY, httpx.AsyncClient(timeout=_IA_TIMEOUT) as client:
            resp = await client.get(SEARCH_BASE, params=params)
            resp.raise_for_status()
            payload = resp.json()
            docs: list[dict[str, Any]] = (payload.get("response") or {}).get("docs") or []
            envelopes: list[MediaEnvelope] = []

            # Resolve playable file URLs in parallel — cap at 5 to avoid
            # hammering IA + keep latency bounded.
            head = docs[:5]
            kinds = [
                _mediatype_to_kind(
                    d.get("mediatype") or "", d.get("title") or "", d.get("collection")
                )
                for d in head
            ]
            resolved = await asyncio.gather(
                *[_resolve_file_url(client, d.get("identifier") or "", k) for d, k in zip(head, kinds)],
                return_exceptions=True,
            )

            for doc, kind, resolved_item in zip(head, kinds, resolved):
                identifier = doc.get("identifier")
                # _resolve_file_url returns (url, captions); gather may also
                # yield an Exception for a failed item — skip those.
                if not isinstance(resolved_item, tuple):
                    continue
                url, caption_tracks = resolved_item
                if not identifier or not isinstance(url, str) or not url:
                    continue
                title = doc.get("title") or "Untitled"
                creator_raw = doc.get("creator")
                creator: str | None
                if isinstance(creator_raw, list):
                    creator = ", ".join(str(c) for c in creator_raw if c)
                elif isinstance(creator_raw, str):
                    creator = creator_raw
                else:
                    creator = None
                year = doc.get("year")
                subtitle_bits = [b for b in [creator, str(year) if year else None] if b]
                envelopes.append(
                    MediaEnvelope(
                        id=f"ia-{identifier}",
                        kind=kind,
                        adapter="direct",
                        title=title,
                        subtitle=" · ".join(subtitle_bits) or None,
                        artwork=f"https://archive.org/services/img/{identifier}",
                        src=url,
                        durationSeconds=None,
                        isLive=False,
                        provider=IA_PROVIDER,
                        reason="Public domain · Internet Archive",
                        captionTracks=caption_tracks,
                    )
                )
            log.info("ia_search_ok", query=query[:40], count=len(envelopes))
            return envelopes
    except httpx.HTTPError as exc:
        # str() on an httpx timeout is the EMPTY STRING, so the previous
        # `error=str(exc)` logged `error=` on every failure — proof that a
        # provider died with no indication of why. archive.org timing out
        # for every query looked identical to a transient blip in the logs.
        # Always carry the exception TYPE, which is the part that actually
        # distinguishes a timeout from a connection refusal from a 5xx.
        log.warning(
            "ia_search_failed",
            query=query[:40],
            error_type=type(exc).__name__,
            error=str(exc) or repr(exc),
        )
        return []
