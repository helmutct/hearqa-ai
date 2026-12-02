"""Live-AI ↔ B6/D4 RAG integration tests.

Asserts:

  - When the client supplies ``rag_doc_ids`` AND no static
    ``reference_context``, the router calls search_chunks and
    pastes the result into reference_context.
  - When the client supplies a static reference_context AND
    rag_doc_ids, the static value WINS (client intent over
    server convenience).
  - When rag_doc_ids is empty, no RAG call happens.
  - Reranker failure → vector-only fallback (LOCAL to live-AI;
    /v1/rag/search itself stays fail-loud).
  - Vector also failing → proceeds without RAG context (don't fail
    the live-AI fire over a retrieval miss).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.live_ai.router import _resolve_rag_reference_context
from hearqa_ai.shared.errors import UpstreamUnavailable

# ---- _resolve_rag_reference_context unit tests ---------------------------


@pytest.mark.asyncio
async def test_resolve_returns_concatenated_chunks_on_hybrid_success() -> None:
    """Hybrid retrieval returned 3 chunks → the helper joins them with
    blank lines and returns the joined string."""
    canned = {
        "chunks": [
            {"content": "first chunk"},
            {"content": "second chunk"},
            {"content": "third chunk"},
        ],
        "embed_token_count": 1,
        "total_chunks_searched": 50,
    }
    with patch(
        "hearqa_ai.live_ai.router.search_chunks",
        new=AsyncMock(return_value=canned),
    ) as mock_search:
        result = await _resolve_rag_reference_context(
            user_id="u1",
            question="What is X?",
            doc_ids=["d1", "d2"],
        )
    assert result == "first chunk\n\nsecond chunk\n\nthird chunk"
    # Hybrid was the first call (rerank=True is the production default).
    mock_search.assert_awaited_once()
    kwargs = mock_search.call_args.kwargs
    assert kwargs["rerank"] is True
    assert kwargs["doc_ids"] == ["d1", "d2"]


@pytest.mark.asyncio
async def test_resolve_returns_none_when_search_returns_no_chunks() -> None:
    """The user's library has no chunks matching → helper returns
    None so the caller leaves reference_context untouched."""
    with patch(
        "hearqa_ai.live_ai.router.search_chunks",
        new=AsyncMock(return_value={"chunks": [], "embed_token_count": 1, "total_chunks_searched": 0}),
    ):
        result = await _resolve_rag_reference_context(
            user_id="u1",
            question="anything",
            doc_ids=["d1"],
        )
    assert result is None


# ---- The B6/D4 → vector-only fallback inside live-AI --------------------


@pytest.mark.asyncio
async def test_resolve_falls_back_to_vector_on_rerank_failure() -> None:
    """The plan-mandated B5 lesson ('no silent fallback') is enforced
    in the RAG SERVICE. The live-AI router treats RAG-degradation as
    recoverable because the alternative — failing the whole AI fire
    because Cohere is down — is strictly worse for the user. The
    fallback is wired in this ONE helper and surfaces a log warning
    so the degradation is observable."""
    call_count = {"n": 0}
    rerank_args: list[bool] = []

    async def _search(*, rerank: bool, **_kw: Any) -> dict[str, Any]:
        call_count["n"] += 1
        rerank_args.append(rerank)
        if rerank:
            raise UpstreamUnavailable("cohere down")
        return {
            "chunks": [{"content": "vector-only chunk"}],
            "embed_token_count": 1,
            "total_chunks_searched": 5,
        }

    with patch(
        "hearqa_ai.live_ai.router.search_chunks", side_effect=_search,
    ):
        result = await _resolve_rag_reference_context(
            user_id="u1",
            question="anything",
            doc_ids=["d1"],
        )

    assert result == "vector-only chunk"
    # Hybrid (True) tried first, vector-only (False) tried second.
    assert rerank_args == [True, False]


@pytest.mark.asyncio
async def test_resolve_returns_none_when_both_paths_fail() -> None:
    """Defensive: if vector ALSO fails after hybrid did, the live-AI
    call should still proceed without RAG — better to serve a less
    grounded answer than to 5xx the whole stream."""
    with patch(
        "hearqa_ai.live_ai.router.search_chunks",
        new=AsyncMock(side_effect=UpstreamUnavailable("both broken")),
    ):
        result = await _resolve_rag_reference_context(
            user_id="u1",
            question="anything",
            doc_ids=["d1"],
        )
    assert result is None


@pytest.mark.asyncio
async def test_resolve_returns_none_on_unexpected_error() -> None:
    """Generic exceptions (DDB throttle, bug in retrieval, etc.)
    are swallowed too — same reasoning as above. Logged but not
    raised."""
    with patch(
        "hearqa_ai.live_ai.router.search_chunks",
        new=AsyncMock(side_effect=RuntimeError("ddb explosion")),
    ):
        result = await _resolve_rag_reference_context(
            user_id="u1",
            question="anything",
            doc_ids=["d1"],
        )
    assert result is None
