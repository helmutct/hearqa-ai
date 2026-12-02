"""Orchestration layer for RAG index + search.

Keeps the router thin — endpoint handlers call these functions and
get back the wire-shape result. Chunking, embedding, storage, and
cosine ranking all live here so they're individually testable and
the storage backend can be swapped (DDB → pgvector → ...) without
touching the endpoint surface.
"""

from __future__ import annotations

import time

from hearqa_ai.embed.agent import embed_batch, embed_one
from hearqa_ai.embed.schemas import DEFAULT_DIMENSIONS, MAX_BATCH_SIZE
from hearqa_ai.logging_config import get_logger
from hearqa_ai.rag import bm25, reranker
from hearqa_ai.rag.chunker import Chunk, chunk_document
from hearqa_ai.rag.repository import (
    delete_doc_chunks,
    query_chunks_for_user_cached,
    write_chunks,
)

log = get_logger(__name__)


def _dot_unit(a: list[float], b: list[float]) -> float:
    """Dot product (= cosine for L2-unit vectors). Defensive on
    mismatched dimensions — returns 0 rather than crashing if a
    legacy chunk somehow stored a different-dim vector."""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    return sum(a[i] * b[i] for i in range(n))


def _clamp_unit(x: float) -> float:
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return x


# ---------- Index ----------------------------------------------------------


async def index_document(
    *,
    user_id: str,
    doc_id: str,
    content: str,
    chunk_size_tokens: int,
    overlap_tokens: int,
) -> dict[str, int]:
    """Chunk + embed + store one document.

    Idempotent: deletes the prior chunks for this (user_id, doc_id)
    before inserting the new ones. This means a re-extracted document
    fully replaces — no stale chunks linger after the source
    changed.

    Returns ``{chunks_written, chunks_deleted, embed_token_count}``.
    """
    t0 = time.monotonic()

    # 1. Delete prior chunks atomically (BatchWrite with DeleteRequests).
    chunks_deleted = await delete_doc_chunks(user_id=user_id, doc_id=doc_id)

    # 2. Chunk.
    chunks: list[Chunk] = chunk_document(
        content,
        chunk_size_tokens=chunk_size_tokens,
        overlap_tokens=overlap_tokens,
    )
    if not chunks:
        log.info(
            "rag_index_empty_content",
            user_id=user_id,
            doc_id=doc_id,
        )
        return {
            "chunks_written": 0,
            "chunks_deleted": chunks_deleted,
            "embed_token_count": 0,
        }

    # 3. Embed in batches of MAX_BATCH_SIZE. Concurrent within a batch
    #    via embed_batch's asyncio.gather; sequential across batches
    #    so we don't trigger Bedrock throttling on a 200-chunk doc.
    texts = [c.content for c in chunks]
    embeddings: list[list[float]] = []
    total_tokens = 0
    for i in range(0, len(texts), MAX_BATCH_SIZE):
        sub = texts[i : i + MAX_BATCH_SIZE]
        vecs, tokens = await embed_batch(
            sub, dimensions=DEFAULT_DIMENSIONS, normalize=True,
        )
        embeddings.extend(vecs)
        total_tokens += tokens

    # 4. Write to DDB.
    rows = [
        {
            "chunk_idx": c.chunk_idx,
            "content": c.content,
            "embedding": embeddings[idx],
            "token_count": c.token_count,
            "start_offset": c.start_offset,
            "end_offset": c.end_offset,
        }
        for idx, c in enumerate(chunks)
    ]
    chunks_written = await write_chunks(
        user_id=user_id, doc_id=doc_id, chunks=rows,
    )

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    log.info(
        "rag_index_complete",
        user_id=user_id,
        doc_id=doc_id,
        chunks_written=chunks_written,
        chunks_deleted=chunks_deleted,
        embed_tokens=total_tokens,
        elapsed_ms=elapsed_ms,
    )
    return {
        "chunks_written": chunks_written,
        "chunks_deleted": chunks_deleted,
        "embed_token_count": total_tokens,
    }


def _shape_results(
    scored: list[tuple[float, dict[str, object]]],
) -> list[dict[str, object]]:
    """Project (score, chunk_row) pairs into the wire response shape.

    Hoisted out of the search function so the vector-only path and
    the hybrid path emit the same shape from the same code — a
    future field addition can't accidentally drift between the
    two."""
    return [
        {
            "doc_id": c["doc_id"],
            "chunk_idx": c["chunk_idx"],
            "content": c["content"],
            "score": float(score),
            "token_count": c["token_count"],
            "start_offset": c["start_offset"],
            "end_offset": c["end_offset"],
        }
        for score, c in scored
    ]


