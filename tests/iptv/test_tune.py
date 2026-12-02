"""Tests for iptv.tune liveness-probe filtering + http scheme penalty."""

from __future__ import annotations

import base64
from urllib.parse import parse_qs, urlsplit

import pytest

import hearqa_ai.iptv.tune as tune


def _orig(src: str) -> str:
    """Recover the original channel url from a proxied
    /v1/home/stream?u=<b64>&s=... src (every channel is relayed now), else the
    src unchanged."""
    if "/v1/home/stream" in src:
        u = parse_qs(urlsplit(src).query).get("u", [None])[0]
        if u:
            return base64.urlsafe_b64decode(u + "=" * (-len(u) % 4)).decode()
    return src


@pytest.fixture
def _sources(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _list(_user_sub: str):
        return [{"sourceId": "src1"}]

    async def _load(_source_id: str):
        return [
            {"name": "CNN HD", "group": "News", "url": "https://live/cnn.m3u8", "tvgId": "cnn"},
            {"name": "CNN Backup", "group": "News", "url": "https://dead/cnn2.m3u8", "tvgId": "cnn2"},
        ]

    monkeypatch.setattr(tune, "list_user_sources", _list)
    monkeypatch.setattr(tune, "load_channels", _load)


@pytest.mark.asyncio
async def test_dead_channel_is_dropped(monkeypatch: pytest.MonkeyPatch, _sources: None) -> None:
    async def _probe(_client, url: str):
        return False if "dead" in url else True

    monkeypatch.setattr(tune, "_probe_alive", _probe)
    out = await tune.search_user_iptv("u1", "CNN")
    srcs = [_orig(e.src) for e in out]
    assert "https://live/cnn.m3u8" in srcs
    assert "https://dead/cnn2.m3u8" not in srcs  # probed dead → dropped


@pytest.mark.asyncio
async def test_all_dead_falls_back_to_candidates(
    monkeypatch: pytest.MonkeyPatch, _sources: None
) -> None:
    async def _probe(_client, _url: str):
        return False  # everything probes dead

    monkeypatch.setattr(tune, "_probe_alive", _probe)
    out = await tune.search_user_iptv("u1", "CNN")
    # Better to return maybe-dead candidates than nothing.
    assert len(out) >= 1


@pytest.mark.asyncio
async def test_unknown_probe_keeps_channel(
    monkeypatch: pytest.MonkeyPatch, _sources: None
) -> None:
    async def _probe(_client, _url: str):
        return None  # timeout / probe-hostile → unknown → keep

    monkeypatch.setattr(tune, "_probe_alive", _probe)
    out = await tune.search_user_iptv("u1", "CNN")
    assert len(out) == 2


@pytest.mark.asyncio
async def test_http_scheme_is_penalised(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _list(_user_sub: str):
        return [{"sourceId": "src1"}]

    async def _load(_source_id: str):
        return [
            {"name": "Channel One", "group": "G", "url": "http://insecure/one.m3u8", "tvgId": "a"},
            {"name": "Channel One", "group": "G", "url": "https://secure/one.m3u8", "tvgId": "b"},
        ]

    async def _probe(_client, _url: str):
        return True

    monkeypatch.setattr(tune, "list_user_sources", _list)
    monkeypatch.setattr(tune, "load_channels", _load)
    monkeypatch.setattr(tune, "_probe_alive", _probe)

    out = await tune.search_user_iptv("u1", "Channel One")
    # The https variant ranks first (http carries a scheme penalty). Every
    # channel is relayed through the proxy now, so compare the recovered origin.
    assert _orig(out[0].src) == "https://secure/one.m3u8"
