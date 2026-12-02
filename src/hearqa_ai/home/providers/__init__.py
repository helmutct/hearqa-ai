"""Free-source providers for Home-mode discovery.

Each provider exposes an async `search(query, limit, country) -> list[MediaEnvelope]`
contract. They run in parallel via `discovery.search.find_all()`; the
ranker then picks the winner + builds the disambiguation list.

Ship status (Wave D — Phase 6 finish):
  - youtube ✓ (YouTube Data API v3 search + IFrame Player API embed)
  - internet_archive ✓ (IA Search API + direct-MP4 / direct-MP3 streams)
  - librivox ✓ (LibriVox JSON API + RSS chapter feed → first-chapter MP3)
  - free_music_archive ✓ (Jamendo-backed CC music; self-disables on no key)
  - tmdb (metadata only) — deferred to a metadata-enrichment pass
"""

from hearqa_ai.home.providers.free_music_archive import search_jamendo
from hearqa_ai.home.providers.internet_archive import search_internet_archive
from hearqa_ai.home.providers.librivox import search_librivox
from hearqa_ai.home.providers.youtube import resolve_youtube_ref, search_youtube

__all__ = [
    "resolve_youtube_ref",
    "search_internet_archive",
    "search_jamendo",
    "search_librivox",
    "search_youtube",
]
