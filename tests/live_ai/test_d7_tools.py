"""D7 — tool schema + executor unit tests.

The ``execute_search_user_docs`` function is the leaf of the D7
loop. Asserts:

  * Empty/missing query returns is_error=True (defensive against
    Claude streaming malformed JSON).
  * Successful RAG search returns chunks with the expected envelope.
  * RAG upstream failure (UpstreamUnavailable) retries vector-only,
    then surfaces is_error=True without raising.
  * Other RAG failures surface as is_error=True without raising.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.live_ai.tools import (
    SEARCH_USER_DOCS_TOOL,
    SEARCH_USER_DOCS_TOOL_NAME,
    execute_search_user_docs,
)
from hearqa_ai.shared.errors import UpstreamUnavailable

# ---- Tool schema --------------------------------------------------------


def test_tool_definition_has_name_description_and_schema() -> None:
    assert SEARCH_USER_DOCS_TOOL["name"] == SEARCH_USER_DOCS_TOOL_NAME
    assert isinstance(SEARCH_USER_DOCS_TOOL["description"], str)
    # Description is deliberately verbose (Claude tunes its
    # invocation decision on this text). Catch any future PR that
    # trims it below the threshold where invocations become flaky.
    assert len(SEARCH_USER_DOCS_TOOL["description"]) > 500

    schema = SEARCH_USER_DOCS_TOOL["input_schema"]
    assert isinstance(schema, dict)
    assert schema["type"] == "object"
    props = schema["properties"]
    assert isinstance(props, dict)
    assert "query" in props
    required = schema["required"]
    assert isinstance(required, list)
    assert "query" in required


# ---- Executor — happy path ----------------------------------------------


@pytest.mark.asyncio
async def test_execute_returns_chunks_on_success() -> None:
    fake_chunks = [
        {"doc_id": "d1", "content": "hello", "score": 0.91},
        {"doc_id": "d2", "content": "world", "score": 0.83},
    ]

    async def _ok(**_kwargs: Any) -> dict[str, object]:
        return {
            "chunks": fake_chunks,
            "embed_token_count": 4,
            "total_chunks_searched": 2,
        }

    with patch(
        "hearqa_ai.live_ai.tools.search_chunks",
        new=AsyncMock(side_effect=_ok),
    ):
        result = await execute_search_user_docs(
            user_id="u1",
            doc_ids=["d1", "d2"],
            raw_input={"query": "what is recursion"},
        )

    assert result["is_error"] is False
    assert result["error"] is None
    assert len(result["chunks"]) == 2
    assert result["chunks"][0]["doc_id"] == "d1"
    assert result["chunks"][0]["score"] == pytest.approx(0.91)


# ---- Executor — empty query short-circuit ------------------------------


@pytest.mark.asyncio
async def test_execute_returns_is_error_on_empty_query() -> None:
    result = await execute_search_user_docs(
        user_id="u1",
        doc_ids=["d1"],
        raw_input={"query": "   "},
    )
    assert result["is_error"] is True
    assert "query" in (result["error"] or "")
    assert result["chunks"] == []


@pytest.mark.asyncio
async def test_execute_returns_is_error_when_input_lacks_query_key() -> None:
    """Claude could (in principle) stream malformed JSON missing
    required fields. We catch it server-side and return is_error so
    the model handles it gracefully."""
    result = await execute_search_user_docs(
        user_id="u1",
        doc_ids=["d1"],
        raw_input={"wrong_key": "stuff"},
    )
    assert result["is_error"] is True
    assert result["chunks"] == []


# ---- Executor — RAG upstream failure → retry vector-only --------------


@pytest.mark.asyncio
async def test_rag_rerank_failure_retries_vector_only() -> None:
    """First call fails with UpstreamUnavailable (Cohere down). The
    executor retries with rerank=False; if that succeeds, the
    chunks come back as normal."""
    call_log: list[bool] = []

    async def _flaky(**kwargs: Any) -> dict[str, object]:
        rerank = bool(kwargs.get("rerank"))
        call_log.append(rerank)
        if rerank:
            raise UpstreamUnavailable("cohere unavailable")
        return {
            "chunks": [{"doc_id": "d1", "content": "fallback", "score": 0.5}],
            "embed_token_count": 4,
            "total_chunks_searched": 10,
        }

    with patch(
        "hearqa_ai.live_ai.tools.search_chunks",
        new=AsyncMock(side_effect=_flaky),
    ):
        result = await execute_search_user_docs(
            user_id="u1",
            doc_ids=["d1"],
            raw_input={"query": "q"},
        )

    # First call with rerank=True (failed), second with rerank=False (ok).
    assert call_log == [True, False]
    assert result["is_error"] is False
    assert len(result["chunks"]) == 1
    assert result["chunks"][0]["content"] == "fallback"


@pytest.mark.asyncio
async def test_rag_both_paths_failing_returns_is_error() -> None:
    """When both rerank AND vector-only retry fail, surface
    is_error=True without raising. Claude pivots to the pre-loaded
    static context."""

    async def _always_broken(**kwargs: Any) -> dict[str, object]:
        if kwargs.get("rerank"):
            raise UpstreamUnavailable("cohere unavailable")
        raise RuntimeError("ddb timeout")

    with patch(
        "hearqa_ai.live_ai.tools.search_chunks",
        new=AsyncMock(side_effect=_always_broken),
    ):
        result = await execute_search_user_docs(
            user_id="u1",
            doc_ids=["d1"],
            raw_input={"query": "q"},
        )

    assert result["is_error"] is True
    assert "search failed" in (result["error"] or "")
    assert result["chunks"] == []


@pytest.mark.asyncio
async def test_rag_non_upstream_error_returns_is_error_without_raising() -> None:
    """A non-UpstreamUnavailable exception (programming bug, DDB
    timeout, etc.) is caught and returned as is_error so the model
    keeps streaming rather than the user seeing a 500."""

    async def _explode(**_kwargs: Any) -> dict[str, object]:
        raise ValueError("unexpected schema")

    with patch(
        "hearqa_ai.live_ai.tools.search_chunks",
        new=AsyncMock(side_effect=_explode),
    ):
        result = await execute_search_user_docs(
            user_id="u1",
            doc_ids=["d1"],
            raw_input={"query": "q"},
        )

    assert result["is_error"] is True
    assert "ValueError" in (result["error"] or "")
    assert result["chunks"] == []
