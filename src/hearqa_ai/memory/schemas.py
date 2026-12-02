"""Pydantic schemas for D5 rolling conversation summaries."""

from __future__ import annotations

from pydantic import BaseModel, Field

# Threshold + window constants. The plan specifies "after 20 turns,
# compress turns 1-10" with rolling expansion at every +10. We
# parameterise these so the live-AI router can override for tests
# without touching production behaviour.
HISTORY_TURNS_BEFORE_SUMMARY = 20
RECENT_TURNS_TO_KEEP_RAW = 10

# Target token lengths for the summary. Rolling growth: 300 covering
# turns 1-10, ~500 for turns 1-20, ~700 for turns 1-30, etc. We don't
# enforce these exactly — the Haiku call is given a target and trusted
# to land near it.
def target_tokens_for_coverage(covered_turn_count: int) -> int:
    """Linear scaling: ~200 tokens per 10 turns of coverage, base 100.
    Caps at 1500 tokens — past that we're absorbing too much detail
    into a single summary and the system prompt budget bites."""
    raw = 100 + (covered_turn_count // 10) * 200
    return min(raw, 1500)


class StoredConversationSummary(BaseModel):
    """The DDB row shape (post-Decimal-conversion).

    ``covered_through_timestamp`` is the timestamp of the LATEST
    turn that's been absorbed into this summary — anything with a
    strictly newer timestamp is still raw in the live-AI's history.
    Using timestamp (not turn count) handles out-of-order delivery
    and resilience to client clock drift better than an integer
    cursor.

    ``covered_turn_count`` is the number of turns absorbed (a
    convenience aggregate). Authoritative cursor is the
    timestamp.
    """

    user_id: str
    session_id: str
    summary_text: str
    covered_through_timestamp: int = Field(
        description="epoch ms of the latest absorbed turn",
    )
    covered_turn_count: int = Field(ge=0)
    target_tokens: int = Field(
        ge=100,
        description="Target length the Haiku call was given. For drift detection.",
    )
    actual_token_count: int = Field(
        ge=0,
        description="Anthropic-tokeniser count on the final summary text.",
    )
    summarised_at: int = Field(
        description="epoch ms when the summary was computed",
    )
    version: int = Field(
        ge=1,
        description=(
            "Monotonic version. Each rolling update bumps by 1. Used "
            "for conditional writes — concurrent updates race with "
            "last-write-wins, but the version field surfaces the "
            "concurrent-update event in logs."
        ),
    )
    model_id: str = Field(
        description="Bedrock model that produced the summary.",
    )
    speaker_fingerprint: list[str] = Field(
        default_factory=list,
        max_length=6,
        description=(
            "PR 19 — terse behavioural bullets describing how each "
            "speaker is showing up in this session. Persisted on the "
            "DDB row alongside the summary text so the live AI gets "
            "the persona signal even when the bullets aren't "
            "regenerated this turn (no new content to summarise)."
        ),
    )


class SummarisationDecision(BaseModel):
    """The orchestrator's decision: do we need to run the summariser,
    and if so what's the scope?

    ``trigger`` is True iff the next call should kick off the
    background summariser task. ``covered_through_timestamp`` and
    ``covered_through_index`` describe the SCOPE of the new summary
    (NOT the existing one) — the task absorbs everything up to and
    including those bounds.
    """

    trigger: bool = False
    covered_through_timestamp: int = 0
    covered_through_index: int = 0
    # The existing summary's text (for the summariser to build on).
    # None on the first compression (no prior summary exists yet).
    existing_summary_text: str | None = None
    existing_version: int = 0
