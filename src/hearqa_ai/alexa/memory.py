"""What the skill remembers about a listener between conversations.

WHY THIS EXISTS
===============
The greeting was 19 words / 7.6 seconds and identical on the first launch and
the fiftieth. Measured over 14 days on the live skill: 12 launches, all from one
account — **91 seconds of a lesson somebody had learned by the second time**.

That is expensive against the session it opens. Measured session lifetimes were
42s, 37s, 37s and 49s, every one ending `EXCEEDED_MAX_REPROMPTS`: the greeting
was consuming 15-20% of a conversation that then died of silence.

Alexa's own design principles name exactly this — "Be Brief" and "Be
Contextual" — and a session cannot carry the memory, because `sessionAttributes`
dies with it (verified against Amazon's docs: there is no supported way to hold
a session open, and no way for a skill to answer minutes later without the
invocation name).

KEYED ON THE ALEXA USER, NOT THE HEARQA SUB
===========================================
Two reasons, both load-bearing:

* The greeting is needed BEFORE the account is resolved. `_resolve_user` costs a
  JWT validation plus a `/oauth2/userInfo` hop (2.0s timeout) — putting that in
  front of the one turn where latency is most audible would spend more than the
  greeting saves.
* It has to work for listeners who have NOT linked an account, and those are
  precisely the ones with the longest greeting (24 words / 9.6s).

`context.System.user.userId` is already read by the router at zero network cost.

THE WRITE IS FIRE-AND-FORGET, ALWAYS
====================================
A greeting must never wait on a counter. The read is bounded and fails toward
"this listener already knows" — a returning listener given the short greeting
has lost nothing, while a newcomer given it can still say "ajuda". Failing the
other way would re-introduce the 7.6s tax on every launch during any storage
blip.
"""

from __future__ import annotations

import asyncio
import time
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import TTL_ATTRIBUTE, get_item, update_item

log = get_logger(__name__)

_PK_PREFIX = "ALEXAUSER#"
_SK = "META"

#: How long the greeting read may take before the launch proceeds without it.
#: Small: a warm `get_item` is ~10ms, and anything slower is not worth delaying
#: the first word of a conversation for.
_READ_BUDGET_S = 0.3

#: When a listener stops being "returning". Six months away and the phrasing
#: has been forgotten, so the row expiring is the feature, not a leak.
_TTL_SECONDS = 180 * 86400

#: Launches after which the greeting is just "Oi!". Three is one more than the
#: two it takes to notice a pattern, and one fewer than the four where a
#: repeated instruction starts to feel like being talked down to.
FAMILIAR_AFTER = 3

#: Launches after which an unlinked listener stops being asked to link. Someone
#: who has opened the skill five times without connecting has decided; asking
#: again is the definition of verbose-when-it-should-not-be.
NAGGED_ENOUGH_AFTER = 5


def _pk(alexa_user_id: str) -> str:
    return f"{_PK_PREFIX}{alexa_user_id}"


async def launches_for(alexa_user_id: str) -> int:
    """How many times this listener has opened the skill before now.

    Returns 0 on anything unexpected — a missing id, a storage failure, a slow
    read. Zero means "first time", which is the VERBOSE branch, and that is the
    deliberate direction: on the very first conversation the cost of over-
    explaining is small, and the cost of a newcomer hearing only "Oi!" is a
    listener who never learns the skill exists to play music.

    Note this is the opposite default from the module docstring's "fail toward
    terse" for the storage layer — because a TIMEOUT is a different signal from
    a MISSING ROW. A timeout says nothing about the listener; a missing row says
    they are new.
    """
    if not alexa_user_id:
        return 0
    try:
        row = await asyncio.wait_for(
            get_item(_pk(alexa_user_id), _SK), timeout=_READ_BUDGET_S
        )
    except (TimeoutError, asyncio.TimeoutError):
        # A slow read must not delay the greeting, and must not make a regular
        # listener sit through the lesson again. Treat as familiar.
        log.info("alexa_memory_slow")
        return FAMILIAR_AFTER + 1
    except Exception as exc:  # noqa: BLE001 - never break a launch
        log.info("alexa_memory_read_failed", error=str(exc)[:120])
        return FAMILIAR_AFTER + 1
    try:
        return int((row or {}).get("launches") or 0)
    except (TypeError, ValueError):
        return 0


