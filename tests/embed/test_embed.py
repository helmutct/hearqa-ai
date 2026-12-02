"""Tests for hearqa_ai.embed — Titan Embed v2 wrapper + endpoint.

Bedrock is mocked at the boto3 client layer so the suite stays
hermetic. We assert:

  - Request validation: text XOR texts is enforced.
  - Wire payload to Titan matches the v2 native shape
    (inputText / dimensions / normalize).
  - Single-shape response carries `embedding`; batch-shape response
    carries `embeddings` in input order.
  - Token count surfaces from the upstream response.
  - Schema caps fire before the agent runs (per-text + batch-size
    + dimensions-literal).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.embed.agent import _build_payload, embed_batch, embed_one
from hearqa_ai.embed.schemas import EmbedRequest


def _bedrock_response(vector: list[float], tokens: int) -> dict[str, Any]:
    """Build the Bedrock invoke_model response shape Titan emits."""
    body = json.dumps(
        {"embedding": vector, "inputTextTokenCount": tokens},
    ).encode("utf-8")

    body_mock = MagicMock()
    body_mock.read = AsyncMock(return_value=body)
    return {"body": body_mock}


def _patch_bedrock(responses: list[dict[str, Any]]):
    """Patch aioboto3.Session().client('bedrock-runtime') so every
    invoke_model call returns the next response in the list."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.invoke_model = AsyncMock(side_effect=responses)

    session = MagicMock()
    session.client = MagicMock(return_value=client)

    return patch(
        "hearqa_ai.embed.agent.aioboto3.Session",
        return_value=session,
    ), client


# ---- _build_payload ---------------------------------------------------------


def test_build_payload_matches_titan_v2_shape() -> None:
    body = _build_payload("hello world", dimensions=1024, normalize=True)
    parsed = json.loads(body)
    assert parsed == {
        "inputText": "hello world",
        "dimensions": 1024,
        "normalize": True,
    }


def test_build_payload_honours_normalize_flag() -> None:
    body = _build_payload("x", dimensions=256, normalize=False)
    parsed = json.loads(body)
    assert parsed["normalize"] is False
    assert parsed["dimensions"] == 256


# ---- embed_one --------------------------------------------------------------


@pytest.mark.asyncio
async def test_embed_one_returns_vector_and_token_count() -> None:
    patcher, client = _patch_bedrock(
        [_bedrock_response([0.1, 0.2, 0.3], tokens=4)],
    )
    with patcher:
        vector, tokens = await embed_one("hello", dimensions=1024, normalize=True)
    assert vector == [0.1, 0.2, 0.3]
    assert tokens == 4
    client.invoke_model.assert_awaited_once()
    body_bytes = client.invoke_model.call_args.kwargs["body"]
    assert json.loads(body_bytes)["inputText"] == "hello"


# ---- embed_batch ------------------------------------------------------------


@pytest.mark.asyncio
async def test_embed_batch_returns_vectors_in_input_order() -> None:
    """Critical correctness property — the caller persists the
    vectors aligned with the input messages. Reordering would
    silently associate embeddings with the wrong rows."""
    patcher, client = _patch_bedrock(
        [
            _bedrock_response([1.0, 0.0, 0.0], tokens=2),
            _bedrock_response([0.0, 1.0, 0.0], tokens=3),
            _bedrock_response([0.0, 0.0, 1.0], tokens=4),
        ],
    )
    with patcher:
        vectors, tokens = await embed_batch(
            ["a", "b", "c"], dimensions=1024, normalize=True,
        )
    assert vectors == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    assert tokens == 2 + 3 + 4
    assert client.invoke_model.await_count == 3


@pytest.mark.asyncio
async def test_embed_batch_empty_short_circuits_without_calling_bedrock() -> None:
    patcher, client = _patch_bedrock([])
    with patcher:
        vectors, tokens = await embed_batch([], dimensions=1024, normalize=True)
    assert vectors == []
    assert tokens == 0
    client.invoke_model.assert_not_called()


# ---- HTTP endpoint ----------------------------------------------------------