# ---------- Search ---------------------------------------------------------


# Per-layer candidate sizes for D4 hybrid retrieval. The plan specifies
# "top-25 from each, dedup, send the merged 40-ish chunks to Cohere".
# The 25 here is per-layer; the union typically lands at 30-45 unique
# items depending on the BM25/vector overlap rate.
HYBRID_VECTOR_K = 25
HYBRID_BM25_K = 25

# Default relevance floor for answer-grounding callers (live-AI, chats,
# tool-use). A reranker/cosine score below this means the chunk is more
# noise than signal — shipping it dilutes the prompt and wastes tokens.
# The explicit /v1/rag/search endpoint stays caller-driven (0.0) so a
# debugging/eval caller can still see everything. Tune against real
# queries; start conservative so sparse queries aren't starved.
RAG_MIN_SCORE = 0.3


def _content_token_set(text: str) -> set[str]:
    return set(text.lower().split())


def _dedupe_by_content(
    ranked: list[tuple[float, dict[str, object]]],
    *,
    jaccard_threshold: float = 0.8,
) -> list[tuple[float, dict[str, object]]]:
    """Drop near-duplicate chunks — a chunk whose token set overlaps an
    already-kept higher-ranked chunk by Jaccard ≥ threshold is dropped.

    Retrieval over overlapping notes (re-uploads, near-identical slides,
    chunk-overlap windows) routinely surfaces the same passage many
    times. Without this the model pays output tokens to read — and tries
    to cite — the same content 8×. Order-preserving: the highest-ranked
    instance of each passage survives.
    """
    kept: list[tuple[float, dict[str, object]]] = []
    kept_sets: list[set[str]] = []
    for score, chunk in ranked:
        toks = _content_token_set(str(chunk.get("content", "")))
        if not toks:
            kept.append((score, chunk))
            continue
        is_dup = False
        for ks in kept_sets:
            inter = len(toks & ks)
            if inter == 0:
                continue
            union = len(toks | ks)
            if union and inter / union >= jaccard_threshold:
                is_dup = True
                break
        if not is_dup:
            kept.append((score, chunk))
            kept_sets.append(toks)
    return kept


