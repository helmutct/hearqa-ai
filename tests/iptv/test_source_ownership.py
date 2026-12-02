"""Regression tests for the source-ownership gate (`_require_owned_source`).

`source_id` for plain-M3U sources is a deterministic hash of the playlist URL,
intentionally SHARED across every user who registers the same playlist (so the
channel/EPG cache is reused, not duplicated per-user) — see
`_source_id_from_url`. That's exactly why "the META row exists" is NOT proof
the caller is one of ITS registered users, and why endpoints that hand back
source-specific data (channel URLs) or trigger a source-specific action (a
refresh) need an EXPLICIT per-user link check, not just an existence check.

Xtream/stalker sources get this transitively — a non-owner's per-user creds
lookup (`get_creds`/`get_stalker_creds`) simply returns nothing — but plain-M3U
sources have no creds row to piggyback on, so `list_channels` and
`force_refresh` previously 200'd for ANY authenticated caller who merely knew
(or guessed/observed) another user's M3U `source_id`. These tests pin the fix:
a caller who isn't linked to the source gets a 404, exactly like the sibling
`quality`/`health` endpoints that already used this pattern.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

import hearqa_ai.iptv.router as router

SOURCE_ID = "deadbeefdeadbeefdeadbeef"
OWNER = "user-owner"
STRANGER = "user-stranger"

_META = {"kind": "m3u", "m3uUrl": "https://provider.example/playlist.m3u8"}


@pytest.fixture
def _store(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _get_meta(source_id: str):
        return dict(_META) if source_id == SOURCE_ID else None

    async def _get_link(user_sub: str, source_id: str):
        # Only OWNER has a link row for this source — mirrors register_user_source.
        return {"sourceId": source_id} if (user_sub, source_id) == (OWNER, SOURCE_ID) else None

    monkeypatch.setattr(router, "get_source_meta", _get_meta)
    monkeypatch.setattr(router, "get_user_source_link", _get_link)


@pytest.mark.asyncio
async def test_require_owned_source_allows_the_owner(_store: None) -> None:
    meta = await router._require_owned_source(OWNER, SOURCE_ID)
    assert meta["kind"] == "m3u"


@pytest.mark.asyncio
async def test_require_owned_source_rejects_a_stranger(_store: None) -> None:
    with pytest.raises(HTTPException) as exc:
        await router._require_owned_source(STRANGER, SOURCE_ID)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_require_owned_source_rejects_unknown_source(_store: None) -> None:
    with pytest.raises(HTTPException) as exc:
        await router._require_owned_source(OWNER, "nonexistent-source-id")
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_list_channels_404s_for_a_non_owner(monkeypatch: pytest.MonkeyPatch, _store: None) -> None:
    """A stranger who knows/guesses the source_id must NOT get the channel list
    (would otherwise hand back playable stream URLs for someone else's source)."""
    async def _touch(*_a, **_k) -> None:
        return None

    monkeypatch.setattr(router, "touch_source_seen", _touch)
    with pytest.raises(HTTPException) as exc:
        await router.list_channels(source_id=SOURCE_ID, user_sub=STRANGER, prefer=None)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_force_refresh_404s_for_a_non_owner(_store: None) -> None:
    """A stranger must not be able to trigger a refresh (cost/DoS vector) of a
    source they never registered. The cron uses the separate internal-token
    endpoint (`/internal/refresh-due`), not this one, so this gate never
    affects it."""
    with pytest.raises(HTTPException) as exc:
        await router.force_refresh(source_id=SOURCE_ID, user_sub=STRANGER)
    assert exc.value.status_code == 404