def test_router_single_text_returns_embedding_field(client: TestClient) -> None:
    """The single shape returns `embedding`, NOT `embeddings`. The
    contract is deliberately not "always return embeddings array of
    length 1" so single-message inserts skip an unwrap."""
    canned = [0.5] * 1024
    with patch(
        "hearqa_ai.embed.router.embed_one",
        new=AsyncMock(return_value=(canned, 7)),
    ), patch(
        "hearqa_ai.embed.router.embed_batch", new=AsyncMock(),
    ) as mock_batch:
        response = client.post(
            "/v1/embed",
            json={"text": "hello", "dimensions": 1024},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["embedding"] == canned
    assert body["embeddings"] is None
    assert body["dimensions"] == 1024
    assert body["input_token_count"] == 7
    assert body["model_id"].startswith("amazon.titan-embed-text-v2")
    mock_batch.assert_not_awaited()


def test_router_batch_returns_embeddings_field(client: TestClient) -> None:
    vectors = [[0.1, 0.2], [0.3, 0.4]]
    with patch(
        "hearqa_ai.embed.router.embed_batch",
        new=AsyncMock(return_value=(vectors, 11)),
    ), patch(
        "hearqa_ai.embed.router.embed_one", new=AsyncMock(),
    ) as mock_single:
        response = client.post(
            "/v1/embed",
            json={"texts": ["a", "b"], "dimensions": 256},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["embedding"] is None
    assert body["embeddings"] == vectors
    assert body["dimensions"] == 256
    assert body["input_token_count"] == 11
    mock_single.assert_not_awaited()


def test_router_rejects_both_text_and_texts(client: TestClient) -> None:
    response = client.post(
        "/v1/embed",
        json={"text": "a", "texts": ["b"]},
    )
    assert response.status_code == 422
    assert "Provide exactly one" in response.json()["detail"]


def test_router_rejects_neither_text_nor_texts(client: TestClient) -> None:
    response = client.post("/v1/embed", json={})
    assert response.status_code == 422


def test_router_rejects_invalid_dimensions(client: TestClient) -> None:
    """Pydantic Literal[256, 512, 1024] catches the wrong dim at
    validation time, before any Bedrock call."""
    response = client.post(
        "/v1/embed",
        json={"text": "a", "dimensions": 384},
    )
    assert response.status_code == 422


def test_router_rejects_oversized_batch(client: TestClient) -> None:
    response = client.post(
        "/v1/embed",
        json={"texts": ["x"] * 33},
    )
    assert response.status_code == 422


def test_router_rejects_oversized_single_text(client: TestClient) -> None:
    response = client.post(
        "/v1/embed",
        json={"text": "x" * 8001},
    )
    assert response.status_code == 422


def test_router_normalize_default_is_true(client: TestClient) -> None:
    """Default cosine path — normalised vectors so retrieval can use
    dot product. Asserting at the endpoint layer means a future
    refactor that flips the default surfaces here."""
    canned = [0.0]
    seen: dict[str, bool] = {}

    async def _capture(text: str, *, dimensions: int, normalize: bool):
        seen["normalize"] = normalize
        return canned, 1

    with patch("hearqa_ai.embed.router.embed_one", new=_capture):
        response = client.post("/v1/embed", json={"text": "hi"})

    assert response.status_code == 200
    assert seen["normalize"] is True


# ---- Request schema validation directly -------------------------------------


def test_schema_accepts_only_supported_dimensions() -> None:
    """Pydantic Literal enforces the closed set."""
    EmbedRequest(text="x", dimensions=256)
    EmbedRequest(text="x", dimensions=512)
    EmbedRequest(text="x", dimensions=1024)
    with pytest.raises(ValueError):
        EmbedRequest(text="x", dimensions=384)  # type: ignore[arg-type]


def test_schema_default_dimensions_is_1024() -> None:
    """Production path uses the highest-recall variant by default;
    callers opt down for cost when they know their data."""
    assert EmbedRequest(text="x").dimensions == 1024
