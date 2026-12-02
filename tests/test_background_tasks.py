"""Off-path work must actually finish.

`asyncio.create_task(...)` with the result thrown away keeps only a WEAK
reference in the event loop. The documented consequence is that the task can be
garbage-collected at any await point, mid-execution, with no error and no log
line — the work simply does not happen.

Two callers in `chats/router.py` did exactly that, and both fire work whose
entire value is completing: a rolling summary update so the next turn has fresh
context, and a memory vector backfill so the next turn ranks properly. Losing
either is invisible until someone notices the assistant forgot something.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from hearqa_ai.chats import router


def test_no_fire_and_forget_create_task() -> None:
    """Every background task is held until it finishes."""
    src = inspect.getsource(router)
    # Strip comments, or this matches the one explaining the ban.
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    # A task is safe when SOMETHING holds it: assigned to a name the caller
    # later awaits, or handed to `_spawn`, which keeps a strong reference until
    # it finishes. The bug is the bare statement — a call whose result goes
    # nowhere at all.
    body = code.split("def _spawn(")[0] + code.split("_background.discard)", 1)[-1]
    stray = [
        l.strip()
        for l in body.splitlines()
        if l.strip().startswith("asyncio.create_task(")
    ]
    assert stray == [], (
        "a task nobody holds can be collected mid-flight — route it through "
        f"`_spawn` instead: {stray}"
    )


@pytest.mark.asyncio
async def test_a_spawned_task_is_held_then_released() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def work() -> None:
        started.set()
        await release.wait()

    router._spawn(work())
    await started.wait()
    assert len(router._background) == 1, "the task must be held while it runs"

    release.set()
    for _ in range(4):
        await asyncio.sleep(0)
    assert len(router._background) == 0, "and released once done, or the set grows forever"
