"""Ask the model who recorded a song, when Last.fm cannot say.

WHY THIS EXISTS
===============
Attribution gates the whole quota strategy: no artist means no `track_key`,
which means a song already sitting in the index is re-searched for 100 units.
Measured on the 50 distinct queries the live index has seen, Last.fm abstains
on 25 — and 8 of those are real songs it simply does not know well enough.

Last.fm answers "who scrobbles this", not "who recorded this", so it fails
hardest on exactly the catalogue this product exists to reach. Measured live,
`canonical_artist` returns None for all of:

    du hast   raga jog   rolling in the deep   tum hi ho

while Nova Micro answers Rammstein, Ravi Shankar, Adele and Arijit Singh. That
is not a marginal gain — "Tum Hi Ho" is one of the biggest songs in India.

WHY IT IS SAFE TO ASK A MODEL HERE
==================================
The output is written to a TTL-less index, so a wrong answer is frozen. Three
properties make that acceptable, and all three were measured, not assumed:

1. **It abstains under ambiguity.** "hello", "angel", "believe", "shallow",
   "idol", "lemon" — every title where several real artists compete — returned
   an empty string. So did both nonsense strings. The model declines exactly
   where a confident wrong answer would be most expensive.

2. **Its one systematic error is caught structurally.** Given a bare ARTIST
   name ("queen", "radiohead", "netinho de paula"), it echoes the name back as
   if it were a song. That would mint junk rows keyed `queen|queen`. The guard
   is not a prompt tweak but a structural check — if removing the artist from
   the query leaves nothing, there was no title — which caught 5 of 5 echoes
   while keeping 3 of 3 real songs.

3. **It is only consulted where Last.fm already gave up**, so it can never
   override a sourced answer, only fill a hole.

COST
====
Nova Micro, ~$0.000024 per call — 1M attributions is about $24. One avoided
YouTube search is 100 units of a 10,000/day pool that cannot be bought at any
price. Spending model tokens to save quota is the correct direction of trade.

The answer is cached by the caller under the same key as a Last.fm answer, so
a given title costs at most one model call, ever.

WHEN THIS IS REACHED AT ALL
===========================
Only where Last.fm has genuinely nothing. `canonical_artist` now answers the
long tail structurally before falling through to here — an existence check
(`performs_track`) instead of a 50,000-listener popularity floor, and a
genre-tag check instead of trusting an obscure band that happens to share a
name with a genre. Measured on a 17-title production set spanning Brazilian
classics, Anglo hits, ambiguous titles and genre phrases: **17/17 correct with
zero calls to this module.** What still arrives here is the real remainder —
"raga jog", "tum hi ho" — songs no listening database attributes.

This module stays per-title deliberately. Batching was considered and is not
worth it: the arrival rate after those gates is low and uncached-once-only, so
a batch would mostly wait for titles that never come. Its three siblings
(`classify`, `verify`, `singalong`) batch at 50 because they score a whole page
of candidates at once, which is a different shape of work.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Short: a slow attribution is worse than none, because it sits on the search
# path. Matches verify.py's budget.
_TIMEOUT_SECONDS = 6.0

# Long enough for "Chitãozinho & Xororó", short enough that a runaway
# generation cannot become a title.
_MAX_ARTIST_CHARS = 60

_PROMPT = (
    "You identify who RECORDED a song.\n"
    "The user gives you a song title, sometimes with the artist's name in it, "
    "in any language.\n"
    "Reply with the performing artist's name ONLY.\n"
    "\n"
    "Reply with an EMPTY STRING when:\n"
    "- the text names an artist or band but no specific song\n"
    "- the text is a genre, mood, era or activity rather than a song\n"
    "- several well-known artists have a song with that exact title\n"
    "- you are not confident\n"
    "\n"
    "Never guess. An empty answer is always better than a wrong one."
)


class _Attribution(BaseModel):
    artist: str = Field(default="")


def _agent():
    """The shared tier-1 factory decides the provider and caches the agent.

    Was a private `lru_cache`d builder pinned to Bedrock. Centralised so an
    outage at one vendor is a config change rather than an incident — see
    `shared/agents.py` for why the switch is explicit and never automatic.
    """
    from hearqa_ai.shared.agents import tier1_agent

    return tier1_agent(system_prompt=_PROMPT, output_type=_Attribution)


class ModelUnavailable(Exception):
    """The model could not be reached — NOT a verdict about the song.

    Exists because callers cache what `guess_artist` returns. A timeout, a
    throttle, an expired key or a denied account used to come back as the same
    plain `None` a genuine abstention returns, so the caller stored "this song
    has no artist" PERMANENTLY, and nothing retries a cached negative.

    Seen at scale: an attribution sweep run against an account where Bedrock
    was denied wrote ~100 unretryable negatives in minutes. Distinguishing the
    two is what lets a caller decline to cache an outage.
    """


async def guess_artist(title: str) -> str | None:
    """Who recorded this? ``None`` when the model DECLINES to answer.

    Raises `ModelUnavailable` when the model could not be reached at all —
    a timeout, throttle, malformed output or missing credentials. Callers that
    cache must not store that as an answer; see the class docstring.
    """
    title = (title or "").strip()
    if not title:
        return None

    try:
        result = await asyncio.wait_for(
            _agent().run(title), timeout=_TIMEOUT_SECONDS
        )
        artist = (result.output.artist or "").strip()
    except Exception as exc:
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("attribute", exc)
        log.info("attribute_model_unavailable", title=title[:40], error=str(exc))
        raise ModelUnavailable(str(exc)) from exc

    if not artist or len(artist) > _MAX_ARTIST_CHARS:
        return None

    # The echo failure: asked about a bare artist name, the model returns that
    # name as though it were a song. Rejected by comparing against the QUERY,
    # not by trusting the prompt — a structural check survives prompt drift and
    # model swaps, which an instruction does not.
    from hearqa_ai.home.discovery import identity

    if identity.normalise(artist) == identity.normalise(title):
        log.info("attribute_model_echoed_query", title=title[:40])
        return None

    log.info("attribute_model_answered", title=title[:40], artist=artist[:40])
    return artist
