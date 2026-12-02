"""Deferred work must finish, or be honest that it might not.

THE CLASS OF BUG
================
This service runs behind the AWS Lambda Web Adapter: the execution environment
is FROZEN once the HTTP response is flushed. Work scheduled with
`asyncio.create_task` / `ensure_future` at the end of a handler is suspended
mid-flight and may never resume — and, being detached, it cannot even log its
own failure.

Four instances were found and fixed in one day, every one invisible to a green
test suite:

  * station harvesting        — logged nothing on a live refill
  * resolution re-verification — 30 index hits in 24h, ZERO re-verifications
  * autoheal publishing        — every 5xx lost its error event
                                 (o produtor saiu em 2026-12; a lição fica)
  * team-alias warm-up         — this file

THE RULE
========
A detached task is safe ONLY while the response is still streaming (see
`memory/service.py`, where the summariser is scheduled before seconds of LLM
streaming and is correct as-is). Scheduled after the last byte, it is lost.

When in doubt: await it, bound it, and log the outcome.
"""

from __future__ import annotations

import asyncio
import time

from hearqa_ai.prefs import router as prefs_router
from hearqa_ai.prefs import store as prefs_store


class TestTeamAliasWarmup:
    async def test_the_warmup_finishes_before_the_handler_returns(
        self, monkeypatch
    ) -> None:
        """An `ensure_future` version fails this: the aliases are not warm when
        the response — and therefore the freeze — arrives, so the warm-up that
        looks free actually leaves every later match on the slow path."""
        warmed: list[str] = []

        async def _aliases(team: str):
            await asyncio.sleep(0)  # any suspension point
            warmed.append(team)
            return [team]

        import hearqa_ai.iptv.live_now as live_now

        monkeypatch.setattr(live_now, "team_aliases", _aliases)
        monkeypatch.setattr(prefs_router.store, "put_content_prefs", _noop)
        monkeypatch.setattr(prefs_router.store, "get_content_prefs", _prefs_row)

        await prefs_router.put_content(
            prefs_router.ContentPrefs(teams=["Flamengo", "Palmeiras"]), user_sub="u1",
        )

        assert sorted(warmed) == ["Flamengo", "Palmeiras"], (
            "the warm-up had not completed — on Lambda it is lost"
        )

    async def test_a_slow_warmup_cannot_hang_a_preferences_save(
        self, monkeypatch
    ) -> None:
        """Awaiting puts this in the response path, so it must be bounded — a
        user pressing Save must not wait on 24 slow model calls."""
        async def _hang(_team: str):
            await asyncio.sleep(30)

        import hearqa_ai.iptv.live_now as live_now

        monkeypatch.setattr(live_now, "team_aliases", _hang)
        monkeypatch.setattr(prefs_router.store, "put_content_prefs", _noop)
        monkeypatch.setattr(prefs_router.store, "get_content_prefs", _prefs_row)

        started = time.monotonic()
        await prefs_router.put_content(
            prefs_router.ContentPrefs(teams=["Flamengo"]), user_sub="u1",
        )
        elapsed = time.monotonic() - started

        assert elapsed < prefs_router._PREWARM_TIMEOUT_SECONDS + 1.0

    async def test_a_broken_warmup_never_fails_the_save(self, monkeypatch) -> None:
        """The preference itself is already stored. A warm-up error must not
        turn a successful save into an error the user sees."""
        async def _boom(_team: str):
            raise RuntimeError("model down")

        import hearqa_ai.iptv.live_now as live_now

        monkeypatch.setattr(live_now, "team_aliases", _boom)
        monkeypatch.setattr(prefs_router.store, "put_content_prefs", _noop)
        monkeypatch.setattr(prefs_router.store, "get_content_prefs", _prefs_row)

        await prefs_router.put_content(
            prefs_router.ContentPrefs(teams=["Flamengo"]), user_sub="u1",
        )  # must not raise


async def _noop(*_a, **_kw):
    return None


# The REAL function, captured at import time — before any test monkeypatches
# `store.get_content_prefs`. Calling the patched name from inside the stub
# would recurse forever.
_REAL_GET_CONTENT_PREFS = prefs_store.get_content_prefs


async def _prefs_row(*_a, **_kw):
    """What `get_content_prefs` returns for a user with nothing saved yet.

    Derived by running the REAL store against a missing row, not hand-copied.
    The copy drifted the moment a preference was added: `put_content` merges
    every key, so a stub missing one raises KeyError in three tests that have
    nothing to do with that field. Deriving it means a new preference can never
    break this file again.
    """

    async def _no_row(*_args, **_kwargs):
        return None

    real_get_item = prefs_store.get_item
    prefs_store.get_item = _no_row
    try:
        return await _REAL_GET_CONTENT_PREFS("stub-user")
    finally:
        prefs_store.get_item = real_get_item
