"""Cohere reranker wrapper tests — D4 layer 3.

httpx is mocked at the client boundary so the suite stays hermetic.
Asserts:

  - Empty docs / blank query short-circuit without calling Cohere
    (saves the call cost when there's nothing to rank).
  - Missing API key raises UpstreamUnavailable (fail-loud per B5
    lesson).
  - Cohere's response shape is parsed correctly into (idx, score)
    tuples.
  - HTTP errors / non-200 / unparseable bodies all surface as
    UpstreamUnavailable.
  - Malformed individual results are skipped with a warning, not
    crashing the whole batch.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from hearqa_ai.config import get_settings
from hearqa_ai.rag.reranker import rerank
from hearqa_ai.shared.errors import UpstreamUnavailable


def _set_key(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    """Mutate the cached Settings instance to install / unset the API
    key in tests. pydantic-settings caches at lru_cache(1) so we
    poke the underlying object directly."""
    settings = get_settings()
    object.__setattr__(settings, "cohere_api_key", key)


def _http_response(status_code: int = 200, json_body: Any = None) -> MagicMock:
    """Build a MagicMock that quacks like an httpx.Response."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.json = MagicMock(return_value=json_body or {})
    resp.text = str(json_body) if json_body is not None else ""
    return resp


# ---- Short-circuits ---------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_documents_returns_empty_without_http_call() -> None:
    _set_key(pytest.MonkeyPatch(), "fake-key")
    with patch("hearqa_ai.rag.reranker.httpx.AsyncClient") as mock_client:
        result = await rerank(query="anything", documents=[], top_n=10)
    assert result == []
    mock_client.assert_not_called()


@pytest.mark.asyncio
async def test_blank_query_returns_empty_without_http_call() -> None:
    _set_key(pytest.MonkeyPatch(), "fake-key")
    with patch("hearqa_ai.rag.reranker.httpx.AsyncClient") as mock_client:
        result = await rerank(query="   ", documents=["doc"], top_n=10)
    assert result == []
    mock_client.assert_not_called()


# ---- Fail-loud on missing config -------------------------------------------


@pytest.mark.asyncio
async def test_missing_api_key_raises_upstream_unavailable() -> None:
    """B5 lesson: a Cohere outage / unconfigured key must NOT silently
    degrade to vector-only. The hybrid orchestrator's whole point is
    the rerank — without it we'd ship a lower-quality result while
    claiming to use D4. Fail loud so the caller surfaces 503."""
    _set_key(pytest.MonkeyPatch(), "")
    with pytest.raises(UpstreamUnavailable) as exc_info:
        await rerank(query="q", documents=["d"], top_n=10)
    assert "not configured" in str(exc_info.value).lower()


# ---- Happy path: parse Cohere response ------------------------------------


@pytest.mark.asyncio
async def test_parses_cohere_results_into_tuples() -> None:
    _set_key(pytest.MonkeyPatch(), "fake-key")
    body = {
        "results": [
            {"index": 2, "relevance_score": 0.91},
            {"index": 0, "relevance_score": 0.74},
            {"index": 1, "relevance_score": 0.12},
        ],
    }
    mock_response = _http_response(status_code=200, json_body=body)
    client_inst = MagicMock()
    client_inst.__aenter__ = AsyncMock(return_value=client_inst)
    client_inst.__aexit__ = AsyncMock(return_value=None)
    client_inst.post = AsyncMock(return_value=mock_response)

    with patch(
        "hearqa_ai.rag.reranker.httpx.AsyncClient",
        return_value=client_inst,
    ):
        result = await rerank(
            query="what is X?",
            documents=["doc 0", "doc 1", "doc 2"],
            top_n=3,
        )

    assert result == [(2, 0.91), (0, 0.74), (1, 0.12)]
    # Verify the POST body shape.
    post_kwargs = client_inst.post.call_args.kwargs
    sent_body = post_kwargs["json"]
    assert sent_body["query"] == "what is X?"
    assert sent_body["documents"] == ["doc 0", "doc 1", "doc 2"]
    assert sent_body["top_n"] == 3


