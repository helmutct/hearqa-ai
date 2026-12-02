"""Shared lyric sync offsets.

WHY THIS MATTERS
================
Consensus picks lyric timing for the STUDIO recording, and a guest can queue a
live cut. Measured on production: the 335s live Thunderstruck gets timing
IDENTICAL to the 293s studio version, so the words fire early for the whole
song. The nudge is the only fix, and it used to die in one TV's localStorage.
"""

from __future__ import annotations

import pytest

from hearqa_ai.party import sync_store


class _FakeRows:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict] = {}

    async def get_item(self, pk: str, sk: str):
        return self.rows.get((pk, sk))

    async def put_item(self, pk: str, sk: str, attrs: dict):
        self.rows[(pk, sk)] = attrs


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> _FakeRows:
    f = _FakeRows()
    monkeypatch.setattr(sync_store, "get_item", f.get_item)
    monkeypatch.setattr(sync_store, "put_item", f.put_item)
    return f


class TestLearning:
    async def test_an_unknown_recording_has_no_correction(self, rows) -> None:
        assert await sync_store.get_offset("never-seen") == 0.0

    async def test_the_first_correction_is_adopted_immediately(self, rows) -> None:
        """A recording nobody has fixed should take the first real correction
        whole — averaging it toward zero would leave the song still wrong."""
        assert await sync_store.record_offset("v1", -4.5) == -4.5
        assert await sync_store.get_offset("v1") == -4.5

    async def test_corrections_converge_across_rooms(self, rows) -> None:
        """One room's nudge is evidence, not truth — someone may fix a drift
        that was really their own TV buffering."""
        await sync_store.record_offset("v1", -4.0)
        await sync_store.record_offset("v1", -4.5)
        got = await sync_store.get_offset("v1")
        assert -4.5 <= got <= -4.0, got

    async def test_one_bad_nudge_cannot_wreck_an_established_value(self, rows) -> None:
        """A plain running mean was NOT enough, and the number is why: ten
        votes at -4.0s followed by a single +30s outlier landed at -0.91s, a
        3.09s swing from one tap — when the product bar is that 1 second is
        already intolerable. Capping the per-report step makes one bad actor
        cost a quarter second, which the next singer undoes with one press."""
        for _ in range(10):
            await sync_store.record_offset("v1", -4.0)
        before = await sync_store.get_offset("v1")
        await sync_store.record_offset("v1", 30.0)  # someone mashing the button
        after = await sync_store.get_offset("v1")
        assert abs(after - before) <= 0.25 + 1e-9, f"one report moved it {after - before}s"

    async def test_honest_agreement_still_converges(self, rows) -> None:
        """The cap must not make a genuinely wrong stored value unfixable —
        sustained agreement has to be able to walk it anywhere in range."""
        for _ in range(30):
            await sync_store.record_offset("v2", -6.0)
        assert abs(await sync_store.get_offset("v2") - (-6.0)) < 0.01


class TestBounds:
    async def test_an_absurd_offset_is_clamped(self, rows) -> None:
        """Beyond half a minute the problem is the LYRIC SET, not alignment.
        Applying a 120s shift would turn a slightly-wrong stage into nonsense."""
        await sync_store.record_offset("v1", 500.0)
        assert await sync_store.get_offset("v1") == 30.0

    async def test_it_is_stored_as_an_INT(self, rows) -> None:
        """DynamoDB rejects Python floats outright. Storing seconds directly
        would fail every write in production while looking right in review."""
        await sync_store.record_offset("v1", -4.567)
        stored = rows.rows[("HOME#SYNCOFF", "v1")]
        assert isinstance(stored["offsetCentis"], int), type(stored["offsetCentis"])
        assert stored["offsetCentis"] == -457

    async def test_a_missing_video_id_is_a_no_op(self, rows) -> None:
        assert await sync_store.record_offset("", 5.0) == 0.0
        assert await sync_store.get_offset("") == 0.0


class TestItNeverBreaksAStage:
    async def test_a_read_failure_means_no_correction(self, monkeypatch) -> None:
        async def boom(*_a, **_k):
            raise RuntimeError("dynamo down")

        monkeypatch.setattr(sync_store, "get_item", boom)
        assert await sync_store.get_offset("v1") == 0.0

    async def test_a_write_failure_still_returns_the_value(self, monkeypatch) -> None:
        """The correction already applies locally; a failed write only means
        the next party re-learns it."""
        async def none(*_a, **_k):
            return None

        async def boom(*_a, **_k):
            raise RuntimeError("dynamo down")

        monkeypatch.setattr(sync_store, "get_item", none)
        monkeypatch.setattr(sync_store, "put_item", boom)
        assert await sync_store.record_offset("v1", -3.0) == -3.0
