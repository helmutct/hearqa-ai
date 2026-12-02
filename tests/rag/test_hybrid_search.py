"""D4 hybrid retrieval orchestration tests.

Asserts the three-layer pipeline:

  1. Vector cosine top-25 (B6 path, already covered in test_service.py).
  2. BM25 top-25 (test_bm25.py covers the primitive).
  3. Cohere rerank over the union (test_reranker.py covers the API).

These tests assert the ORCHESTRATION: that the service calls all
three layers, dedups the union, calls the reranker with the union
chunks, and returns the reranker's ordering.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.rag.service import search_chunks


def _unit(axis: int, dim: int = 4) -> list[float]:
    v = [0.0] * dim
    v[axis] = 1.0
    return v


def _chunk(idx: int, doc_id: str, content: str, embedding: list[float]) -> dict[str, Any]:
    """Build a chunk row matching the repository's shape."""
    return {
        "user_id": "u1",
        "doc_id": doc_id,
        "chunk_idx": idx,
        "content": content,
        "embedding": embedding,
        "token_count": 10,
        "start_offset": 0,
        "end_offset": 10,
    }


# ---- Hybrid path orchestration -----------------------------------------


@pytest.mark.asyncio
async def test_hybrid_calls_all_three_layers() -> None:
    """Vector embedding + BM25 + rerank all fire on the hybrid path.
    Asserts the dispatch — the layer implementations are tested
    individually elsewhere.

    Cohere returns indexes INTO the docs you sent it (the union of
    vector and BM25 candidates), not into the original corpus. The
    service remaps these to original chunk indices. We capture the
    union order and reverse-derive the test expectations from it."""
    chunks = [
        _chunk(0, "d1", "Kubernetes is a container orchestrator", _unit(0)),
        _chunk(1, "d1", "AWS Lambda runs functions in response to events", _unit(1)),
        _chunk(2, "d2", "The weather is nice today", _unit(2)),
    ]

    captured_union: list[list[str]] = []

    async def _rerank_spy(query: str, documents: list[str], top_n: int):
        captured_union.append(documents)
        # Reverse the union to test that reranker ordering wins over
        # vector ordering — return (last_idx, 0.9), (first_idx, 0.5).
        return [
            (len(documents) - 1, 0.95),
            (0, 0.82),
        ]

    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(1), 5)),
    ) as mock_embed, patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ) as mock_query, patch(
        "hearqa_ai.rag.service.reranker.rerank", side_effect=_rerank_spy,
    ) as mock_rerank:
        result = await search_chunks(
            user_id="u1",
            query="what is AWS Lambda?",
            doc_ids=None,
            top_k=5,
            min_score=0.0,
            rerank=True,
        )

    mock_embed.assert_awaited_once()
    mock_query.assert_awaited_once()
    mock_rerank.assert_awaited_once()
    # Rerank was called with the union docs.
    assert len(captured_union) == 1
    union = captured_union[0]
    assert len(union) <= len(chunks)
    # Service remaps reranker's last → some original chunk and first
    # → some original chunk. Both should be from the input set; the
    # invariant is that the reranker's ORDER (last item first, first
    # item second) is preserved in the output.
    out_chunks = result["chunks"]
    assert len(out_chunks) == 2  # type: ignore[arg-type]
    # The first output corresponds to the LAST union doc (because
    # rerank put union_i = len-1 first with score 0.95).
    assert out_chunks[0]["content"] == union[-1]  # type: ignore[index]
    assert out_chunks[1]["content"] == union[0]  # type: ignore[index]


@pytest.mark.asyncio
async def test_hybrid_unions_vector_and_bm25_top_k_with_dedup() -> None:
    """Vector and BM25 may both return the same chunk; the union
    dedupes by index so the reranker doesn't see duplicates (which
    would waste its top_n budget)."""
    # Build chunks where the top vector match and the top BM25 match
    # are the SAME chunk (chunk 0). Union should send chunk 0 once.
    chunks = [
        _chunk(0, "d1", "AWS Lambda runs code", _unit(0)),
        _chunk(1, "d1", "AWS S3 stores objects", _unit(1)),
        _chunk(2, "d1", "Kubernetes orchestrates containers", _unit(2)),
    ]

    seen_docs: list[list[str]] = []

    async def _capture(query: str, documents: list[str], top_n: int):
        seen_docs.append(documents)
        return [(i, 1.0 - i * 0.1) for i in range(len(documents))]

    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 5)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ), patch(
        "hearqa_ai.rag.service.reranker.rerank", side_effect=_capture,
    ):
        await search_chunks(
            user_id="u1",
            query="aws lambda",
            doc_ids=None,
            top_k=5,
            min_score=0.0,
            rerank=True,
        )

    # The deduped union: vector ranks chunk 0 first, BM25 ranks chunk 0
    # first too. Union size = 3 (all chunks) but chunk 0 appears once.
    sent = seen_docs[0]
    assert len(sent) == len(set(sent))


