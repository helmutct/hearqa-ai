"""BM25 lexical ranker for D4 hybrid retrieval.

Why BM25 alongside vector
=========================

Vector (embedding) and lexical (BM25) signals are complementary:

  - **Vector** captures semantic similarity — "kubernetes pods" and
    "container orchestration" cosine-rank close even though no token
    overlaps. Strong on paraphrase + cross-lingual.
  - **BM25** captures exact-term matching — "AWS Lambda" hits chunks
    that mention "AWS Lambda" verbatim. Strong on technical terms,
    proper nouns, and product names that don't paraphrase well.

Embedding similarity tends to MISS exact-term cases ("ec2 t3.large"
embeds similarly to "ec2 m5.large" but BM25 distinguishes them
sharply). BM25 tends to MISS paraphrase cases. The union recovers
both.

Tokenization
============

Simple regex tokenizer: lowercase + ``\\w+`` words. Works cleanly on
English, French, Spanish, German, Portuguese (Latin script, word
boundaries on whitespace + punctuation). Less effective on CJK
where words run together without spaces — the Cohere multilingual
reranker (D4 layer 3) compensates by cross-lingual semantic
matching on the rerank output, so the BM25 stage isn't load-bearing
for retrieval quality on CJK inputs (vector dominates there).

A future CJK-quality bump would swap the tokenizer to a
script-aware variant (jieba for Chinese, MeCab for Japanese,
KoNLPy for Korean). Trade-off: ~5 MB per language. Defer until we
see CJK users in metrics.

Index lifecycle
===============

Per-query in-memory index — we already pull all user chunks for
the vector path (one PK-scoped DDB Query), so building BM25 over
the same chunk list adds ~10 ms at current scale (<1000 chunks/
user). When users hit 10k+ chunks each, a persistent BM25 index is
a swap point: replace the implementation here without touching
the service or endpoint layers.
"""

from __future__ import annotations

import re

from rank_bm25 import BM25Okapi

# Simple Unicode-word tokenizer. The \w class in regex with `re.UNICODE`
# (the default in Python 3) matches non-ASCII letters too — so
# "résumé" → ["résumé"], "São Paulo" → ["são", "paulo"]. Numbers are
# preserved as tokens which helps technical content (versions, IDs).
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def tokenize(text: str) -> list[str]:
    """Lowercase + word-split. Returns empty list on empty input."""
    if not text:
        return []
    return _TOKEN_RE.findall(text.lower())


def rank(
    *,
    query: str,
    documents: list[str],
    top_k: int,
) -> list[tuple[int, float]]:
    """Build an in-memory BM25 index over ``documents`` and return the
    top-K (index, score) pairs ranked by relevance to ``query``.

    Returns at most ``top_k`` results. Empty documents list → empty
    result. Empty query → empty result (no signal to score against).

    Scores are raw BM25 — UNBOUNDED above and can go negative for
    irrelevant docs. Don't try to interpret them as probabilities;
    they're an internal ordinal signal that the hybrid orchestrator
    blends with vector cosine via union (not weighted sum) so the
    score scale mismatch doesn't matter.
    """
    if not documents or not query.strip():
        return []

    # rank_bm25 expects pre-tokenized corpus + pre-tokenized query.
    tokenized_corpus = [tokenize(d) for d in documents]
    # Defend against an all-empty corpus (would crash rank_bm25 with
    # ZeroDivision on the avgdl computation).
    if not any(tokenized_corpus):
        return []

    bm25 = BM25Okapi(tokenized_corpus)
    tokenized_query = tokenize(query)
    if not tokenized_query:
        return []

    scores: list[float] = bm25.get_scores(tokenized_query).tolist()
    # Rank descending. Use (index, score) tuples so the caller can
    # map back to the original chunk objects without a re-lookup.
    indexed = list(enumerate(scores))
    indexed.sort(key=lambda t: -t[1])
    return indexed[:top_k]


__all__ = ["rank", "tokenize"]
