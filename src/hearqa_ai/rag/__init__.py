"""Per-turn vector RAG retrieval (B6).

Replaces the live-AI's static-concatenation reference_context pattern
with per-question vector retrieval over the user's document chunks.

Architecture
============

  - **Chunking**: token-aware, paragraph-respecting structural
    overlap. ~1000-token chunks with ~200-token overlap. The
    boundary respects natural document structure (paragraphs first,
    then sentence breaks) so a single semantic unit isn't sliced.
  - **Embedding**: Titan v2 (D6 endpoint) via `embed_batch` — N
    parallel Bedrock calls.
  - **Storage**: per-chunk DDB row at
    ``PK=USER#<userId> / SK=CHUNK#<docId>#<chunkIdx>``. Single-row-
    per-doc would breach the DDB 400 KB attribute cap at ~80 chunks
    of 1024-dim Titan vectors; per-chunk rows scale cleanly.
  - **Search**: PK-scoped Query pulls ALL chunks for the user's
    selected docs, then in-process cosine. Acceptable while users
    have <1000 chunks each (current pre-launch scale). When usage
    grows, the repository interface is the swap point — pgvector /
    OpenSearch / Pinecone can replace the DDB backend without
    touching the chunker, the service, or the live-AI integration.
  - **Idempotent re-index**: on doc re-extraction we delete the
    doc's existing chunks and insert the new ones in one orchestrated
    pass.

Endpoints
=========

  - ``POST /v1/rag/index``  — chunk + embed + store
  - ``POST /v1/rag/search`` — top-K retrieval for a query
  - ``DELETE /v1/rag/documents/{user_id}/{doc_id}`` — purge a doc

Live-AI integration (B6 follow-up): when a session has documents
attached and ``reference_context`` is empty, the live-AI router
calls ``/v1/rag/search`` with the question and pastes the top
chunks into the user message. Static-concat callers continue to
work — they just bypass retrieval.
"""