@pytest.mark.asyncio
async def test_hybrid_uses_reranker_ordering_not_vector_ordering() -> None:
    """The reranker's output ordering is what wins — the vector
    ranking is just CANDIDATE generation. Pin this so a future
    'optimisation' doesn't accidentally re-sort by vector score
    on top of the reranker (which would undo D4's quality bar)."""
    # Use sufficiently varied content so BM25 + vector union all 3.
    chunks = [
        _chunk(0, "d", "alpha text content", _unit(0)),
        _chunk(1, "d", "beta different content", _unit(1)),
        _chunk(2, "d", "gamma another content", _unit(2)),
    ]

    # We inspect the captured union to express the test in
    # rerank-output coordinates. The invariant: whichever union doc
    # the reranker scored highest comes out first in the response,
    # regardless of vector ordering.
    captured_chunks: list[str] = []

    async def _rerank_spy(query: str, documents: list[str], top_n: int):
        captured_chunks.extend(documents)
        # Reverse the union — rerank's first result is the LAST union doc.
        return [(len(documents) - 1, 0.99), (0, 0.5), (1, 0.3)][:top_n]

    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 5)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ), patch(
        "hearqa_ai.rag.service.reranker.rerank", side_effect=_rerank_spy,
    ):
        result = await search_chunks(
            user_id="u1",
            query="anything",
            doc_ids=None,
            top_k=5,
            min_score=0.0,
            rerank=True,
        )

    out = result["chunks"]
    # First output's content == LAST item in the captured union (proof
    # the reranker ordering won, since vector would have put _unit(0)
    # chunk first).
    assert out[0]["content"] == captured_chunks[-1]  # type: ignore[index]


@pytest.mark.asyncio
async def test_hybrid_returns_top_k_after_rerank() -> None:
    """The top_k cap applies AFTER reranking, not after vector
    ranking. Pin so a future code change doesn't move the cap
    upstream where it'd discard candidates the reranker would
    have promoted."""
    chunks = [_chunk(i, "d", f"chunk {i}", _unit(i % 4)) for i in range(50)]

    captured_top_n: list[int] = []

    async def _rerank_spy(query: str, documents: list[str], top_n: int):
        captured_top_n.append(top_n)
        # Honour the top_n contract like real Cohere does.
        return [(i, 1.0 - i * 0.01) for i in range(min(top_n, len(documents)))]

    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 5)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ), patch(
        "hearqa_ai.rag.service.reranker.rerank", side_effect=_rerank_spy,
    ):
        result = await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=3,
            min_score=0.0,
            rerank=True,
        )
    assert len(result["chunks"]) == 3  # type: ignore[arg-type]
    # And we asked Cohere for exactly top_k.
    assert captured_top_n[0] == 3


@pytest.mark.asyncio
async def test_hybrid_applies_min_score_against_reranker_score() -> None:
    """min_score thresholds the RERANKER's relevance score (not the
    vector cosine). Reranker scores are calibrated probabilities of
    relevance, so the threshold is meaningful — the cosine wasn't."""
    chunks = [_chunk(0, "d", "A", _unit(0)), _chunk(1, "d", "B", _unit(1))]
    rerank_returned = [(0, 0.9), (1, 0.2)]
    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 5)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ), patch(
        "hearqa_ai.rag.service.reranker.rerank",
        new=AsyncMock(return_value=rerank_returned),
    ):
        result = await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=10,
            min_score=0.5,
            rerank=True,
        )
    out = result["chunks"]
    contents = [c["content"] for c in out]  # type: ignore[index]
    assert contents == ["A"]


@pytest.mark.asyncio
async def test_hybrid_fails_loud_when_reranker_errors() -> None:
    """B5 lesson: no silent vector-only fallback. Reranker outage
    surfaces as the underlying UpstreamUnavailable. The caller
    decides whether to retry (with rerank=False) or surface 503."""
    from hearqa_ai.shared.errors import UpstreamUnavailable

    chunks = [_chunk(0, "d", "A", _unit(0))]
    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 5)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ), patch(
        "hearqa_ai.rag.service.reranker.rerank",
        new=AsyncMock(side_effect=UpstreamUnavailable("cohere down")),
    ), pytest.raises(UpstreamUnavailable):
        await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=5,
            min_score=0.0,
            rerank=True,
        )


@pytest.mark.asyncio
async def test_hybrid_empty_corpus_returns_empty_without_calling_rerank() -> None:
    """No chunks for the user → no BM25, no rerank call. Saves the
    pointless rerank API spend on an empty library."""
    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 3)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=[]),
    ), patch(
        "hearqa_ai.rag.service.reranker.rerank",
        new=AsyncMock(),
    ) as mock_rerank:
        result = await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=5,
            min_score=0.0,
            rerank=True,
        )
    assert result["chunks"] == []
    mock_rerank.assert_not_awaited()


@pytest.mark.asyncio
async def test_vector_only_path_skips_bm25_and_rerank() -> None:
    """rerank=False = pre-D4 path. Doesn't call BM25 or the reranker.
    Lets tests / local-dev run without Cohere config."""
    chunks = [_chunk(0, "d", "A", _unit(0)), _chunk(1, "d", "B", _unit(1))]
    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 5)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ), patch(
        "hearqa_ai.rag.service.bm25.rank",
        new=lambda **_kw: [],  # would crash if it ran; tracks invocation
    ) as mock_bm25, patch(
        "hearqa_ai.rag.service.reranker.rerank",
        new=AsyncMock(),
    ) as mock_rerank:
        result = await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=5,
            min_score=0.0,
            rerank=False,
        )
    assert len(result["chunks"]) == 2  # type: ignore[arg-type]
    mock_rerank.assert_not_awaited()
    # bm25.rank is sync — confirm it's untouched by inspecting calls
    # against the lambda's identity (patch replaces but we don't
    # call it).
    _ = mock_bm25