async def search_chunks(
    *,
    user_id: str,
    query: str,
    doc_ids: list[str] | None,
    top_k: int,
    min_score: float,
    rerank: bool = True,
) -> dict[str, object]:
    """Retrieve top-``top_k`` chunks for the user's query.

    D4 — hybrid retrieval with three layers:

      1. **Vector** (Titan v2 cosine) over all candidate chunks.
      2. **BM25** (rank_bm25) over the same chunks.
      3. **Cohere multilingual rerank** over the union of layer-1
         top-K and layer-2 top-K.

    ``rerank=True`` (default) runs all three layers. ``rerank=False``
    runs layer 1 only — preserves the pre-D4 vector-only behaviour
    for any caller (tests, local dev without Cohere config) that
    can't or shouldn't use the reranker.

    The hybrid path is FAIL-LOUD on reranker errors: a Cohere outage
    or unconfigured key surfaces as an upstream-unavailable error
    rather than silently falling back to vector-only. This protects
    against the cross-model accuracy drift the B5 lesson called out
    — silent degradation is invisible at the time and impossible to
    debug later.
    """
    t0 = time.monotonic()

    # ---- Layer 0: pull candidates + embed query ---------------------------
    query_vec, embed_tokens = await embed_one(
        query, dimensions=DEFAULT_DIMENSIONS, normalize=True,
    )
    docs_filter = doc_ids if doc_ids else None
    chunks = await query_chunks_for_user_cached(user_id, doc_ids=docs_filter)
    if not chunks:
        log.info(
            "rag_search_no_chunks",
            user_id=user_id,
            doc_ids=docs_filter,
        )
        return {
            "chunks": [],
            "embed_token_count": embed_tokens,
            "total_chunks_searched": 0,
        }

    # ---- Layer 1: vector cosine -------------------------------------------
    vector_scored: list[tuple[float, int]] = []
    for idx, c in enumerate(chunks):
        score = _clamp_unit(_dot_unit(query_vec, c["embedding"]))  # type: ignore[arg-type]
        vector_scored.append((score, idx))
    vector_scored.sort(key=lambda t: -t[0])

    if not rerank:
        # Vector-only path (pre-D4 behaviour, kept for tests / local
        # dev without Cohere config). Apply min_score filter + top_k.
        selected_vector = [
            (score, chunks[idx])
            for score, idx in vector_scored
            if score >= min_score
        ][:top_k]
        result_chunks = _shape_results(_dedupe_by_content(selected_vector))
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "rag_search_vector_only_complete",
            user_id=user_id,
            total_chunks_searched=len(chunks),
            returned=len(result_chunks),
            elapsed_ms=elapsed_ms,
        )
        return {
            "chunks": result_chunks,
            "embed_token_count": embed_tokens,
            "total_chunks_searched": len(chunks),
        }

    # ---- Layer 2: BM25 -----------------------------------------------------
    contents = [str(c["content"]) for c in chunks]
    bm25_ranked = bm25.rank(
        query=query, documents=contents, top_k=HYBRID_BM25_K,
    )

    # ---- Union + dedup -----------------------------------------------------
    # Take top HYBRID_VECTOR_K from layer 1 + top HYBRID_BM25_K from
    # layer 2. Union by chunk index. The union size depends on overlap
    # — typically 30-45 unique items when vector and BM25 agree on
    # ~10 chunks.
    union_indices: list[int] = []
    seen: set[int] = set()
    for _, idx in vector_scored[:HYBRID_VECTOR_K]:
        if idx not in seen:
            seen.add(idx)
            union_indices.append(idx)
    for idx, _ in bm25_ranked:
        if idx not in seen:
            seen.add(idx)
            union_indices.append(idx)

    # ---- Layer 3: Cohere multilingual rerank -------------------------------
    # The reranker reads the chunks' full content and scores them
    # against the query with a model trained specifically for
    # ranking. Fail-loud on Cohere error per the B5 lesson — the
    # caller surfaces a structured 503.
    union_contents = [contents[idx] for idx in union_indices]
    rerank_results = await reranker.rerank(
        query=query,
        documents=union_contents,
        top_n=top_k,
    )

    # rerank_results[(i_in_union, score)] indexes into union_contents;
    # remap to the original chunk index. Cohere returns at most
    # top_n items, but we cap defensively to top_k here too —
    # protects against a future change where the caller's top_k is
    # smaller than what was sent to Cohere (e.g. if the caller
    # over-fetches for client-side reranking).
    final: list[tuple[float, dict[str, object]]] = []
    for union_i, score in rerank_results:
        if score < min_score:
            continue
        if 0 <= union_i < len(union_indices):
            chunk_idx_in_corpus = union_indices[union_i]
            final.append((score, chunks[chunk_idx_in_corpus]))
        if len(final) >= top_k:
            break

    result_chunks = _shape_results(_dedupe_by_content(final))
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    log.info(
        "rag_search_hybrid_complete",
        user_id=user_id,
        total_chunks_searched=len(chunks),
        union_size=len(union_indices),
        returned=len(result_chunks),
        elapsed_ms=elapsed_ms,
    )
    return {
        "chunks": result_chunks,
        "embed_token_count": embed_tokens,
        "total_chunks_searched": len(chunks),
    }


# ---------- Delete ---------------------------------------------------------


async def delete_document(*, user_id: str, doc_id: str) -> int:
    """Remove all chunks for a (user_id, doc_id). Returns count
    deleted (0 if nothing was indexed). Called when the user removes
    the document from their library or when Java's UserDocument
    delete fires."""
    return await delete_doc_chunks(user_id=user_id, doc_id=doc_id)


# ---------- PR 11 — Whisper prompt-seed entity extractor ------------------
#
# Whisper's `prompt` field is decoder continuation context — whatever we
# put there biases the model's output toward those words. Seeding it
# with the top proper-noun entities from the user's attached documents
# closes the "interviewer says 'Kubernetes' but Whisper writes
# 'kubernetes' / 'cuberneties'" failure mode at zero added latency.
#
# Cap is 224 tokens (Whisper's prompt context window). We bound at
# WHISPER_PROMPT_SEED_MAX_CHARS bytes — a conservative under-budget
# since 1 token ≈ 4 chars and proper nouns are often single tokens.
#
# Entity extraction is intentionally lightweight: capitalized words,
# acronyms (2-6 all-caps), and multi-word capitalized sequences. We
# de-bias against common English words that legitimately start with
# capital (sentence-starters, weekday names, etc.) via a small stop
# set; the remaining tokens are ranked by frequency. No NER model
# call — this runs once per session-start, latency matters.

import re as _re

