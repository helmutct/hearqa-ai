"""Tests for epg_s3_store.search_epg — the "Programação" search-group backend
(searches programme titles across every channel of a source in one S3 read)."""

from __future__ import annotations

import gzip
import json

import pytest

from hearqa_ai.iptv import epg_s3_store


def _blob(rows: list[dict]) -> bytes:
    return gzip.compress(json.dumps(rows).encode("utf-8"))


@pytest.fixture
def _rows() -> list[dict]:
    return [
        {"channel_id": "c1", "start_epoch": 1000, "stop_epoch": 2000, "title": "Jornal Nacional", "sub_title": None, "description": None, "category": "News"},
        {"channel_id": "c2", "start_epoch": 1500, "stop_epoch": 2500, "title": "Jornal da Globo", "sub_title": None, "description": None, "category": "News"},
        {"channel_id": "c3", "start_epoch": 5000, "stop_epoch": 6000, "title": "Futebol ao Vivo", "sub_title": "Corinthians x Palmeiras", "description": None, "category": "Sports"},
        {"channel_id": "c1", "start_epoch": 100, "stop_epoch": 200, "title": "Jornal Antigo", "sub_title": None, "description": None, "category": "News"},
    ]


@pytest.mark.asyncio
async def test_matches_by_title_case_and_accent_insensitive(monkeypatch: pytest.MonkeyPatch, _rows: list[dict]) -> None:
    monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "bucket")

    async def _get(_bucket: str, _key: str) -> bytes:
        return _blob(_rows)

    monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)

    hits = await epg_s3_store.search_epg("src1", "JORNAL", start_epoch=900, end_epoch=3000)
    titles = [h["title"] for h in hits]
    assert titles == ["Jornal Nacional", "Jornal da Globo"]  # sorted by start_epoch


@pytest.mark.asyncio
async def test_matches_subtitle_too(monkeypatch: pytest.MonkeyPatch, _rows: list[dict]) -> None:
    monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "bucket")

    async def _get(_bucket: str, _key: str) -> bytes:
        return _blob(_rows)

    monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)

    hits = await epg_s3_store.search_epg("src1", "corinthians", start_epoch=0, end_epoch=10000)
    assert len(hits) == 1
    assert hits[0]["channelId"] == "c3"


@pytest.mark.asyncio
async def test_excludes_rows_outside_window(monkeypatch: pytest.MonkeyPatch, _rows: list[dict]) -> None:
    monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "bucket")

    async def _get(_bucket: str, _key: str) -> bytes:
        return _blob(_rows)

    monkeypatch.setattr(epg_s3_store.s3_client, "get_object_bytes", _get)

    # window starts at 900 — "Jornal Antigo" (100..200) ended long before it.
    hits = await epg_s3_store.search_epg("src1", "jornal", start_epoch=900, end_epoch=3000)
    assert "Jornal Antigo" not in [h["title"] for h in hits]


@pytest.mark.asyncio
async def test_blank_query_returns_no_results(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "bucket")
    hits = await epg_s3_store.search_epg("src1", "   ", start_epoch=0, end_epoch=10000)
    assert hits == []


@pytest.mark.asyncio
async def test_no_bucket_configured_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(epg_s3_store, "_bucket", lambda: "")
    hits = await epg_s3_store.search_epg("src1", "jornal", start_epoch=0, end_epoch=10000)
    assert hits == []