def remember_launch(alexa_user_id: str) -> None:
    """Count this launch. Returns immediately; the write happens in background.

    `ADD` rather than read-modify-write, as `shared/dynamodb` requires for
    counters — two Echoes in one house are two writers on this row.
    """
    if not alexa_user_id:
        return
    asyncio.create_task(_write_launch(alexa_user_id))


async def _write_launch(alexa_user_id: str) -> None:
    now = int(time.time())
    try:
        await update_item(
            _pk(alexa_user_id),
            _SK,
            # `#t` aliases the TTL name because `ttl` is a DynamoDB reserved
            # word, and the name itself comes from `TTL_ATTRIBUTE` — spelling
            # it here is what stranded 314,227 rows once.
            update_expression="ADD launches :one SET lastSeenAt = :now, #t = :ttl",
            expression_attribute_names={"#t": TTL_ATTRIBUTE},
            expression_attribute_values={
                ":one": 1,
                ":now": now,
                ":ttl": now + _TTL_SECONDS,
            },
        )
    except Exception as exc:  # noqa: BLE001 - a counter must never break a turn
        log.info("alexa_memory_write_failed", error=str(exc)[:120])


#: The one-off things a listener is told, at most once each, ever.
#:
#: NAMED RATHER THAN BOOLEAN FLAGS SCATTERED AROUND, because they share one
#: rule — say it once and never again — and a second copy of that rule is a
#: second place for it to drift. Each becomes an attribute on the same row.
_LESSONS = {
    #: "Alexa, pergunta pra adi casa toca X" — skips the launch turn entirely.
    "oneShot": "taughtOneShot",
    #: "Tá tocando nos dois aparelhos" — a property of the listener's SETUP,
    #: not of this request, which is exactly why repeating it every play would
    #: be the verbosity this pass exists to remove.
    "twoDevices": "taughtTwoDevices",
}


async def has_been_taught(alexa_user_id: str, lesson: str = "oneShot") -> bool:
    """Whether this listener has already been told `lesson`.

    Said once per listener, ever. Repeating a tip somebody already acted on is
    the same tax the greeting was charging.

    Defaults to True on anything unexpected — a missing id, a slow read, an
    unknown lesson name. The direction is deliberate: failing toward "already
    told" risks a listener never hearing an optional tip, while failing the
    other way repeats it forever, which is the louder failure.
    """
    field = _LESSONS.get(lesson)
    if not alexa_user_id or not field:
        return True
    try:
        row = await asyncio.wait_for(
            get_item(_pk(alexa_user_id), _SK), timeout=_READ_BUDGET_S
        )
    except Exception:  # noqa: BLE001
        return True
    return bool((row or {}).get(field))


def mark_taught(alexa_user_id: str, lesson: str = "oneShot") -> None:
    """Record that `lesson` has been spoken. Fire-and-forget."""
    if not alexa_user_id or lesson not in _LESSONS:
        return
    asyncio.create_task(_write_taught(alexa_user_id, lesson))


async def _write_taught(alexa_user_id: str, lesson: str) -> None:
    field = _LESSONS.get(lesson)
    if not field:
        return
    now = int(time.time())
    try:
        await update_item(
            _pk(alexa_user_id),
            _SK,
            # The field name is ALIASED, not interpolated: it comes from
            # `_LESSONS`, so a caller can never inject an attribute name.
            update_expression="SET #f = :t, #tt = :ttl",
            expression_attribute_names={"#f": field, "#tt": TTL_ATTRIBUTE},
            expression_attribute_values={":t": True, ":ttl": now + _TTL_SECONDS},
        )
    except Exception as exc:  # noqa: BLE001
        log.info("alexa_memory_write_failed", error=str(exc)[:120])


__all__ = [
    "FAMILIAR_AFTER",
    "NAGGED_ENOUGH_AFTER",
    "has_been_taught",
    "launches_for",
    "mark_taught",
    "remember_launch",
]
