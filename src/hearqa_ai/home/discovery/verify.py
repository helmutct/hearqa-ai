"""LLM verification for the cases rules cannot generalise to.

WHY THIS EXISTS
===============
The deterministic classifiers in `search.py` are fast, free and testable,
and they handle the common shapes well. But they only catch what someone
thought to encode, and measuring them against 3,879 real titles showed the
limit clearly: 126 titles carried a derivative marker the patterns missed,
and 5 queries still auto-played a remix because the marker sat INLINE
("Alors on Danse & Everyday Coolin Remix") rather than in a suffix.

Adding another pattern for inline markers would fix those 5 and miss the
next shape. That is overfitting: each rule is tuned to the examples in
front of it, and the catalogue is larger than anyone's imagination.

WHERE THE SPLIT FALLS
=====================
This does NOT replace the rules. It runs only where they are UNCERTAIN,
which keeps three properties that matter:

  - cost stays bounded (one call per ambiguous search, not per result)
  - the deterministic core stays testable and reproducible
  - a model outage degrades to today's behaviour, never to nothing

Rules decide when they are confident. The model decides when they are not.

COST
====
Nova Micro at temperature 0, one call with the candidate titles inline.
About $0.00001 per call, p50 ~200ms.

There is deliberately NO cache in this module. An earlier version of this
docstring claimed one ("cached by (query, candidate ids)") that was never
written — and adding it now would be redundant, not just missing. The
model's decision is consumed by callers that persist it upstream: the
verified winner goes into `search_cache` (1h, `_RANK_VERSION`-keyed) and,
when confident, into the permanent resolution index. So a repeated ambiguous
query never reaches this module at all, and a cache here would key on the
same inputs to store the same answer one layer lower.

The one honest consequence: because the decision is stored by the RANKER's
cache, a `_RANK_VERSION` bump re-pays these calls. That is correct — a
ranking change can change which candidates are shown, and a stale model pick
over a changed candidate list would be worse than a re-ask.

The model NEVER invents: it picks an index from the list it was given, and
anything outside that range is discarded — the same ground-truth validation
the channel matcher in this codebase used before this module existed.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# A verification that takes longer than this has already cost more than the
# wrong answer would. Falls back to the rules' ordering.
_TIMEOUT_SECONDS = 2.0

# How many candidates to show. Enough to contain the right answer, small
# enough to keep the prompt cheap and the model's job easy.
_MAX_CANDIDATES = 8

_PROMPT = """You pick which search result someone actually wants to hear.

First decide what KIND of ask it is, because the rules differ:

  A SPECIFIC SONG ("bohemian rhapsody", "stromae alors on danse")
    They want THAT recording. Prefer the original studio version by the
    original artist. Reject a remix, cover, karaoke, instrumental,
    tribute, reaction, tutorial, rip or parody — unless they asked for it.

  AN ARTIST or a BROWSE ("Grateful Dead", "Oasis", "pop hits")
    They want something good BY that artist, not one exact recording.
    Anything genuinely by them is a valid answer, INCLUDING a live
    recording, an album version, or a remaster. Many artists are known
    for live performance, so rejecting live here is wrong. Reject only
    what is not really them: a cover by someone else, a reaction, a rip.

Never pick something that is not music at all — a trailer, a lesson, a
podcast about the artist, a fan compilation of unrelated tracks.

Answer with the INDEX of the best result, or -1 ONLY when nothing in the
list is a reasonable answer to what they asked. Prefer answering: a
needless -1 tells someone we could not find music that is right there."""


class _Pick(BaseModel):
    index: int = Field(default=-1)


def _agent():
    """The shared tier-1 factory decides the provider and caches the agent.

    Was a private `lru_cache`d builder pinned to Bedrock. Centralised so an
    outage at one vendor is a config change rather than an incident — see
    `shared/agents.py` for why the switch is explicit and never automatic.
    """
    from hearqa_ai.shared.agents import tier1_agent

    return tier1_agent(system_prompt=_PROMPT, output_type=_Pick)


async def pick_best(
    query: str, candidates: list[MediaEnvelope]
) -> tuple[MediaEnvelope | None, bool]:
    """Ask the model which candidate is the real recording.

    Returns ``(pick, answered)``. The second value is what makes an outage
    safe: a model that DECLINED ("none of these is the recording") and a
    model that never ran both yield ``pick=None``, but they must not have
    the same effect. Declining is a judgement worth acting on; an outage
    must leave the rules' answer untouched, or a Bedrock blip would silently
    turn every uncertain search into "I could not find it".
    """
    if not query or not candidates:
        return None, False

    shown = candidates[:_MAX_CANDIDATES]
    listing = "\n".join(
        f"{i}. {(e.title or '')[:110]}  [channel: {(e.subtitle or 'unknown')[:40]}]"
        for i, e in enumerate(shown)
    )
    prompt = f"They asked for: {query}\n\nResults:\n{listing}"

    try:
        result = await asyncio.wait_for(
            _agent().run(prompt), timeout=_TIMEOUT_SECONDS
        )
        idx = int(result.output.index)
    except Exception as exc:
        # Timeout, throttle, malformed output, missing credentials — all the
        # same outcome: the caller keeps what the rules chose.
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("verify", exc)
        log.info(
            "home_verify_unavailable",
            error_type=type(exc).__name__,
            error=str(exc) or repr(exc),
        )
        return None, False

    # Ground-truth check: the model may only choose from what it was shown.
    if idx < 0 or idx >= len(shown):
        log.info("home_verify_declined", query=query[:60], index=idx)
        return None, True

    picked = shown[idx]
    log.info("home_verify_picked", query=query[:60], title=(picked.title or "")[:60])
    return picked, True
