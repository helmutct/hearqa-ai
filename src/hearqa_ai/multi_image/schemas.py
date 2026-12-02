"""Pydantic schemas for /v1/multi-image/* endpoints.

These endpoints serve the live-session "user uploaded multiple
photos and asked one question across them" pipeline. The website
(``useMultiImagePipeline.ts``) calls them in two phases:

  1. POST /v1/multi-image/preprocess
     ``rawTexts``: list[str] — per-photo OCR text from the
     ``/v1/extract-text`` calls that already ran.
     Returns: ``cleanedText`` — synthesized + deduplicated.

  2. POST /v1/multi-image/analyze
     ``images``: list[str] — base64-encoded photo bytes (≤ 20).
     ``combined_text``: the cleaned text from phase 1.
     ``user_question``: what the user is actually asking.
     ``template``: scenario tag (interview, exam, ...) that drives
     the framing of the answer.
     ``subject``, ``language``: session context.
     Returns: ``generation`` — the AI answer.

Field-shape compatibility with the legacy Java endpoint is the
*wire* contract — the frontend already expects camelCase field
names from the Java response. We keep the camelCase output via
FastAPI's ``response_model_by_alias=True`` so the frontend's
existing parser is unchanged. The request side accepts both
shapes (Pydantic ``alias`` + ``populate_by_name=True``).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Caps lifted from the Java CameraController: max 20 images, ~270KB
# average per base64 image keeps the Bedrock payload under 6 MB.
MAX_IMAGES = 20
MAX_IMAGE_BASE64_LEN = 12_000_000  # matches /v1/extract-text per-image cap

# Same template values used by the live-AI prompt builder. Keeping
# the strings in lock-step means the shared template-framing module
# can drive both surfaces from one source of truth.
TemplateName = Literal[
    "interview",
    "exam",
    "certification",
    "presentation",
    "conversation",
    "practice",
]


# ---------- Preprocess ----------------------------------------------------


class PreprocessMultiTextRequest(BaseModel):
    """Inbound payload for POST /v1/multi-image/preprocess.

    The frontend already ran OCR on each individual photo (via
    ``/v1/extract-text``) and now wants ONE coherent cleaned text
    that the analyze step can consume.
    """

    model_config = ConfigDict(populate_by_name=True)

    raw_texts: list[str] = Field(
        alias="rawTexts",
        min_length=1,
        max_length=MAX_IMAGES,
        description=(
            "Per-photo OCR text. Empty / whitespace-only entries are "
            "filtered server-side; the request still requires at "
            "least one non-empty entry."
        ),
    )


class PreprocessMultiTextResponse(BaseModel):
    """Outbound shape mirroring the legacy Java contract verbatim so
    the frontend's existing parser doesn't change.

    Uses ``serialization_alias`` (not ``alias``) so the constructor
    accepts the snake_case Python field names AND the wire JSON
    emits camelCase for frontend compatibility."""

    success: bool
    cleaned_text: str = Field(serialization_alias="cleanedText")
    original_text_count: int = Field(serialization_alias="originalTextCount")
    original_length: int = Field(serialization_alias="originalLength")
    cleaned_length: int = Field(serialization_alias="cleanedLength")
    timestamp: int


# ---------- Analyze -------------------------------------------------------


class MultiImageAnalyzeRequest(BaseModel):
    """Inbound payload for POST /v1/multi-image/analyze.

    Same shape the legacy Java endpoint took, with snake_case
    on the wire and the legacy camelCase ``combinedText`` /
    ``userQuestion`` accepted as aliases (the frontend currently
    sends camelCase; the alias keeps it working through the
    rename without a coordinated deploy).
    """

    model_config = ConfigDict(populate_by_name=True)

    images: list[str] = Field(
        min_length=1,
        max_length=MAX_IMAGES,
        description="Base64-encoded image bytes (no data: prefix).",
    )
    combined_text: str = Field(
        default="",
        max_length=40_000,
        alias="combinedText",
        description=(
            "Cleaned OCR text from the preprocess step. Empty when "
            "the caller is single-shotting analyze without "
            "preprocess (small-batch path)."
        ),
    )
    subject: str = Field(default="", max_length=2000)
    language: str = Field(default="en-US", max_length=16)
    user_question: str = Field(
        default="",
        max_length=2000,
        alias="userQuestion",
        description=(
            "What the user is asking about the images. Empty for "
            "the default 'describe / read' flow."
        ),
    )
    template: TemplateName | None = Field(default=None)


class MultiImageAnalyzeResponse(BaseModel):
    """Outbound shape mirroring the legacy Java contract verbatim."""

    success: bool
    generation: str
    image_count: int = Field(serialization_alias="imageCount")
    # Batched-path responses carry the batch count; small-batch
    # responses set it to 1.
    batch_count: int = Field(default=1, serialization_alias="batchCount")
    timestamp: int


__all__ = [
    "MAX_IMAGES",
    "MAX_IMAGE_BASE64_LEN",
    "MultiImageAnalyzeRequest",
    "MultiImageAnalyzeResponse",
    "PreprocessMultiTextRequest",
    "PreprocessMultiTextResponse",
    "TemplateName",
]