@pytest.mark.asyncio
async def test_top_n_capped_to_documents_length() -> None:
    """If the caller asks for more results than docs available, the
    request to Cohere uses min(top_n, len(documents)) — saves a
    pointless 'I have less than you asked for' partial response."""
    _set_key(pytest.MonkeyPatch(), "fake-key")
    body = {"results": []}
    mock_response = _http_response(status_code=200, json_body=body)
    client_inst = MagicMock()
    client_inst.__aenter__ = AsyncMock(return_value=client_inst)
    client_inst.__aexit__ = AsyncMock(return_value=None)
    client_inst.post = AsyncMock(return_value=mock_response)

    with patch(
        "hearqa_ai.rag.reranker.httpx.AsyncClient",
        return_value=client_inst,
    ):
        await rerank(query="q", documents=["a", "b"], top_n=100)
    sent = client_inst.post.call_args.kwargs["json"]
    assert sent["top_n"] == 2


# ---- Error surfaces --------------------------------------------------------


@pytest.mark.asyncio
async def test_non_200_response_raises_upstream_unavailable() -> None:
    _set_key(pytest.MonkeyPatch(), "fake-key")
    mock_response = _http_response(status_code=429, json_body={"error": "rate limited"})
    client_inst = MagicMock()
    client_inst.__aenter__ = AsyncMock(return_value=client_inst)
    client_inst.__aexit__ = AsyncMock(return_value=None)
    client_inst.post = AsyncMock(return_value=mock_response)
    with patch(
        "hearqa_ai.rag.reranker.httpx.AsyncClient",
        return_value=client_inst,
    ), pytest.raises(UpstreamUnavailable) as exc_info:
        await rerank(query="q", documents=["d"], top_n=1)
    assert "429" in str(exc_info.value)


@pytest.mark.asyncio
async def test_http_error_raises_upstream_unavailable() -> None:
    _set_key(pytest.MonkeyPatch(), "fake-key")
    client_inst = MagicMock()
    client_inst.__aenter__ = AsyncMock(return_value=client_inst)
    client_inst.__aexit__ = AsyncMock(return_value=None)
    client_inst.post = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
    with patch(
        "hearqa_ai.rag.reranker.httpx.AsyncClient",
        return_value=client_inst,
    ), pytest.raises(UpstreamUnavailable):
        await rerank(query="q", documents=["d"], top_n=1)


@pytest.mark.asyncio
async def test_unparseable_body_raises_upstream_unavailable() -> None:
    _set_key(pytest.MonkeyPatch(), "fake-key")
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json = MagicMock(side_effect=ValueError("not json"))
    mock_response.text = "not json"
    client_inst = MagicMock()
    client_inst.__aenter__ = AsyncMock(return_value=client_inst)
    client_inst.__aexit__ = AsyncMock(return_value=None)
    client_inst.post = AsyncMock(return_value=mock_response)
    with patch(
        "hearqa_ai.rag.reranker.httpx.AsyncClient",
        return_value=client_inst,
    ), pytest.raises(UpstreamUnavailable):
        await rerank(query="q", documents=["d"], top_n=1)


@pytest.mark.asyncio
async def test_malformed_individual_results_are_skipped_not_crashing() -> None:
    """A single weirdly-shaped result item gets skipped (with a log
    warning); the rest of the batch is returned. Defensive
    against Cohere shipping an API change mid-call."""
    _set_key(pytest.MonkeyPatch(), "fake-key")
    body = {
        "results": [
            {"index": 0, "relevance_score": 0.9},
            {"weird": "shape"},  # missing index AND relevance_score
            {"index": 1, "relevance_score": 0.5},
        ],
    }
    mock_response = _http_response(status_code=200, json_body=body)
    client_inst = MagicMock()
    client_inst.__aenter__ = AsyncMock(return_value=client_inst)
    client_inst.__aexit__ = AsyncMock(return_value=None)
    client_inst.post = AsyncMock(return_value=mock_response)
    with patch(
        "hearqa_ai.rag.reranker.httpx.AsyncClient",
        return_value=client_inst,
    ):
        result = await rerank(query="q", documents=["a", "b"], top_n=10)
    # 2 valid items returned, malformed one dropped.
    assert result == [(0, 0.9), (1, 0.5)]
