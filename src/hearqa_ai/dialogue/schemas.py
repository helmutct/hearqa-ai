"""Pydantic schemas for /v1/dialogue/generate.

Admin-only feature for generating two-person dialogues for HearQA's
language-learning / interview-practice content. The Java
DialogueService keeps DDB persistence + Polly TTS orchestration;
this endpoint owns ONLY the AI call.

Wire shape mirrors the legacy Java ``generateDialogueViaAi``
contract: input is ``prompt + language + line_count``; output is
an ordered list of ``{speaker, text}`` pairs with speakers
strictly alternating between "A" and "B" (the model may run two
A-lines in a row, but never a non-A/B speaker).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Hard caps from the legacy Java endpoint (admin tool; nothing
# user-facing). Bumping these requires Polly cost re-estimation —
# every line is a separate TTS call.
MIN_LINES = 2
MAX_LINES = 40


class DialogueLine(BaseModel):
    """One speaker + text pair. The speaker MUST be "A" or "B"; the
    PydanticAI tool_use enforces this at the schema level so a
    drift-y model can't sneak in ``"Narrator"`` or empty strings."""

    speaker: Literal["A", "B"] = Field(
        description='Speaker label. Must be exactly "A" or "B".',
    )
    text: str = Field(
        min_length=1,
        max_length=500,
        description=(
            "What the speaker says. No stage directions, no "
            "speaker-name prefix, no quote marks - just the spoken "
            "text."
        ),
    )


class DialogueGenerateRequest(BaseModel):
    """Inbound payload from Java DialogueService."""

    prompt: str = Field(
        min_length=1,
        max_length=2000,
        description="Free-text description of the dialogue scenario.",
    )
    language: str = Field(
        default="en-US",
        max_length=16,
        description="BCP-47 language tag the dialogue should be in.",
    )
    line_count: int = Field(
        ge=MIN_LINES,
        le=MAX_LINES,
        description="Number of dialogue lines to generate.",
    )


class DialogueGenerateResponse(BaseModel):
    """Outbound shape: ordered list of ``DialogueLine``. Matches
    the wire shape Java's ``parseDialogueLines`` was constructing
    from prose - the difference is we now enforce the structure at
    the model boundary via PydanticAI tool_use instead of parsing
    JSON out of free-text."""

    lines: list[DialogueLine] = Field(
        min_length=MIN_LINES,
        max_length=MAX_LINES,
    )


__all__ = [
    "MAX_LINES",
    "MIN_LINES",
    "DialogueGenerateRequest",
    "DialogueGenerateResponse",
    "DialogueLine",
]
