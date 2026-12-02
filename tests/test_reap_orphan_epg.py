"""The reap predicate decides what gets permanently deleted. Pin it.

314,227 rows match this predicate on production. A predicate that is one
condition too loose deletes live channel rows or a programme that has not
finished airing — and unlike the migration elsewhere in this plan, a delete has
no second source to rebuild from.

So each of the three conditions is tested for what it EXCLUDES, not just what it
matches. A test that only asserts "the orphan is deleted" would pass with any of
the guards removed.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from reap_orphan_epg import _is_orphan  # noqa: E402

_NOW = 1_754_900_000.0
_ENDED = _NOW - 20 * 86400  # the measured shape: ~20 days past
_AIRING = _NOW + 3600


def _row(**over) -> dict:
    """The measured production shape of an orphaned EPG row."""
    return {
        "PK": "IPTV#SRC#5f0d668b872e4400073acc68",
        "SK": "PROG#5f0d668b872e4400073acc68#1782918360",
        "stopEpoch": _ENDED,
        **over,
    }


class TestTheOrphanIsDeleted:
    def test_a_finished_programme_with_no_ttl_matches(self) -> None:
        ok, why = _is_orphan(_row(), _NOW)
        assert ok, why


class TestEachGuardExcludesSomething:
    """Remove any one of these conditions and this class goes red."""

    def test_a_row_the_current_code_wrote_is_never_touched(self) -> None:
        """The most important guard. Anything with a real `ttl` evicts on its
        own; deleting it here would be this script destroying live data."""
        ok, why = _is_orphan(_row(ttl=_NOW + 86400), _NOW)
        assert not ok
        assert "ttl" in why

    def test_a_still_airing_programme_is_never_deleted(self) -> None:
        ok, why = _is_orphan(_row(stopEpoch=_AIRING), _NOW)
        assert not ok
        assert "airing" in why

    def test_a_row_without_a_stop_time_is_never_deleted(self) -> None:
        """Absence of proof is not proof of absence: with no `stopEpoch` we
        cannot show the programme has finished, so we leave it."""
        row = _row()
        del row["stopEpoch"]
        ok, why = _is_orphan(row, _NOW)
        assert not ok
        assert "stopEpoch" in why

    def test_a_non_programme_row_is_never_deleted(self) -> None:
        """The partition also holds channel rows and source META. A filter on
        `IPTV#SRC` alone — the obvious shortcut — would take them."""
        for sk in ("META", "CHAN#espn", "SRC#abc"):
            ok, why = _is_orphan(_row(SK=sk), _NOW)
            assert not ok, f"{sk} would have been deleted"
            assert "programme" in why

    def test_an_unparseable_stop_time_is_never_deleted(self) -> None:
        ok, _ = _is_orphan(_row(stopEpoch="not-a-number"), _NOW)
        assert not ok


class TestTheBoundary:
    def test_a_programme_ending_exactly_now_is_kept(self) -> None:
        """`>=` not `>`: a programme ending this instant may still be on
        screen. The rows this targets ended weeks ago, so nothing is lost by
        being conservative here."""
        ok, _ = _is_orphan(_row(stopEpoch=_NOW), _NOW)
        assert not ok

    def test_a_programme_ending_a_second_ago_is_reaped(self) -> None:
        ok, _ = _is_orphan(_row(stopEpoch=_NOW - 1), _NOW)
        assert ok
