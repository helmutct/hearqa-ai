"""Live-channel H.265 duplicate folding — see hevc_dedupe.py's module docstring for
the full rationale. Uses a tiny local stand-in for router.py's ChannelRow (matching
the same field shape) so this stays independent of the FastAPI app / DB.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from hearqa_ai.iptv.hevc_dedupe import base_name, fold_hevc_duplicates, is_hevc_tagged


@dataclass
class FakeChannel:
    name: str
    url: str
    proxied_url: str | None = None
    alt_urls: list[str] = field(default_factory=list)


def test_is_hevc_tagged():
    assert is_hevc_tagged("SporTV H265")
    assert is_hevc_tagged("Bandsports HEVC")
    assert is_hevc_tagged("Canal x265")
    assert not is_hevc_tagged("SporTV")
    assert not is_hevc_tagged("SporTV HD")


def test_base_name_strips_only_codec_token():
    assert base_name("SporTV H265") == base_name("SporTV")
    assert base_name("SporTV HD") != base_name("SporTV")  # HD is NOT a codec token


def test_hevc_sibling_folded_into_h264_primary():
    h264 = FakeChannel(name="SporTV", url="http://a/sportv.ts")
    h265 = FakeChannel(name="SporTV H265", url="http://a/sportv_h265.ts", alt_urls=["http://a/sportv_h265_alt.ts"])
    other = FakeChannel(name="Globo", url="http://a/globo.ts")

    out = fold_hevc_duplicates([h264, h265, other])

    names = [c.name for c in out]
    assert names == ["SporTV", "Globo"]  # H265 twin removed as a standalone entry
    # Folded in as LAST-resort fallbacks, not discarded.
    assert h264.alt_urls == ["http://a/sportv_h265.ts", "http://a/sportv_h265_alt.ts"]


def test_hevc_without_a_sibling_is_left_untouched():
    only_hevc = FakeChannel(name="OnlyHevc H265", url="http://a/only.ts")
    out = fold_hevc_duplicates([only_hevc])
    assert out == [only_hevc]
    assert only_hevc.alt_urls == []


def test_no_duplicate_urls_added_to_alt_urls():
    h264 = FakeChannel(name="Canal", url="http://a/canal.ts", alt_urls=["http://a/canal_h265.ts"])
    h265 = FakeChannel(name="Canal H265", url="http://a/canal_h265.ts")
    out = fold_hevc_duplicates([h264, h265])
    assert [c.name for c in out] == ["Canal"]
    assert h264.alt_urls == ["http://a/canal_h265.ts"]  # not duplicated
