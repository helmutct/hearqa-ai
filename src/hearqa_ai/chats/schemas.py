"""Pydantic schemas for the /v1/chats/* endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ChatType = Literal["general", "live_audio", "live_visual", "practice", "home"]
MessageRole = Literal["user", "assistant", "system", "live_transcript"]


class ChatMessage(BaseModel):
    messageId: str
    role: MessageRole
    content: str
    systemVariant: str | None = None
    attachedFileIds: list[str] = Field(default_factory=list)
    createdAt: datetime


class Chat(BaseModel):
    chatId: str
    chatType: ChatType
    projectId: str | None = None
    title: str
    topic: str | None = None
    status: Literal["active", "ended", "idle"]
    createdAt: datetime
    updatedAt: datetime
    endedAt: datetime | None = None
    messageCount: int = 0
    # Per-chat session config (input / output / self-voice filter / practice)
    # so resume reopens the chat in its exact mode. Absent ⇒ mode defaults.
    options: dict | None = None


class ChatWithMessages(Chat):
    messages: list[ChatMessage] = Field(default_factory=list)


class CreateChatRequest(BaseModel):
    chatType: ChatType
    projectId: str | None = None
    title: str | None = None
    topic: str | None = None
    options: dict | None = None


class UpdateChatRequest(BaseModel):
    """Body for PATCH /v1/chats/{id} — rename a chat (manual rename, or the
    auto-title derived from the first user message)."""

    title: str = Field(..., min_length=1, max_length=200)


class AutoTitleRequest(BaseModel):
    """Body for POST /v1/chats/{id}/autotitle — generate an LLM title from the
    first user message. Only applied while the chat still has its default name
    (never clobbers a manual rename)."""

    firstMessage: str = Field(..., min_length=1, max_length=4000)


class EndLiveSessionRequest(BaseModel):
    """Body for POST /v1/chats/{id}/transcript — persists ONE
    live_transcript message when a live session stops so a listen-only
    session (where the assistant never answered) is still visible in
    history and resumable."""

    transcript: str = Field(..., min_length=1, max_length=20_000)


class InlineImage(BaseModel):
    """A photo/screenshot the user attached, carried INLINE (base64) so the
    model can READ the actual image as a vision block — not just its OCR text.
    The frontend downscales before encoding to keep the request small. The S3
    upload still happens in parallel (for OCR/RAG grounding + persistence); the
    inline copy is what makes Adi see code layout, diagrams, math, and tables
    faithfully, and lets N photos of one challenge be understood together."""

    # Anthropic's supported image media types on Bedrock.
    mediaType: Literal["image/jpeg", "image/png", "image/webp", "image/gif"] = (
        "image/jpeg"
    )
    # Base64 of the (downscaled) image. ~6 MB raw → ~8M base64 chars ceiling;
    # the frontend targets ~1280px/JPEG so real payloads are far smaller.
    dataBase64: str = Field(..., min_length=1, max_length=8_000_000)
    # What the OCR pass decided this image holds ("code" / "question" / "math"
    # / "diagram" / "text"). The client already receives this from
    # /v1/extract-text; sending it back lets the prompt carry only the answer
    # format that applies, instead of all 23. Optional: absent means "no
    # verdict", which sends every format — the previous behaviour.
    contentType: str | None = None


class RecentTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=4000)


class CreateMessageRequest(BaseModel):
    # May be EMPTY when the turn carries media (inlineImages / attachedFileIds):
    # the frontend sends only the transcription/media and the BACKEND owns the
    # solve instruction (never the frontend). The backend fills a model-only
    # instruction + persists a neutral marker, so no prompt text is authored
    # client-side or stored as a visible chat message.
    content: str = Field(default="", max_length=20_000)
    # Documents the user attached to THIS turn (resolved doc ids from the
    # composer upload). The backend scopes RAG retrieval to these (plus the
    # project's pinned files) and pre-bakes their passages, so "attach a doc
    # and ask about it" grounds deterministically on the first question.
    attachedFileIds: list[str] = Field(default_factory=list)
    # Photos/screenshots carried inline (base64) for TRUE vision: the model
    # reads the actual images, treating N attached images as ONE challenge
    # (a multi-file coding problem, a problem set, a diagram). Vision is the
    # primary signal; the attached docs' OCR text rides along as a fallback.
    # Capped so a runaway client can't post an unbounded payload.
    inlineImages: list[InlineImage] = Field(default_factory=list, max_length=8)
    # Elastic fair-use: when the user is past their tier's soft-downgrade
    # threshold (decided upstream by Java's AiBudgetGuard.shouldDowngrade —
    # Java owns quota + usage), the frontend sets this so the chat is served by
    # the cheaper "economy" model (Nova Lite) instead of Haiku. Graceful
    # degradation, never a hard wall. Defaults false (premium model).
    downgrade: bool = Field(default=False)
    # Playback-capability hint from the client. "iptv_only" = a device that can
    # only render the user's own IPTV (the Tizen TV, driven by the phone remote):
    # the media tools resolve EXCLUSIVELY against their channels + VOD and skip
    # the free catalog (YouTube / public domain) the device can't play. Absent /
    # None = a full-capability surface (the PWA player, which plays everything).
    playbackTarget: Literal["iptv_only"] | None = Field(default=None)
    # Surface hint for surface-specific agent behavior. "music" = the Music page's
    # conversational control bar: the player-control tools (enqueue / play next /
    # skip / pause) are enabled and replies are grounded in ``playerContext``.
    surface: Literal["music"] | None = Field(default=None)
    # The user's UI language (2-letter, e.g. "pt"). Drives a "respond in <language>"
    # directive so Adi replies in the user's language — the general/practice/home chat
    # had no such directive (only the live_audio interview path did), so PT users often
    # got English replies. Absent → no directive (model mirrors the user's own text).
    locale: str | None = Field(default=None, max_length=12)
    # Device form-factor hint so the answer LENGTH BUDGET matches the screen — mobile
    # caps at ~3 sentences (read under live pressure on a phone), desktop at ~6. Absent
    # → desktop. The frontend sends "mobile" on a phone-width viewport.
    deviceMode: Literal["mobile", "desktop"] = Field(default="desktop")
    # A lightweight now-playing + up-next snapshot the client sends (plain text)
    # so the agent can answer "what's playing" / "queue more like this" and act on
    # the LOCAL player. Bounded so a client can't post an unbounded payload.
    playerContext: str | None = Field(default=None, max_length=2000)
    # The last few conversation turns the CLIENT sends, used INSTEAD of loading a
    # persisted chat history for ephemeral control surfaces (surface="music"). A
    # play-command is a control event, not a durable conversation — so music turns
    # are stateless server-side (no DDB history replay, no persistence, no rolling
    # summary), and this small rolling window ("more like this" needs ~1-2 turns)
    # is the only context beyond playerContext. Bounded to keep it cheap.
    recentTurns: list[RecentTurn] = Field(default_factory=list, max_length=6)


class ListChatsResponse(BaseModel):
    chats: list[Chat]
    nextCursor: str | None = None
