"""HTTP endpoint tests for /v1/rag/*.

Service-layer functions are mocked at their import points in the
router so the test suite stays hermetic. Focuses on:

  - Request/response shape contracts (so a future schema bump
    breaks here and not in production).
  - Validation surfaces (missing fields, oversized payloads, invalid
    top_k).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

# ---- POST /v1/rag/index -----------------------------------------------------


def test_index_endpoint_returns_counts(client: TestClient) -> None:
    canned = {
        "chunks_written": 7,
        "chunks_deleted": 2,
        "embed_token_count": 9999,
    }
    with patch(
        "hearqa_ai.rag.router.index_document",
        new=AsyncMock(return_value=canned),
    ):
        response = client.post(
            "/v1/rag/index",
            json={
                "user_id": "u1",
                "doc_id": "d1",
                "content": "hello",
                "chunk_size_tokens": 500,
                "overlap_tokens": 50,
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "user_id": "u1",
        "doc_id": "d1",
        "chunks_written": 7,
        "chunks_deleted": 2,
        "embed_token_count": 9999,
    }


def test_index_endpoint_uses_plan_defaults_when_unspecified(client: TestClient) -> None:
    seen_kwargs: dict[str, object] = {}

    async def _capture(**kwargs: object) -> dict[str, int]:
        seen_kwargs.update(kwargs)
        return {"chunks_written": 1, "chunks_deleted": 0, "embed_token_count": 1}

    with patch(
        "hearqa_ai.rag.router.index_document", side_effect=_capture,
    ):
        response = client.post(
            "/v1/rag/index",
            json={"user_id": "u1", "doc_id": "d1", "content": "hi"},
        )

    assert response.status_code == 200
    assert seen_kwargs["chunk_size_tokens"] == 1000
    assert seen_kwargs["overlap_tokens"] == 200


def test_index_endpoint_rejects_missing_user_id(client: TestClient) -> None:
    response = client.post(
        "/v1/rag/index",
        json={"doc_id": "d1", "content": "x"},
    )
    assert response.status_code == 422


def test_index_endpoint_rejects_oversized_content(client: TestClient) -> None:
    response = client.post(
        "/v1/rag/index",
        json={
            "user_id": "u1",
            "doc_id": "d1",
            "content": "x" * 200_001,
        },
    )
    assert response.status_code == 422


def test_index_endpoint_rejects_invalid_chunk_size(client: TestClient) -> None:
    response = client.post(
        "/v1/rag/index",
        json={
            "user_id": "u1",
            "doc_id": "d1",
            "content": "x",
            "chunk_size_tokens": 99,  # below min 100
        },
    )
    assert response.status_code == 422


# ---- POST /v1/rag/search ----------------------------------------------------


def test_search_endpoint_returns_chunks_envelope(client: TestClient) -> None:
    canned = {
        "chunks": [
            {
                "doc_id": "d1",
                "chunk_idx": 0,
                "content": "alpha",
                "score": 0.92,
                "token_count": 5,
                "start_offset": 0,
                "end_offset": 5,
            },
            {
                "doc_id": "d1",
                "chunk_idx": 1,
                "content": "beta",
                "score": 0.84,
                "token_count": 4,
                "start_offset": 6,
                "end_offset": 10,
            },
        ],
        "embed_token_count": 3,
        "total_chunks_searched": 50,
    }
    with patch(
        "hearqa_ai.rag.router.search_chunks",
        new=AsyncMock(return_value=canned),
    ):
        response = client.post(
            "/v1/rag/search",
            json={
                "user_id": "u1",
                "query": "What is alpha?",
                "doc_ids": ["d1"],
                "top_k": 5,
                "min_score": 0.5,
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["embed_token_count"] == 3
    assert body["total_chunks_searched"] == 50
    assert [c["content"] for c in body["chunks"]] == ["alpha", "beta"]
    assert body["chunks"][0]["score"] == 0.92


def test_search_endpoint_uses_plan_defaults(client: TestClient) -> None:
    seen: dict[str, object] = {}

    async def _capture(**kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {"chunks": [], "embed_token_count": 1, "total_chunks_searched": 0}

    with patch(
        "hearqa_ai.rag.router.search_chunks", side_effect=_capture,
    ):
        response = client.post(
            "/v1/rag/search",
            json={"user_id": "u1", "query": "anything"},
        )

    assert response.status_code == 200
    assert seen["top_k"] == 25
    assert seen["min_score"] == 0.0
    assert seen["doc_ids"] is None


def test_search_endpoint_rejects_oversized_top_k(client: TestClient) -> None:
    response = client.post(
        "/v1/rag/search",
        json={"user_id": "u1", "query": "q", "top_k": 201},
    )
    assert response.status_code == 422


def test_search_endpoint_rejects_missing_query(client: TestClient) -> None:
    response = client.post(
        "/v1/rag/search",
        json={"user_id": "u1"},
    )
    assert response.status_code == 422


# ---- DELETE /v1/rag/documents/{user_id}/{doc_id} ----------------------------


def test_delete_endpoint_returns_count(client: TestClient) -> None:
    with patch(
        "hearqa_ai.rag.router.delete_document",
        new=AsyncMock(return_value=12),
    ):
        response = client.delete("/v1/rag/documents/u1/d1")

    assert response.status_code == 200
    body = response.json()
    assert body == {"user_id": "u1", "doc_id": "d1", "chunks_deleted": 12}


def test_delete_endpoint_idempotent_returns_zero_when_no_chunks(client: TestClient) -> None:
    """Deleting a doc that was never indexed returns 0, NOT 404. The
    DELETE semantic is idempotent — the caller's intent ('there
    should be no chunks for this doc') is satisfied either way."""
    with patch(
        "hearqa_ai.rag.router.delete_document",
        new=AsyncMock(return_value=0),
    ):
        response = client.delete("/v1/rag/documents/u1/nonexistent")
    assert response.status_code == 200
    assert response.json()["chunks_deleted"] == 0
