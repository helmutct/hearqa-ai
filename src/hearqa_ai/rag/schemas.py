"""Pydantic schemas for /v1/rag/*.

Wire shape design notes
=======================

  - **Index** takes the full document content as a string. We do NOT
    accept S3 keys here — the caller (Java backend) is expected to
    fetch and pass the bytes. This keeps Python's IAM tight (no S3
    read for arbitrary user-docs paths) and the indexing surface
    pure: in → text, out → chunk count.

  - **Search** returns chunks with their similarity scores so the
    caller can inspect / re-rank / threshold before pasting into a
    prompt. Score is the L2-normalised cosine in [0, 1] clamped.

  - **Document scope on Search** is an optional list of doc IDs.
    Empty list = search all of the user's indexed docs. Non-empty
    = restrict to those docs only (the typical session-attached
    docs flow).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Cap on indexed document content. Matches the existing live-AI cap
# on reference_context (20 000 chars ≈ 5000 tokens). Larger docs need
# to be summarised or chunked upstream before reaching the index path.
MAX_DOC_CONTENT_CHARS = 200_000


class RagIndexRequest(BaseModel):
    """Index (or re-index) a document for a user.

    Re-indexing the same ``(user_id, doc_id)`` pair atomically replaces
    the prior chunks. The caller (Java backend) calls this after a
    successful document extraction (PDF → text via Textract, image →
    OCR text, video → Gemini transcript).
    """

    user_id: str = Field(min_length=1, max_length=256)
    doc_id: str = Field(min_length=1, max_length=256)
    content: str = Field(
        min_length=1,
        max_length=MAX_DOC_CONTENT_CHARS,
        description=(
            "The full extracted text of the document. Chunked + "
            "embedded server-side."
        ),
    )
    chunk_size_tokens: int = Field(
        default=1000,
        ge=100,
        le=4000,
        description=(
            "Optional override of the chunk size. The plan's default "
            "of 1000 covers ~750 words of prose; smaller chunks "
            "improve precision at the cost of recall."
        ),
    )
    overlap_tokens: int = Field(
        default=200,
        ge=0,
        le=2000,
        description=(
            "Token overlap between consecutive chunks. Must be < "
            "chunk_size_tokens (enforced at the chunker boundary)."
        ),
    )


class RagIndexResponse(BaseModel):
    user_id: str
    doc_id: str
    chunks_written: int
    chunks_deleted: int = Field(
        description=(
            "Number of stale chunks deleted from a prior index of the "
            "same doc. Non-zero on re-indexes."
        ),
    )
    embed_token_count: int = Field(
        description="Total tokens billed by the embedding model.",
    )


class RagSearchRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=256)
    query: str = Field(
        min_length=1,
        max_length=8000,
        description="The question / search query — embedded server-side.",
    )
    doc_ids: list[str] | None = Field(
        default=None,
        max_length=100,
        description=(
            "Optional restriction to a subset of the user's indexed "
            "docs. None or empty = search all docs for the user."
        ),
    )
    top_k: int = Field(
        default=25,
        ge=1,
        le=200,
        description=(
            "Number of top-scoring chunks to return. The plan picks "
            "25 as the default — high enough to feed a reranker (D4) "
            "with adequate recall, low enough to keep the response "
            "compact."
        ),
    )
    min_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description=(
            "Optional similarity threshold. Chunks below this are "
            "dropped. Default 0.0 = no thresholding; the caller can "
            "filter or the reranker can re-score."
        ),
    )
    rerank: bool = Field(
        default=True,
        description=(
            "D4 — when True (default), run hybrid retrieval: vector + "
            "BM25 → union → Cohere multilingual rerank → top_k. When "
            "False, fall back to vector-only (the pre-D4 behaviour). "
            "Hybrid is the production default; the False path exists "
            "for tests / local-dev environments without Cohere config."
        ),
    )


class RetrievedChunk(BaseModel):
    """One result from /v1/rag/search.

    ``content`` is the chunk text verbatim; the caller pastes this
    into the LLM prompt. ``score`` is the cosine similarity to the
    query, in [0, 1].
    """

    doc_id: str
    chunk_idx: int
    content: str
    score: float = Field(ge=0.0, le=1.0)
    token_count: int = Field(
        description=(
            "Token count of the chunk content. Lets the caller stay "
            "within the LLM's input budget when concatenating "
            "multiple chunks."
        ),
    )
    start_offset: int
    end_offset: int


class RagSearchResponse(BaseModel):
    """Top-K chunks ranked by similarity. Empty list = no indexed
    chunks for this user (or none above min_score)."""

    chunks: list[RetrievedChunk] = Field(default_factory=list)
    embed_token_count: int = Field(
        description="Tokens billed by the embedding model for the query.",
    )
    total_chunks_searched: int = Field(
        description=(
            "How many of the user's chunks were scored. Useful for "
            "observability: a tiny total_chunks_searched on a user "
            "who should have a populated library indicates an "
            "indexing gap."
        ),
    )


class RagDeleteResponse(BaseModel):
    user_id: str
    doc_id: str
    chunks_deleted: int


class RagHealthResponse(BaseModel):
    status: Literal["ok"]


class WhisperPromptSeedResponse(BaseModel):
    """PR 11 — top-K proper-noun entities extracted from the user's
    indexed RAG corpus, formatted as a single Whisper ``prompt``
    string. The CF Worker forwards it on every transcribe() call so
    Whisper biases its output toward correctly capitalizing and
    spelling user-uploaded names + technical terms.

    Empty prompt = no indexed documents for the requested scope;
    the CF Worker keeps its existing user-typed prompt fallback.
    """

    prompt: str = Field(
        default="",
        max_length=2000,
        description=(
            "Comma-separated entity list, bounded under Whisper's "
            "224-token prompt window. May be empty when the user "
            "has no indexed chunks for the requested doc_ids."
        ),
    )
    entity_count: int = Field(
        ge=0,
        description=(
            "How many distinct entities the prompt actually carries "
            "after truncation. Useful for observability: a zero on a "
            "user with attached docs signals an indexing gap."
        ),
    )
