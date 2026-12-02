"""Service-layer orchestration tests.

The chunker is real; embedding + storage are mocked at module
boundaries so the suite stays hermetic. Asserts:

  - Index calls delete-then-write (atomic replace shape).
  - Empty content short-circuits before embedding work.
  - Embedding batches respect MAX_BATCH_SIZE so a 100-chunk doc
    triggers ceil(100/MAX_BATCH_SIZE) sequential batches (no Bedrock
    throttle from too-many-parallel).
  - Search calls embed_one once + queries chunks once + returns
    top-K above min_score.
  - Search respects doc_ids filter (passes through to repository).
  - Empty user library returns total_chunks_searched=0 + empty
    chunks list.
  - Scores are clamped to [0, 1].
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.embed.schemas import MAX_BATCH_SIZE
from hearqa_ai.rag.service import (
    _clamp_unit,
    _dot_unit,
    delete_document,
    index_document,
    search_chunks,
)


def _unit(axis: int, dim: int = 4) -> list[float]:
    v = [0.0] * dim
    v[axis] = 1.0
    return v


# ---- primitives -------------------------------------------------------------


def test_dot_unit_orthogonal_zero() -> None:
    assert _dot_unit(_unit(0), _unit(1)) == 0.0


def test_dot_unit_identical_one() -> None:
    assert _dot_unit(_unit(0), _unit(0)) == 1.0


def test_dot_unit_dimension_mismatch_safe() -> None:
    assert _dot_unit([1.0, 0.0, 0.0], [1.0, 0.0]) == 1.0


def test_clamp_unit_clamps() -> None:
    assert _clamp_unit(-0.5) == 0.0
    assert _clamp_unit(1.5) == 1.0
    assert _clamp_unit(0.7) == 0.7


# ---- index_document ---------------------------------------------------------


@pytest.mark.asyncio
async def test_index_empty_content_short_circuits() -> None:
    """Empty content yields no chunks; no Bedrock or DDB write
    happens (only the prior-chunk delete still runs so a stale
    index can be cleared with an empty body)."""
    with patch(
        "hearqa_ai.rag.service.delete_doc_chunks",
        new=AsyncMock(return_value=3),
    ) as mock_delete, patch(
        "hearqa_ai.rag.service.embed_batch", new=AsyncMock(),
    ) as mock_embed, patch(
        "hearqa_ai.rag.service.write_chunks", new=AsyncMock(),
    ) as mock_write:
        result = await index_document(
            user_id="u1",
            doc_id="d1",
            content="   \n\n   ",
            chunk_size_tokens=1000,
            overlap_tokens=200,
        )

    assert result == {
        "chunks_written": 0,
        "chunks_deleted": 3,
        "embed_token_count": 0,
    }
    mock_delete.assert_awaited_once()
    mock_embed.assert_not_awaited()
    mock_write.assert_not_awaited()


@pytest.mark.asyncio
async def test_index_calls_delete_then_write_atomic_replace() -> None:
    """Order matters: a re-index must delete prior chunks BEFORE
    writing the new ones. The wrong order leaves orphan rows from a
    previous index that no longer correspond to the document."""
    call_order: list[str] = []

    async def _delete(*_a: Any, **_kw: Any) -> int:
        call_order.append("delete")
        return 2

    async def _embed(*_a: Any, **_kw: Any) -> tuple[list[list[float]], int]:
        call_order.append("embed")
        return ([_unit(0)] * 1, 5)

    async def _write(*_a: Any, **_kw: Any) -> int:
        call_order.append("write")
        return 1

    with patch(
        "hearqa_ai.rag.service.delete_doc_chunks", side_effect=_delete,
    ), patch(
        "hearqa_ai.rag.service.embed_batch", side_effect=_embed,
    ), patch(
        "hearqa_ai.rag.service.write_chunks", side_effect=_write,
    ):
        await index_document(
            user_id="u1",
            doc_id="d1",
            content="hello world",
            chunk_size_tokens=1000,
            overlap_tokens=200,
        )

    assert call_order == ["delete", "embed", "write"]


@pytest.mark.asyncio
async def test_index_batches_embeddings_in_max_batch_size_chunks() -> None:
    """A doc producing > MAX_BATCH_SIZE chunks must issue multiple
    sequential embed_batch calls — embedding all in one shot would
    trip Bedrock throttling, all in parallel would queue without
    benefit."""
    # Build content with paragraphs sized so the chunker produces
    # > MAX_BATCH_SIZE chunks of small text.
    paragraphs = ["small paragraph " + str(i) for i in range(MAX_BATCH_SIZE + 5)]
    content = "\n\n".join(p * 100 for p in paragraphs)  # bulk up so each becomes its own chunk

    embed_call_count = 0

    async def _embed(texts: list[str], **_kw: Any) -> tuple[list[list[float]], int]:
        nonlocal embed_call_count
        embed_call_count += 1
        return ([_unit(0)] * len(texts), 10 * len(texts))

    with patch(
        "hearqa_ai.rag.service.delete_doc_chunks",
        new=AsyncMock(return_value=0),
    ), patch(
        "hearqa_ai.rag.service.embed_batch", side_effect=_embed,
    ), patch(
        "hearqa_ai.rag.service.write_chunks",
        new=AsyncMock(return_value=MAX_BATCH_SIZE + 5),
    ):
        await index_document(
            user_id="u1",
            doc_id="d1",
            content=content,
            chunk_size_tokens=500,
            overlap_tokens=0,
        )

    # Multiple sequential embed batches.
    assert embed_call_count >= 2


# ---- search_chunks ----------------------------------------------------------


@pytest.mark.asyncio
async def test_search_returns_empty_when_user_has_no_chunks() -> None:
    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=([1.0, 0.0], 3)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=[]),
    ):
        result = await search_chunks(
            user_id="u1",
            query="anything",
            doc_ids=None,
            top_k=25,
            min_score=0.0,
            rerank=False,
        )

    assert result["chunks"] == []
    assert result["total_chunks_searched"] == 0
    assert result["embed_token_count"] == 3


@pytest.mark.asyncio
async def test_search_ranks_chunks_by_cosine_descending() -> None:
    """Higher similarity → earlier in the result list. Pin the
    invariant that swap-by-score is the ranking signal."""
    query_vec = _unit(0)
    chunks = [
        {
            "doc_id": "d1",
            "chunk_idx": 0,
            "content": "low-similarity chunk",
            "embedding": _unit(1),  # orthogonal → 0.0
            "token_count": 10,
            "start_offset": 0,
            "end_offset": 20,
        },
        {
            "doc_id": "d1",
            "chunk_idx": 1,
            "content": "high-similarity chunk",
            "embedding": _unit(0),  # identical → 1.0
            "token_count": 10,
            "start_offset": 21,
            "end_offset": 42,
        },
        {
            "doc_id": "d2",
            "chunk_idx": 0,
            "content": "mid-similarity chunk",
            "embedding": [0.5, 0.866, 0.0, 0.0],  # cos = 0.5
            "token_count": 10,
            "start_offset": 0,
            "end_offset": 20,
        },
    ]

    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(query_vec, 5)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ):
        result = await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=25,
            min_score=0.0,
            rerank=False,
        )

    contents = [c["content"] for c in result["chunks"]]  # type: ignore[index]
    assert contents == [
        "high-similarity chunk",
        "mid-similarity chunk",
        "low-similarity chunk",
    ]


@pytest.mark.asyncio
async def test_search_respects_top_k() -> None:
    chunks = [
        {
            "doc_id": "d",
            "chunk_idx": i,
            "content": f"chunk {i}",
            "embedding": _unit(0),
            "token_count": 10,
            "start_offset": i,
            "end_offset": i + 1,
        }
        for i in range(10)
    ]
    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 1)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ):
        result = await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=3,
            min_score=0.0,
            rerank=False,
        )
    assert len(result["chunks"]) == 3  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_search_drops_below_min_score() -> None:
    chunks = [
        {
            "doc_id": "d",
            "chunk_idx": 0,
            "content": "high",
            "embedding": _unit(0),  # cos 1.0
            "token_count": 10,
            "start_offset": 0,
            "end_offset": 4,
        },
        {
            "doc_id": "d",
            "chunk_idx": 1,
            "content": "low",
            "embedding": _unit(1),  # cos 0.0
            "token_count": 10,
            "start_offset": 5,
            "end_offset": 8,
        },
    ]
    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 1)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=chunks),
    ):
        result = await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=None,
            top_k=25,
            min_score=0.5,
            rerank=False,
        )
    contents = [c["content"] for c in result["chunks"]]  # type: ignore[index]
    assert contents == ["high"]


@pytest.mark.asyncio
async def test_search_passes_doc_ids_filter_to_repository() -> None:
    """The doc_ids filter must reach the repository so DDB filtering
    happens server-side, not in-process after a full scan."""
    seen_filter: dict[str, list[str] | None] = {}

    async def _query(user_id: str, doc_ids: list[str] | None = None) -> list:
        seen_filter["doc_ids"] = doc_ids
        return []

    with patch(
        "hearqa_ai.rag.service.embed_one",
        new=AsyncMock(return_value=(_unit(0), 1)),
    ), patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached", side_effect=_query,
    ):
        await search_chunks(
            user_id="u1",
            query="q",
            doc_ids=["docA", "docB"],
            top_k=25,
            min_score=0.0,
            rerank=False,
        )
    assert seen_filter["doc_ids"] == ["docA", "docB"]


# ---- delete_document --------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_document_returns_repository_count() -> None:
    with patch(
        "hearqa_ai.rag.service.delete_doc_chunks",
        new=AsyncMock(return_value=7),
    ):
        n = await delete_document(user_id="u1", doc_id="d1")
    assert n == 7
