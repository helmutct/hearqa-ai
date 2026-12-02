"""Practice schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PracticeSubFlavor = Literal["qa", "coding"]


class ChallengeRequest(BaseModel):
    chatId: str
    subFlavor: PracticeSubFlavor
    questionNumber: int = Field(..., ge=1, le=100)
    totalQuestions: int = Field(..., ge=1, le=100)
    userIntent: str | None = None


class ChallengeResponse(BaseModel):
    challenge: str


class EvaluationRequest(BaseModel):
    chatId: str
    subFlavor: PracticeSubFlavor
    challenge: str
    userAnswer: str
    # What the user said they are rehearsing for, verbatim. The scoring
    # weights differ by SHAPE (a sales objection is not scored like a
    # presentation Q&A), and this free-text line is the only signal that
    # carries the shape — `subFlavor` is just qa|coding. Optional: absent
    # (older clients, or a user who typed nothing) simply scores on the
    # balanced default.
    userIntent: str | None = None


class EvaluationResponse(BaseModel):
    raw: str
    score: float | None = None
    maxScore: float | None = None
    strengths: list[str] = Field(default_factory=list)
    improvements: list[str] = Field(default_factory=list)
    modelAnswer: str | None = None
