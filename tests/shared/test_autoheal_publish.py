"""Autoheal events must actually reach SNS.

THE BUG
=======
The 5xx handlers scheduled the autoheal publish with `asyncio.create_task` and
then IMMEDIATELY returned the error response. This service runs behind the AWS
Lambda Web Adapter, which freezes the execution environment the instant the
response completes — so the publish was suspended mid-flight and never sent.

Measured directly: the coroutine had not completed at the point the handler
returned. Every 5xx lost its autoheal event.

That is the worst thing to lose silently — this is the pipeline that reports
our own failures, so the bugs it exists to surface were being dropped by the
same runtime behaviour that hid three other background tasks today.
"""

from __future__ import annotations

import asyncio
import time

from hearqa_ai.shared import errors as E


async def test_the_event_is_sent_before_the_handler_returns() -> None:
    """A `create_task` version fails this: the work is not done when the
    caller — and therefore the HTTP response — moves on."""
    sent: list[int] = []

    async def _publish():
        await asyncio.sleep(0)  # any await is a suspension point
        sent.append(1)

    await E._track_publish_task(_publish())

    assert sent == [1], "the autoheal event had not been sent — on Lambda it is lost"


async def test_a_hanging_sns_cannot_hang_the_error_response() -> None:
    """Awaiting puts this in the response path, so it must be bounded: a user
    already receiving a 500 must not also wait on our telemetry."""
    async def _hang():
        await asyncio.sleep(30)

    started = time.monotonic()
    await E._track_publish_task(_hang())
    elapsed = time.monotonic() - started

    assert elapsed < E._PUBLISH_TIMEOUT_SECONDS + 1.0
    assert elapsed >= E._PUBLISH_TIMEOUT_SECONDS - 0.5


async def test_a_broken_publisher_never_replaces_the_real_error() -> None:
    """The user is being told about a genuine failure. A telemetry error must
    not become the thing that surfaces instead."""
    async def _boom():
        raise RuntimeError("sns down")

    await E._track_publish_task(_boom())  # must not raise
