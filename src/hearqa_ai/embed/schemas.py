"""Pydantic schemas for /v1/embed.

Single + batch shape on the same endpoint. Batch saves one Bedrock
round-trip per N messages — meaningful when a frontend insert-batch
fires multiple messages at once (e.g. transcription + user reply
landing in the same tick).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Titan Embed Text v2 supports 256 / 512 / 1024 dimensions. Higher
# dimensions = better recall at higher storage cost. 1024 is the
# default per AWS docs; we use it for the production path and let
# tests assert on 256 to keep fixture sizes manageable.
DEFAULT_DIMENSIONS = 1024
SUPPORTED_DIMENSIONS = (256, 512, 1024)


# Per-text and per-batch caps. The per-text cap (8000 chars ≈ 2000
# tokens) matches the live-AI / summary input shape we already trust;
# the batch cap (32 items) is bounded by Bedrock's invoke_model
# concurrency posture — beyond ~32 we'd see throttling rather than
# better latency.
MAX_TEXT_CHARS = 8000
MAX_BATCH_SIZE = 32


class EmbedRequest(BaseModel):
    """Inbound payload for POST /v1/embed.

    Pass EITHER ``text`` (single embed) OR ``texts`` (batch). The
    response shape mirrors what was requested — a single
    ``embedding`` for the single shape, a list of ``embeddings`` for
    the batch shape.
    """

    text: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_TEXT_CHARS,
        description=(
            "Single text to embed. Use this when the caller only has "
            "one item; the response carries a single `embedding` field."
        ),
    )
    texts: list[str] | None = Field(
        default=None,
        max_length=MAX_BATCH_SIZE,
        description=(
            "Batch of texts to embed. Use this for insert-batch paths "
            "where multiple messages land in the same tick. The "
            "response carries an `embeddings` array in the same order."
        ),
    )
    dimensions: Literal[256, 512, 1024] = Field(
        default=DEFAULT_DIMENSIONS,
        description=(
            "Embedding vector dimensionality. 1024 = highest recall "
            "(default), 256 = cheapest storage. The choice is binding "
            "across the corpus — mixing dimensionalities means cosine "
            "similarity becomes incoherent."
        ),
    )
    normalize: bool = Field(
        default=True,
        description=(
            "L2-normalise the returned vector. Cosine similarity over "
            "normalised vectors reduces to a dot product, which is "
            "noticeably faster at retrieval time. Defaults to True; the "
            "few callers who need raw vectors (e.g. exotic metric "
            "spaces) can opt out."
        ),
    )


class EmbedResponse(BaseModel):
    """Response shape for POST /v1/embed.

    Exactly one of ``embedding`` / ``embeddings`` is populated, matching
    which input field the request supplied. ``model_id`` echoes the
    model that produced the vector so callers persisting embeddings
    can store the model identity alongside (mixing model outputs is
    incoherent, same as mixing dimensionalities).
    """

    embedding: list[float] | None = None
    embeddings: list[list[float]] | None = None
    dimensions: int = DEFAULT_DIMENSIONS
    model_id: str = ""
    input_token_count: int = Field(
        default=0,
        description=(
            "Sum of inputTextTokenCount across the request. Useful for "
            "downstream cost accounting; the caller can decide whether "
            "to log / aggregate."
        ),
    )
