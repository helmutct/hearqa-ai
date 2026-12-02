"""Home-mode media discovery + playback orchestration (Phase 6).

What this module does:
  - Parallel fan-out across free-source providers (YouTube, Internet
    Archive, LibriVox, Free Music Archive, TMDB metadata)
  - Music version ladder ranks results at search time
  - Returns a `MediaEnvelope` shape the frontend HomeBrowseSurface
    + HomePlayerStage consume directly

Wave 6.4 ships YouTube + Internet Archive (the two providers that cover
the largest free legal catalog) + a deterministic ranker. LibriVox + FMA
+ TMDB metadata land in follow-up commits without changing the search
fan-out architecture.
"""
