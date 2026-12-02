"""Pydantic schemas for /v1/session-summary.

Wire shape principles (post-A2-redo):

- Python owns the data access. Java's thin proxy passes only the
  identifiers + lifecycle flags — Python reads SessionMessages, the
  UserSession, the cached SessionSummary, and writes the result.
- The request carries ``user_id`` from Java's trusted call (Java
  validated Cognito JWT upstream). Python does not re-validate the
  JWT for this server-to-server call.
- Response is the legacy envelope the frontend already consumes —
  ``status`` (ok/cached/no_content/generation_failed) plus the same
  fields Java's FrontendController emitted before the migration.
  The new path is wire-compatible with the old frontend client.

Internal-only types (TranscriptLine, QaPair, PhotoSnippet, the
4-section ``SessionSummaryResponse`` from the agent) live inside the
agent boundary — they no longer cross the HTTP wire.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class TemplateType(StrEnum):
    """Session scenario. Mirrors live_ai.schemas.TemplateType — the
    summary endpoint uses the same six values to look up the template
    persona prefix from the live-AI prompt builder."""

    INTERVIEW = "interview"
    EXAM = "exam"
    CERTIFICATION = "certification"
    PRESENTATION = "presentation"
    CONVERSATION = "conversation"
    PRACTICE = "practice"


# ---------- Internal agent shapes (NOT on the HTTP wire) --------------------


class TranscriptLine(BaseModel):
    """One line of session transcript."""

    speaker: str = Field(default="Speaker", max_length=120)
    content: str = Field(max_length=4000)
    speaker_is_user: bool = False


class QaPair(BaseModel):
    """One step in the Q&A timeline."""

    kind: Literal["question", "response"]
    content: str = Field(max_length=8000)


class PhotoSnippet(BaseModel):
    """The OCR text of a session photo."""

    ocr_text: str = Field(default="", max_length=4000)


class AgentSummaryInput(BaseModel):
    """Internal payload the agent consumes after the repository read
    + PII redaction pass. Not on the HTTP wire.

    Kept as a Pydantic model so the prompt builder + agent stay
    typed-input + structured-output — the test suite mocks at this
    layer without touching the DDB layer."""

    template: TemplateType = TemplateType.CONVERSATION
    subject: str | None = None
    language: str = "en-US"
    transcripts: list[TranscriptLine] = Field(default_factory=list)
    qa_pairs: list[QaPair] = Field(default_factory=list)
    photos: list[PhotoSnippet] = Field(default_factory=list)
    doc_count: int = Field(default=0, ge=0)
    session_duration_minutes: int | None = None


class AgentSummaryOutput(BaseModel):
    """Structured tool_use output from the agent. PydanticAI enforces
    the shape; the router serialises it as JSON for storage."""

    key_points: list[str] = Field(default_factory=list, max_length=20)
    action_items: list[str] = Field(default_factory=list, max_length=20)
    questions_and_answers: list[str] = Field(default_factory=list, max_length=30)
    highlights: list[str] = Field(default_factory=list, max_length=20)


# ---------- HTTP wire types ------------------------------------------------


class SessionSummaryRequest(BaseModel):
    """Inbound payload for POST /v1/session-summary.

    Java FrontendController.generateSessionSummary validates Cognito
    auth, resolves the user, and forwards the minimum identifiers
    here. Optional overrides (template/subject/language) preserve the
    legacy contract where the frontend could pass scenario-context the
    persisted UserSession did not carry.
    """

    user_id: str = Field(min_length=1, max_length=256)
    session_id: str = Field(min_length=1, max_length=256)
    force: bool = Field(default=False)

    # Optional overrides. When the persisted UserSession carries these,
    # they take precedence; the overrides fill in only when the session
    # row is missing the field (legacy rows).
    template: TemplateType | None = None
    subject: str | None = Field(default=None, max_length=2000)
    language: str | None = Field(default=None, max_length=16)


class SessionSummaryResponse(BaseModel):
    """Wire-compatible envelope matching the legacy Java response.

    Java's FrontendController.generateSummaryInternal returned a dict
    with these keys; the frontend consumes them as-is. We preserve
    that contract verbatim so the website portal does not need to
    change.
    """

    status: Literal["ok", "cached", "no_content", "generation_failed"]
    sessionId: str
    template: str
    subject: str | None = None
    language: str
    summary: str | None = None  # JSON string when present
    generatedAt: int | None = None
    sessionDurationMinutes: int | None = None
    messagesUsed: int | None = None
    message: str | None = None  # human-readable explanation for non-OK statuses
    errorMessage: str | None = None
