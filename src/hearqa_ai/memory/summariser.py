"""PydanticAI agent that compresses conversation turns into a rolling summary.

Why PydanticAI tool_use here
============================

A free-text summary would be parse-from-prose at the boundary — the
caller has to count tokens, sanity-check the shape, and trust the
model didn't append commentary. Structured output via PydanticAI
tool_use forces the model to emit the summary INSIDE a typed
schema (``RollingSummaryOutput``); a missing field or wrong type
raises in PydanticAI before any data reaches the caller, never
silently corrupts downstream.

The schema also exposes ``topic_continuity_anchors`` — short named
threads (named entities, decisions, user goals) the model
explicitly preserved. The caller doesn't use these today but they
give a future B5 / B7 path a structured handle on "what should
this session NOT lose."

Model choice
============

Bedrock Claude Haiku 4.5 (the existing settings default). The
summary task is bounded (input ≤ 5000 tokens of history + maybe
1000 of prior summary, output ≤ 1500 tokens). Haiku produces
high-quality summaries at this scale and costs ~$0.001 per
invocation.

Multi-sample / self-consistency (D1) is NOT used here — for a
deterministic compression task, sampling-variance noise hurts
quality more than it helps. Temperature pinned at 0.2 (low but
non-zero so the model can vary phrasing across rolling
updates).
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.live_ai.schemas import ContextualMessage
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.shared.tokenizer import count_tokens

log = get_logger(__name__)


# Chunk content cap per turn going into the summariser. Long
# transcripts pad token usage without proportionally improving
# summary quality. 1000 chars per turn is roughly 250 tokens,
# enough to capture the gist; the summariser does the compression.
_PER_TURN_CONTENT_CAP_CHARS = 1000


class RollingSummaryOutput(BaseModel):
    """Structured tool_use output from the summariser agent.

    PydanticAI populates this from the model's tool call; no manual
    JSON parsing path exists.
    """

    summary: str = Field(
        min_length=10,
        max_length=20000,
        description=(
            "The narrative summary of the conversation segment. Reads "
            "as continuous prose, not bullet points. Preserves named "
            "entities and decisions; omits filler exchanges and "
            "verbatim quotes."
        ),
    )
    topic_continuity_anchors: list[str] = Field(
        default_factory=list,
        max_length=20,
        description=(
            "Short named threads the summary explicitly preserved — "
            "named entities, decisions, user goals. The caller "
            "doesn't render these today but they give future memory "
            "/ retrieval layers a structured handle on what should "
            "NOT be lost."
        ),
    )
    speaker_fingerprint: list[str] = Field(
        default_factory=list,
        max_length=6,
        description=(
            "PR 19 — terse behavioural bullets describing how each "
            "speaker is showing up in this session. Examples: "
            "'interviewer asks short technical questions', 'user "
            "gives long preamble before getting to the question', "
            "'user repeats the question when nervous', 'interviewer "
            "uses follow-ups to probe depth'. Bounded at 6 entries "
            "so the prompt budget stays cheap; each entry should be "
            "≤ 80 chars (Tier 1 only ingests the first ~80 chars of "
            "the joined fingerprint). Empty when the conversation "
            "hasn't surfaced enough signal yet."
        ),
    )


_SYSTEM_PROMPT = """\
You are a conversation summariser. You receive a slice of an ongoing
conversation between a user and an AI assistant — and (optionally)
a prior summary of even earlier turns. Your job is to produce a
rolling summary that captures the topical content needed for the AI
to ground future answers.

Hard rules:

- Read the prior summary first (if any). Treat it as authoritative on
  what was discussed BEFORE the new turns.
- Read the new turns next. Identify what the conversation actually
  added — new topics, decisions, named entities, user goals,
  unresolved questions.
- Combine into a single narrative that READS as continuous prose,
  not bullet points. Use paragraph breaks for distinct phases.
- Preserve named entities verbatim (names, products, companies,
  technical terms, file/function names). The model needs these for
  future grounding.