WHISPER_PROMPT_SEED_MAX_CHARS = 800  # generous under-budget; Whisper truncates at ~224 tokens
_ENTITY_PATTERN = _re.compile(
    r"""
    (?:
      # Multi-word capitalised sequences FIRST so "Sarah Chen" wins
      # over two separate "Sarah" / "Chen" matches. Python's
      # re.findall is leftmost-first across alternatives, not
      # longest-match, so order matters.
      \b[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3}\b # "Sarah Chen", "New York City"
      |
      \b[A-Z]{2,6}\b                         # acronyms: API, SQL, GCP, REST
      |
      \b[A-Z][a-zA-Z0-9+#]{2,}\b             # CamelCase + Pascal: PostgreSQL, React, Kubernetes
    )
    """,
    _re.VERBOSE,
)

# Tokens that legitimately appear capitalized but carry no
# transcription-bias value. Sentence-starters, weekdays, months,
# common interjections, copula / determiner / pronoun overlap.
# Kept SHORT — this is the §8 "deny-lists capped at ~10 entries"
# policy applied to a different domain; if it grows past ~40 entries
# the right fix is to switch to a proper NER model, not to bloat
# the list.
_ENTITY_STOP_SET: frozenset[str] = frozenset(
    {
        "The", "This", "That", "These", "Those",
        "A", "An", "I", "You", "We", "They", "He", "She", "It",
        "Hi", "Hello", "Hey", "Yes", "No", "OK", "Okay",
        "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    }
)


def _strip_leading_stop_words(candidate: str) -> str | None:
    """Drop leading stop-set words from a multi-word match so
    "Hi Sarah Chen" → "Sarah Chen". Returns None when nothing
    useful remains."""
    parts = candidate.split()
    while parts and parts[0] in _ENTITY_STOP_SET:
        parts.pop(0)
    if not parts:
        return None
    # Reject a single residual word that's itself a stop-set entry —
    # e.g. "The Friday" → "Friday" should also be dropped because
    # weekday names aren't useful Whisper-biasing tokens.
    if len(parts) == 1 and parts[0] in _ENTITY_STOP_SET:
        return None
    return " ".join(parts)


def _extract_entities_from_text(text: str) -> list[str]:
    """Return one entity per match, deduplicated case-preserving,
    in first-occurrence order. Caller aggregates across chunks."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in _ENTITY_PATTERN.findall(text):
        candidate = raw.strip()
        if not candidate or candidate in _ENTITY_STOP_SET:
            continue
        cleaned = _strip_leading_stop_words(candidate)
        if cleaned is None or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


async def extract_top_entities(
    *,
    user_id: str,
    doc_ids: list[str] | None = None,
    k: int = 30,
) -> list[str]:
    """Return the top-K most-frequent proper-noun entities across the
    user's indexed chunks (optionally scoped to ``doc_ids``). Used
    to seed Whisper's ``prompt`` field so transcripts capitalize and
    spell user-uploaded names / technical terms correctly.

    Empty list when the user has no indexed chunks for the requested
    scope — the CF Worker falls back to the user-typed prompt the
    session was started with.

    Frequency is counted across chunks, not lines, so a name that
    appears in 5 chunks ranks above one that appears 5 times in a
    single chunk. This matches what we want: entities that recur
    across the document corpus are higher-value transcription
    anchors than one-off mentions.
    """
    chunks = await query_chunks_for_user_cached(user_id, doc_ids=doc_ids)
    if not chunks:
        return []
    counts: dict[str, int] = {}
    for chunk in chunks:
        content = chunk.get("content")
        if not isinstance(content, str):
            continue
        seen_in_chunk: set[str] = set()
        for entity in _extract_entities_from_text(content):
            if entity in seen_in_chunk:
                continue
            seen_in_chunk.add(entity)
            counts[entity] = counts.get(entity, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [name for name, _ in ranked[:k]]


def build_whisper_prompt_seed(entities: list[str]) -> str:
    """Format the extracted entities as a single Whisper prompt
    string. Bounded at WHISPER_PROMPT_SEED_MAX_CHARS. The Whisper
    decoder reads this as "these tokens immediately preceded the
    audio" so a comma-separated list of proper nouns is fine — it
    doesn't need to be a grammatical sentence."""
    if not entities:
        return ""
    parts: list[str] = []
    total = 0
    for entity in entities:
        # +2 for the ", " separator.
        addition = len(entity) + (2 if parts else 0)
        if total + addition > WHISPER_PROMPT_SEED_MAX_CHARS:
            break
        parts.append(entity)
        total += addition
    return ", ".join(parts)


__all__ = [
    "build_whisper_prompt_seed",
    "delete_document",
    "extract_top_entities",
    "index_document",
    "search_chunks",
]
