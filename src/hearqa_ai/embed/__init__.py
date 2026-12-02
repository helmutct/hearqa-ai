"""Text embeddings via Bedrock Titan Embed v2 (D6 — foundation for B5/B7/D5).

D6 is the foundational step of Phase 2's memory + RAG quality work.
The plan calls for embedding each session message at write time so
downstream paths can query by similarity:

  - **B5** (embedding topic classify) replaces the LLM-call topic check
    with a fast cosine compare against the topic anchor's embedding.
  - **B7** (semantic history re-ranking) blends role-weight with
    cosine-similarity-to-current-question when picking the top-N
    history messages.
  - **D5** (rolling conversation summarization) uses message
    embeddings to pick out the relevance-weighted span to compress.

This module exposes only the embedding endpoint itself; storage of
the resulting vectors is the caller's responsibility (frontend stores
on the FeedItem; persistence to DDB is a separate write path the
caller controls). Keeping the embedding service stateless makes it
trivially testable and lets storage decisions evolve independently —
e.g. moving from DDB to a vector store (pgvector / OpenSearch /
Pinecone) for B6 doesn't require this module to change.
"""