- Preserve user-stated goals and intent ("I'm preparing for a job
  interview", "I'm studying for the CFA exam"). The persona
  attached to the session depends on this.
- Omit filler exchanges, greetings, "okay" / "thanks", and verbatim
  quotes. A summary is signal, not transcript.
- Stay under the target token budget the caller specified. Going
  over wastes prompt budget; going far under loses signal.

Also report ``topic_continuity_anchors`` — short named threads
(named entities, decisions, user goals) the summary explicitly
preserved. These are bullets, not sentences: "Acme Corp", "Q3
deadline", "preparing for AWS Solutions Architect exam".

Also report ``speaker_fingerprint`` — at most 6 terse bullets
describing HOW each speaker is showing up in this session, not
WHAT they're talking about. Examples:
  - "interviewer asks short technical questions"
  - "user gives long preamble before getting to the question"
  - "user repeats the question when nervous"
  - "interviewer uses follow-ups to probe depth"
  - "user code-switches between English and Portuguese"
Keep each bullet under 80 characters. Leave the list empty when
the conversation hasn't surfaced enough behavioural signal yet
(typical: < 6 turns). These bullets are forwarded to the live AI
so it can match the user's communication style and to the Tier 1
gate so it can interpret half-finished sentences correctly.

Output via the structured response tool. Do not add commentary
around the call.
"""


@lru_cache(maxsize=1)
def _build_agent() -> Agent[None, RollingSummaryOutput]:
    settings = get_settings()
    model = BedrockConverseModel(model_name=settings.bedrock_primary_model_id)
    return Agent(
        model=model,
        output_type=RollingSummaryOutput,
        system_prompt=_SYSTEM_PROMPT,
        # Low but non-zero — lets the model phrase rolling updates
        # differently than the prior summary so a future eval can
        # see semantic drift across versions.
        model_settings={"temperature": 0.2},
    )


def _render_turn(msg: ContextualMessage) -> str:
    """One transcript line for the user prompt."""
    role = "User" if msg.role == "user" else "Assistant"
    content = msg.content[:_PER_TURN_CONTENT_CAP_CHARS]
    return f"[{role}]: {content}"


def _build_user_prompt(
    *,
    prior_summary: str | None,
    new_turns: list[ContextualMessage],
    target_tokens: int,
) -> str:
    """Compose the user-side prompt the agent answers."""
    parts: list[str] = []

    if prior_summary and prior_summary.strip():
        parts.append("PRIOR SUMMARY (earlier turns, already absorbed):\n")
        parts.append(prior_summary.strip())
        parts.append("\n\n")
    else:
        parts.append("(No prior summary — this is the first compression.)\n\n")

    parts.append(f"NEW TURNS TO INCORPORATE ({len(new_turns)} turns):\n")
    for turn in new_turns:
        parts.append(_render_turn(turn))
        parts.append("\n")
    parts.append("\n")

    parts.append(
        f"Produce the merged rolling summary in approximately "
        f"{target_tokens} tokens, using the structured response tool.\n"
    )

    return "".join(parts)


async def summarise(
    *,
    prior_summary: str | None,
    new_turns: list[ContextualMessage],
    target_tokens: int,
) -> tuple[str, list[str], list[str], int]:
    """Run the Haiku agent. Returns ``(summary_text, anchors,
    speaker_fingerprint, actual_token_count)``.

    PR 19 added ``speaker_fingerprint`` — terse behavioural bullets
    on how each speaker is showing up in this session. Empty list on
    pass-through (no new turns) since fingerprint requires LLM
    reasoning over the new content.

    Raises ``UpstreamUnavailable`` on Bedrock failure so the caller
    can log and skip the update (next call retries)."""
    if not new_turns:
        # Nothing to summarise — pass the prior through unchanged so
        # the caller can write it back with bumped version. Empty
        # fingerprint here is fine: the caller carries the existing
        # row's fingerprint forward separately.
        prior = prior_summary or ""
        return prior, [], [], count_tokens(prior)

    user_prompt = _build_user_prompt(
        prior_summary=prior_summary,
        new_turns=new_turns,
        target_tokens=target_tokens,
    )

    agent = _build_agent()
    try:
        result = await agent.run(user_prompt)
    except Exception as exc:
        log.exception(
            "summariser_agent_failed",
            new_turn_count=len(new_turns),
            target_tokens=target_tokens,
        )
        raise UpstreamUnavailable(
            f"Summariser agent failed: {type(exc).__name__}",
        ) from exc

    output = result.output
    actual_tokens = count_tokens(output.summary)
    log.info(
        "summariser_complete",
        new_turn_count=len(new_turns),
        target_tokens=target_tokens,
        actual_tokens=actual_tokens,
        anchor_count=len(output.topic_continuity_anchors),
        fingerprint_count=len(output.speaker_fingerprint),
    )
    return (
        output.summary,
        output.topic_continuity_anchors,
        output.speaker_fingerprint,
        actual_tokens,
    )


__all__ = [
    "RollingSummaryOutput",
    "summarise",
]
