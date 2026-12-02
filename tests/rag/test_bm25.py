"""BM25 ranker tests — D4 layer 2.

Pure-logic tests; no Bedrock / Cohere. Asserts:

  - Empty corpus / empty query short-circuit cleanly.
  - Exact-term hits win over paraphrase (the load-bearing reason
    BM25 sits alongside the vector path).
  - Multi-word queries weight matching terms together.
  - Tokenizer handles Unicode (Latin accents).
  - top_k bounds the result.
"""

from __future__ import annotations

from hearqa_ai.rag.bm25 import rank, tokenize

# ---- Tokenizer --------------------------------------------------------------


def test_tokenize_lowercases_and_splits_on_whitespace() -> None:
    assert tokenize("Hello WORLD foo BAR") == ["hello", "world", "foo", "bar"]


def test_tokenize_handles_punctuation() -> None:
    assert tokenize("Don't stop, believing!") == ["don", "t", "stop", "believing"]


def test_tokenize_preserves_numbers() -> None:
    assert tokenize("AWS EC2 t3.large costs $0.04/hr") == [
        "aws", "ec2", "t3", "large", "costs", "0", "04", "hr",
    ]


def test_tokenize_unicode_latin_words() -> None:
    """Latin-script non-ASCII text tokenises cleanly thanks to
    `\\w+` with the default Unicode flag."""
    out = tokenize("résumé São Paulo straße")
    assert "résumé" in out
    assert "são" in out
    assert "paulo" in out
    assert "straße" in out


def test_tokenize_empty_returns_empty() -> None:
    assert tokenize("") == []


# ---- rank() short-circuits --------------------------------------------------


def test_rank_empty_documents_returns_empty() -> None:
    assert rank(query="anything", documents=[], top_k=10) == []


def test_rank_empty_query_returns_empty() -> None:
    assert rank(query="", documents=["doc1", "doc2"], top_k=10) == []


def test_rank_all_blank_documents_does_not_crash() -> None:
    """rank_bm25 would otherwise divide by zero on a zero-avgdl
    corpus. Our guard returns []."""
    assert rank(query="hello", documents=["", "   ", "\n\n"], top_k=10) == []


# ---- ranking semantics ------------------------------------------------------


def test_exact_term_match_outranks_paraphrase() -> None:
    """The load-bearing reason BM25 sits alongside the vector path:
    exact-term hits ("AWS Lambda") win over paraphrase. The vector
    layer would rank these similarly; BM25 sharpens the exact-term
    case."""
    docs = [
        "Serverless computing platforms run code in response to events.",  # paraphrase
        "AWS Lambda runs code in response to events.",  # exact term
        "Database systems use various caching strategies.",  # unrelated
    ]
    results = rank(query="AWS Lambda", documents=docs, top_k=3)
    assert len(results) == 3
    # The AWS Lambda doc is index 1; it must score #1.
    assert results[0][0] == 1


def test_multi_word_query_aggregates_term_scores() -> None:
    """When a query has multiple meaningful terms, a doc that
    matches both wins over one that matches only one."""
    docs = [
        "kubernetes pods are the smallest deployment unit",  # matches both
        "kubernetes is a container orchestrator",  # matches one
        "the weather is nice today",  # matches none
    ]
    results = rank(query="kubernetes pods", documents=docs, top_k=3)
    assert len(results) == 3
    assert results[0][0] == 0  # the both-match doc


def test_top_k_bounds_results() -> None:
    docs = [f"document {i} kubernetes" for i in range(20)]
    results = rank(query="kubernetes", documents=docs, top_k=5)
    assert len(results) == 5


def test_results_in_descending_score_order() -> None:
    docs = [
        "kubernetes kubernetes kubernetes",  # high
        "kubernetes",  # medium
        "container",  # low (no overlap with query)
    ]
    results = rank(query="kubernetes", documents=docs, top_k=3)
    scores = [r[1] for r in results]
    assert scores == sorted(scores, reverse=True)


def test_unrelated_documents_score_zero_or_negative() -> None:
    """BM25 emits zero or negative scores for docs with no term
    overlap with the query. The hybrid orchestrator can't gate on
    "score > X" — it must use ordinal ranking."""
    docs = ["the weather is nice today", "unrelated content here"]
    results = rank(query="kubernetes", documents=docs, top_k=2)
    # All zero (no overlap) — the order between equal-zero docs
    # isn't specified, but no doc should outscore an actually-
    # related one. Sanity check: scores are <= 0.
    for _, score in results:
        assert score <= 0.0
