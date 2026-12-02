"""Pydantic schemas for /v1/category-classify.

`SessionCategory` is the closed-set the classifier picks from. It mirrors
the values the (now-deleted) Java enum carried, with one addition:
`UNCATEGORIZED` exists as a safe sink when the subject text is empty or
the model returns something we don't recognise. The Java code returned
`null` in that case; we return an explicit enum value so downstream
consumers don't have to nil-check.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class SessionCategory(StrEnum):
    """Top-level analytics buckets a session can fall into.

    Closed enum — every classifier output is one of these. Order is the
    legacy order the Java enum used (we want the migration to keep
    aggregate counts comparable across the cut-over even though no
    consumer actually reads category yet).
    """

    TECHNICAL_INTERVIEW = "TECHNICAL_INTERVIEW"
    CODING_ASSESSMENT = "CODING_ASSESSMENT"
    EXAM_PREPARATION = "EXAM_PREPARATION"
    ACADEMIC_LECTURE = "ACADEMIC_LECTURE"
    BUSINESS_MEETING = "BUSINESS_MEETING"
    SALES_CONVERSATION = "SALES_CONVERSATION"
    LANGUAGE_LEARNING = "LANGUAGE_LEARNING"
    MEDICAL_LEGAL = "MEDICAL_LEGAL"
    CREATIVE = "CREATIVE"
    CONFERENCE = "CONFERENCE"
    ACCESSIBILITY = "ACCESSIBILITY"
    PERSONAL = "PERSONAL"
    OTHER = "OTHER"
    UNCATEGORIZED = "UNCATEGORIZED"


class CategoryClassifyRequest(BaseModel):
    """Inbound payload for POST /v1/category-classify."""

    subject: str = Field(
        min_length=0,
        max_length=2000,
        description=(
            "User-entered session topic. Blank subjects short-circuit to "
            "UNCATEGORIZED without firing Bedrock — there's nothing to "
            "classify and we don't want to pay for a no-op call."
        ),
    )


class CategoryClassifyResponse(BaseModel):
    """Structured classifier output.

    PydanticAI populates this from the tool_use call; no manual JSON
    parsing. `confidence` is the model's self-reported confidence — used
    by downstream code to decide whether the category is worth storing
    or whether the subject is genuinely ambiguous and we should leave
    the session UNCATEGORIZED.
    """

    category: SessionCategory = Field(
        description="One of the SessionCategory enum values.",
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description=(
            "Self-reported confidence in the bucket choice. Values below "
            "0.5 are surfaced to the caller but the caller decides whether "
            "to act on them — the classifier does not force-rewrite to "
            "UNCATEGORIZED so we don't lose signal at the boundary."
        ),
    )
    reasoning: str = Field(
        default="",
        max_length=200,
        description=(
            "One sentence of self-explanation from the model. Useful for "
            "debugging mis-classifications offline; not surfaced to users."
        ),
    )
