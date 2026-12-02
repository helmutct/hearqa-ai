"""Free Creative-Commons music provider.

Wave D ships a Jamendo-backed search instead of the original FMA API
(api.freemusicarchive.org has been intermittently offline since 2018).
Jamendo offers ~600 k tracks all under CC licenses, a stable JSON API
at https://api.jamendo.com/v3.0/, and free dev keys at
https://devportal.jamendo.com/. Each track exposes a direct streaming
URL we drop into the DirectFileAdapter on the frontend.

The provider self-disables when JAMENDO_CLIENT_ID is unset — the rest
of the fan-out continues without it (same pattern as the YouTube
provider). Users who don't want to manage a key still get IA + LibriVox
results.

Env: JAMENDO_CLIENT_ID — register at https://devportal.jamendo.com/
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

API_BASE = "https://api.jamendo.com/v3.0/tracks"
JAMENDO_PROVIDER = ProviderRef(id="jamendo", label="Jamendo")


async def search_jamendo(
    query: str,
    *,
    limit: int = 10,
    country: str | None = None,
) -> list[MediaEnvelope]:
    """Search Jamendo's CC-licensed catalog. Returns [] silently when
    JAMENDO_CLIENT_ID is unset so the rest of the fan-out keeps working."""
    _ = country  # Jamendo serves globally
    client_id = os.environ.get("JAMENDO_CLIENT_ID", "").strip()
    if not client_id:
        return []

    params: dict[str, str | int] = {
        "client_id": client_id,
        "format": "json",
        "limit": min(limit, 20),
        "search": query,
        "audioformat": "mp32",  # 320 kbps MP3 — works everywhere
        "include": "musicinfo",
        "order": "popularity_total",
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(API_BASE, params=params)
            resp.raise_for_status()
            payload = resp.json()
            results: list[dict[str, Any]] = payload.get("results") or []
            envelopes: list[MediaEnvelope] = []
            for track in results:
                track_id = track.get("id")
                audio = track.get("audio")
                if not track_id or not audio:
                    continue
                title = track.get("name") or "Untitled"
                artist = track.get("artist_name") or ""
                album = track.get("album_name") or ""
                subtitle_bits = [b for b in [artist, album] if b]
                duration = track.get("duration")
                try:
                    duration_s: float | None = float(duration) if duration is not None else None
                except (TypeError, ValueError):
                    duration_s = None
                envelopes.append(
                    MediaEnvelope(
                        id=f"jamendo-{track_id}",
                        kind="music",
                        adapter="direct",
                        title=title,
                        subtitle=" · ".join(subtitle_bits) or None,
                        artwork=track.get("album_image") or track.get("image"),
                        src=audio,
                        durationSeconds=duration_s,
                        isLive=False,
                        provider=JAMENDO_PROVIDER,
                        reason="Creative Commons · Jamendo",
                    )
                )
            log.info("jamendo_search_ok", query=query[:40], count=len(envelopes))
            return envelopes
    except httpx.HTTPError as exc:
        log.error("jamendo_search_failed", error=str(exc))
        return []
