"""PR 11 — Whisper prompt-seed entity extractor tests.

The extractor is regex-based + frequency-ranked over the user's
indexed RAG corpus. Tests cover:

  - Single-word entity / acronym / multi-word capture
  - Stop-set filtering (sentence-starters, weekdays, interjections)
  - Multi-word match has leading stop-set words stripped
  - Deduplication preserves first-occurrence order
  - extract_top_entities aggregates frequency across chunks
  - build_whisper_prompt_seed bounds at WHISPER_PROMPT_SEED_MAX_CHARS
  - Empty chunks → empty result
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.rag.service import (
    WHISPER_PROMPT_SEED_MAX_CHARS,
    _extract_entities_from_text,
    _strip_leading_stop_words,
    build_whisper_prompt_seed,
    extract_top_entities,
)

# ---- Single-text entity extraction -----------------------------------------


def test_extracts_acronyms_camelcase_and_multiword() -> None:
    text = (
        "Sarah Chen joined the Kubernetes deployment. "
        "PostgreSQL is the primary DB; REST API hits the worker."
    )
    entities = _extract_entities_from_text(text)
    assert "Sarah Chen" in entities
    assert "Kubernetes" in entities
    assert "PostgreSQL" in entities
    assert "DB" in entities
    assert "REST" in entities
    assert "API" in entities


def test_strips_leading_stop_words_from_multiword_match() -> None:
    """'Hi Sarah Chen' → 'Sarah Chen' (sentence-starter dropped)."""
    text = "Hi Sarah Chen, welcome to the team."
    entities = _extract_entities_from_text(text)
    assert "Sarah Chen" in entities
    assert "Hi Sarah Chen" not in entities


def test_dedupes_repeated_entities_preserves_order() -> None:
    text = "PostgreSQL is great. We picked PostgreSQL again. Sarah Chen says Sarah Chen."
    entities = _extract_entities_from_text(text)
    assert entities == ["PostgreSQL", "Sarah Chen"]


def test_drops_pure_stop_set_entries() -> None:
    text = "Hi. Hello. The Monday standup is at 9. Yes."
    entities = _extract_entities_from_text(text)
    # Every capitalised word here is in the stop set, so nothing
    # survives. ("Monday standup" doesn't match the multi-word
    # pattern because "standup" is lowercase.)
    assert entities == []


def test_single_residual_stopset_word_dropped_after_strip() -> None:
    """'The Friday' → strip 'The', then 'Friday' is also stop-set, so drop."""
    text = "Block the Friday merge window."
    entities = _extract_entities_from_text(text)
    assert "Friday" not in entities


def test_strip_leading_stop_words_helper() -> None:
    assert _strip_leading_stop_words("Sarah Chen") == "Sarah Chen"
    assert _strip_leading_stop_words("Hi Sarah Chen") == "Sarah Chen"
    assert _strip_leading_stop_words("The Friday") is None
    assert _strip_leading_stop_words("Hi") is None


# ---- Frequency aggregation across chunks ------------------------------------


@pytest.mark.asyncio
async def test_extract_top_entities_aggregates_frequency() -> None:
    fake_chunks = [
        {"content": "PostgreSQL is the primary DB. PostgreSQL handles all writes."},
        {"content": "Kubernetes orchestrates everything. PostgreSQL lives in a Kubernetes pod."},
        {"content": "Sarah Chen ran the migration to PostgreSQL."},
    ]
    with patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=fake_chunks),
    ):
        entities = await extract_top_entities(user_id="u1", k=10)

    # PostgreSQL appears in all 3 chunks → highest frequency.
    # Kubernetes in 1 chunk. Sarah Chen in 1. DB in 1.
    assert entities[0] == "PostgreSQL"
    # Frequency tiebreak goes to alphabetical order: DB < Kubernetes < Sarah Chen
    assert set(entities) >= {"PostgreSQL", "Kubernetes", "Sarah Chen", "DB"}


@pytest.mark.asyncio
async def test_extract_top_entities_respects_k() -> None:
    fake_chunks = [
        {"content": f"Entity{i} appeared with Entity{i} again." for i in range(50)}
    ]
    # Each chunk contributes a distinct entity; we want only top 10.
    fake_chunks = [
        {"content": f"Foo{i} again Foo{i} also Foo{i}."} for i in range(20)
    ]
    with patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=fake_chunks),
    ):
        entities = await extract_top_entities(user_id="u1", k=5)
    assert len(entities) == 5


@pytest.mark.asyncio
async def test_extract_top_entities_empty_corpus_returns_empty() -> None:
    with patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=[]),
    ):
        entities = await extract_top_entities(user_id="u1")
    assert entities == []


@pytest.mark.asyncio
async def test_extract_top_entities_skips_non_string_content() -> None:
    """Defensive — a malformed DDB row with non-string content
    shouldn't blow up the extractor."""
    fake_chunks: list[dict[str, Any]] = [
        {"content": None},
        {"content": 12345},
        {"content": "PostgreSQL is fine here."},
    ]
    with patch(
        "hearqa_ai.rag.service.query_chunks_for_user_cached",
        new=AsyncMock(return_value=fake_chunks),
    ):
        entities = await extract_top_entities(user_id="u1")
    assert entities == ["PostgreSQL"]


@pytest.mark.asyncio
async def test_extract_top_entities_forwards_doc_ids_scope() -> None:
    """When the caller scopes by doc_ids, the repository call must
    receive the same filter so it doesn't read the user's full
    corpus."""
    capture: dict[str, Any] = {}

    async def fake_query(user_id: str, doc_ids: list[str] | None = None) -> list[dict[str, Any]]:
        capture["user_id"] = user_id
        capture["doc_ids"] = doc_ids
        return []

    with patch("hearqa_ai.rag.service.query_chunks_for_user_cached", new=fake_query):
        await extract_top_entities(user_id="u1", doc_ids=["doc-a", "doc-b"])
    assert capture["user_id"] == "u1"
    assert capture["doc_ids"] == ["doc-a", "doc-b"]


# ---- build_whisper_prompt_seed ---------------------------------------------


def test_build_whisper_prompt_seed_joins_with_commas() -> None:
    out = build_whisper_prompt_seed(["Sarah Chen", "Kubernetes", "PostgreSQL"])
    assert out == "Sarah Chen, Kubernetes, PostgreSQL"


def test_build_whisper_prompt_seed_empty_returns_empty_string() -> None:
    assert build_whisper_prompt_seed([]) == ""


def test_build_whisper_prompt_seed_respects_char_cap() -> None:
    """Add many long entities; the result must not exceed the cap.
    Whisper's prompt window is ~224 tokens; our byte cap is a
    conservative under-budget."""
    entities = [f"VeryLongEntityName{i:04d}" for i in range(200)]
    out = build_whisper_prompt_seed(entities)
    assert len(out) <= WHISPER_PROMPT_SEED_MAX_CHARS


def test_build_whisper_prompt_seed_truncates_at_entity_boundary() -> None:
    """Truncation must not split a single entity in half — every
    seed token should be a complete proper noun."""
    long_entity = "x" * (WHISPER_PROMPT_SEED_MAX_CHARS + 10)
    out = build_whisper_prompt_seed(["Short", long_entity, "AnotherShort"])
    # The long entity doesn't fit AFTER "Short, " so it's skipped.
    # We don't add a partial slice of it.
    assert out == "Short"
    assert "AnotherShort" not in out  # also skipped because order matters
