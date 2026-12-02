"""Pydantic schemas for the intent extractor."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ChatMode = Literal["general", "live_audio", "live_visual", "practice"]
PracticeSubFlavor = Literal["qa", "coding"]
MediaIntent = Literal["movies", "music", "sports", "podcasts", "news", "tv"]
HomePlayKind = Literal[
    "music", "movie", "live_tv", "sports", "podcast", "audiobook"
]


class HomePlayIntent(BaseModel):
    """Structured "play X" envelope for Wave B Adi→Home handoff.

    When the user types something like "play Get Lucky", "watch a documentary",
    or "listen to lofi beats" in Adi chat, the agent fills this so the frontend
    can call POST /v1/home/play and route the result to the persistent home
    player. The coarse `mediaIntent` field above stays around for the legacy
    NotifyMeModal path until that's deleted.
    """

    query: str = Field(..., min_length=1, max_length=200)
    kind: HomePlayKind | None = None
    # True ⇒ start a continuous music station (radio), not a one-shot play.
    # Set only for music asks that read as "put on some music" / "play <genre>" /
    # "start a radio" rather than "play <this exact song>". Additive + defaults
    # False, so an older frontend simply ignores it (backwards-compatible).
    continuous: bool = False


class IntentResult(BaseModel):
    mode: ChatMode = Field(default="general")
    topic: str | None = None
    language: str | None = None
    practiceSubFlavor: PracticeSubFlavor | None = None
    practiceQuestionCount: int | None = None
    documentsToAttach: bool = False
    needsClarification: str | None = None
    # Legacy coarse-feature flag for the NotifyMeModal path. Stays until
    # all "unshipped media feature" notify chips are retired.
    mediaIntent: MediaIntent | None = None
    # Wave B — when a "play X" / "watch X" / "listen to X" message arrives,
    # the agent extracts a structured envelope so the frontend can launch
    # the persistent home player instead of running a regular chat turn.
    homePlay: HomePlayIntent | None = None


class IntentRequest(BaseModel):
    input: str = Field(..., min_length=1, max_length=2000)
