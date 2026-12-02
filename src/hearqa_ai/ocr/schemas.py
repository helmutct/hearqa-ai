"""Pydantic schemas for /v1/extract-text.

Field names match the wire shape the Java side has been emitting since
the original `OcrResponse.java` (snake_case in the JSON body, camelCase
in the Java field accessors). Keeping the wire snake_case means the
website's `/api/users/photos/extract` caller doesn't need to change.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class ContentType(StrEnum):
    """Coarse content classifier for the extracted text.

    The Java helper (`detectContentType` regex switch) is the legacy
    ground truth — we keep its categories so consumers downstream
    (admin filtering, analytics) see the same distribution after the
    cut-over. The model picks one; UNKNOWN is the sink when nothing
    was readable.
    """

    CODE = "code"
    TEXT = "text"
    MATH = "math"
    QUESTION = "question"
    DIAGRAM = "diagram"
    UNKNOWN = "unknown"


# A pragmatic ceiling. The Bedrock image-input limit is 5 MB and our
# upstream photo cap is 10 MB; base64 inflates by ~33% so 12 000 000
# is comfortably above the largest legitimate photo we'd ever receive
# while still rejecting accidental file dumps or DoS attempts before
# the bytes leave the Lambda.
MAX_IMAGE_BASE64_LEN = 12_000_000


class ExtractTextRequest(BaseModel):
    """Inbound payload for POST /v1/extract-text.

    `image_base64` is the raw base64 (no `data:image/...;base64,` prefix).
    The Java caller strips the prefix before forwarding; if a prefix
    sneaks through the agent will still accept it (Bedrock tolerates
    both shapes) but the size guard checks the post-strip length.
    """

    image_base64: str = Field(
        min_length=4,
        max_length=MAX_IMAGE_BASE64_LEN,
        description=(
            "Image as raw base64 (no data: URI prefix). Forwarded to "
            "Bedrock as a single image_block in the Anthropic Messages "
            "API."
        ),
    )
    media_type: str = Field(
        default="image/jpeg",
        description=(
            "MIME type of the decoded image. Bedrock requires this on "
            "the image block. JPEG default matches the website's photo "
            "capture pipeline."
        ),
    )


class OcrResponse(BaseModel):
    """Structured OCR result.

    PydanticAI populates this from the tool_use call; no manual JSON
    parsing. Every field is required on the model side — the agent
    cannot return a partial response. The endpoint normalises blank
    extractions to ``success=False`` regardless of what the model
    reported, so downstream code can trust the flag.
    """

    extracted_text: str = Field(
        description=(
            "The text extracted from the image, exactly as it appears. "
            "Preserves line breaks, indentation, and special characters."
        ),
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description=(
            "Model's self-reported confidence in the extraction. The "
            "Java side used to recompute this from text-length heuristics; "
            "we trust the model directly because PydanticAI enforces the "
            "0.0–1.0 bound at validation time."
        ),
    )
    content_type: ContentType = Field(
        description="One of the ContentType enum values."
    )
    language: str = Field(
        default="en",
        max_length=8,
        description=(
            "BCP-47 language tag detected in the text. Two-letter code "
            "is acceptable. Defaults to 'en' when the model is unsure."
        ),
    )
    success: bool = Field(
        description=(
            "True iff any readable text was found. The endpoint forces "
            "this to False on blank extractions even if the model said "
            "True — defence against silent zero-length 'successes'."
        ),
    )
