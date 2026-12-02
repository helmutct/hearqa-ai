"""Pydantic schemas for /v1/intent-classify.

Admin-only feature for HighIntentPoller (scheduled marketing
prospector). Classifies a single online post against HearQA's
scenarios + urgency tiers; returns structured output the poller
can use without parse-JSON-from-prose drift.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Tier enum: 1=critical (within 7d), 2=soon (2-4 weeks),
# 3=eventual, 4=not urgent / off-topic. Pinned as literal-int so
# a model returning 99 fails at validation, not silently propagated.
UrgencyTier = Literal[1, 2, 3, 4]


# Scenario enum lifted from the Java prompt verbatim. Stale
# strings here = drift from the poller's downstream filtering.
TopicMatch = Literal[
    "interview",
    "exam",
    "cert",
    "presentation",
    "sales",
    "none",
]


class IntentClassifyRequest(BaseModel):
    """Inbound payload from Java HighIntentPoller. Field shape
    mirrors the legacy ``Candidate`` record so the swap is a
    one-line caller change."""

    title: str = Field(default="", max_length=500)
    snippet: str = Field(default="", max_length=2000)
    source: str = Field(default="", max_length=64)


class IntentClassifyResponse(BaseModel):
    """Structured classification. Returned directly to Java; the
    poller's ``Classification`` record fields line up 1:1."""

    urgency_tier: UrgencyTier = Field(
        description=(
            "1=critical (within 7 days), 2=soon (2-4 weeks), "
            "3=eventual, 4=not urgent or off-topic."
        ),
    )
    topic_match: TopicMatch = Field(
        description="Which HearQA scenario the post matches.",
    )
    tool_recommendation_signal: bool = Field(
        description=(
            "True iff the post explicitly asks for tool / "
            "product recommendations."
        ),
    )
    suggested_response: str = Field(
        default="",
        max_length=400,
        description=(
            "A 100-200 character genuinely helpful reply. "
            "Mentions HearQA only if clearly relevant; no pitchy "
            "spam."
        ),
    )


__all__ = [
    "IntentClassifyRequest",
    "IntentClassifyResponse",
    "TopicMatch",
    "UrgencyTier",
]
