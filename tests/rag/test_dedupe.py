"""Tests for near-duplicate chunk dedup + the RAG_MIN_SCORE floor."""

from __future__ import annotations

from hearqa_ai.rag.service import RAG_MIN_SCORE, _dedupe_by_content


def _chunk(content: str) -> dict[str, object]:
    return {"content": content, "doc_id": "d1", "chunk_idx": 0}


def test_min_score_floor_is_nonzero() -> None:
    """Grounding callers must not ship 0.0-score noise."""
    assert RAG_MIN_SCORE > 0.0


def test_dedupe_drops_near_identical_chunk() -> None:
    a = _chunk("the quick brown fox jumps over the lazy dog every morning")
    b = _chunk("the quick brown fox jumps over the lazy dog every morning too")
    kept = _dedupe_by_content([(0.9, a), (0.8, b)])
    assert len(kept) == 1
    assert kept[0][1] is a  # highest-ranked instance survives


def test_dedupe_keeps_distinct_chunks() -> None:
    a = _chunk("kubernetes pod scheduling and node affinity rules")
    b = _chunk("postgres vacuum and autovacuum tuning parameters")
    kept = _dedupe_by_content([(0.9, a), (0.8, b)])
    assert len(kept) == 2


def test_dedupe_preserves_rank_order() -> None:
    a = _chunk("alpha beta gamma delta")
    b = _chunk("epsilon zeta eta theta")
    c = _chunk("alpha beta gamma delta")  # dup of a
    kept = _dedupe_by_content([(0.9, a), (0.7, b), (0.5, c)])
    assert [k[1] for k in kept] == [a, b]


def test_dedupe_keeps_empty_content_chunks() -> None:
    a = _chunk("")
    b = _chunk("")
    kept = _dedupe_by_content([(0.9, a), (0.8, b)])
    assert len(kept) == 2  # empty token sets are never treated as dups
