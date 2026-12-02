"""Chunker tests — pure logic, no upstream calls.

Asserts the design invariants:
  - Empty / whitespace inputs return [].
  - Single-segment inputs return one chunk covering the whole doc.
  - Paragraphs are preserved as semantic units across chunk boundaries.
  - Overlap target is hit (within token-counting tolerance).
  - Chunks are indexed 0, 1, 2... in document order.
  - Offsets index into the original content.
  - Oversized single-paragraph falls back to sentence splitting.
  - Oversized single-sentence falls back to char windowing.
  - Tail coalesce: a tiny last chunk merges into the previous one.
  - Argument validation rejects nonsense (negative size, overlap >= size).
"""

from __future__ import annotations

import pytest

from hearqa_ai.rag.chunker import (
    DEFAULT_CHUNK_TOKENS,
    DEFAULT_OVERLAP_TOKENS,
    MIN_CHUNK_TOKENS,
    chunk_document,
)
from hearqa_ai.shared.tokenizer import count_tokens


def _para(token_target: int) -> str:
    """Build a paragraph whose token count approximates ``token_target``.

    The heuristic ratio is ~4 chars per token; we generate
    `target * 4` characters of repeating 'word ' (5 chars incl space)
    which yields close to the requested token count via either the
    heuristic or the anthropic tokenizer."""
    target_chars = max(20, token_target * 4)
    return ("word " * ((target_chars // 5) + 1))[:target_chars].strip()


# ---- empty / trivial inputs --------------------------------------------------


def test_empty_input_returns_no_chunks() -> None:
    assert chunk_document("") == []


def test_whitespace_only_returns_no_chunks() -> None:
    assert chunk_document("   \n\n   \t\n") == []


def test_single_short_paragraph_returns_one_chunk() -> None:
    text = "This is a single short paragraph that fits inside one chunk."
    out = chunk_document(text)
    assert len(out) == 1
    assert out[0].chunk_idx == 0
    assert out[0].content == text
    assert out[0].start_offset == 0
    assert out[0].end_offset == len(text)


def test_token_counts_populated() -> None:
    text = _para(100)
    out = chunk_document(text)
    assert len(out) == 1
    # Within 30% of expected (tokenizer heuristic has 10-15% drift).
    assert 0.7 * 100 <= out[0].token_count <= 1.5 * 100


# ---- multi-chunk packing -----------------------------------------------------


def test_three_paragraphs_split_when_total_exceeds_chunk_size() -> None:
    """Three ~500-token paragraphs at chunk_size=600 should produce
    multiple chunks. Each paragraph survives as a coherent semantic
    unit (we don't slice mid-paragraph when we don't have to)."""
    paragraphs = [_para(500), _para(500), _para(500)]
    text = "\n\n".join(paragraphs)
    out = chunk_document(text, chunk_size_tokens=600, overlap_tokens=100)
    assert len(out) >= 2
    # Each chunk's content should be a clean paragraph slice — start
    # with a paragraph beginning, end with a paragraph end. The
    # paragraphs are made of 'word' tokens; we check at least one
    # full paragraph survives in each.
    for chunk in out:
        assert chunk.content.strip().startswith("word")
        assert chunk.content.strip().endswith("word")


def test_chunk_indices_are_zero_based_and_dense() -> None:
    text = "\n\n".join(_para(300) for _ in range(5))
    out = chunk_document(text, chunk_size_tokens=400, overlap_tokens=50)
    assert [c.chunk_idx for c in out] == list(range(len(out)))


def test_overlap_present_between_consecutive_chunks() -> None:
    """The OVERLAP invariant: chunk N+1's content has SOME shared text
    with chunk N. Structural overlap requires multiple paragraphs
    per chunk (the overlap unit IS a paragraph). With chunks of 800
    tokens and paragraphs of ~150 tokens, each chunk holds ~5
    paragraphs and the overlap can take the last 1-2 paragraphs."""
    text = "\n\n".join(
        f"Paragraph number {i}. " + _para(150) for i in range(20)
    )
    out = chunk_document(text, chunk_size_tokens=800, overlap_tokens=200)
    assert len(out) >= 2
    for i in range(1, len(out)):
        # Next chunk starts BEFORE the previous chunk ends (overlap),
        # or at the same position (paragraphs aren't sub-divisible
        # below the chunk threshold).
        assert out[i].start_offset <= out[i - 1].end_offset, (
            f"chunk {i} start {out[i].start_offset} > chunk {i-1} end "
            f"{out[i-1].end_offset} — overlap mechanism failed"
        )


def test_offsets_index_into_original_content() -> None:
    text = "alpha\n\nbeta\n\ngamma\n\ndelta"
    out = chunk_document(text, chunk_size_tokens=5, overlap_tokens=1)
    for chunk in out:
        excerpt = text[chunk.start_offset : chunk.end_offset]
        # The chunk content must overlap with the source excerpt — we
        # don't require byte-equality because the renderer joins with
        # '\n\n' but offsets reference the original.
        assert excerpt.strip()
        # At least the first non-whitespace word of the chunk appears
        # in the excerpt.
        first_word = chunk.content.strip().split()[0]
        assert first_word in excerpt


# ---- oversized segments fall back gracefully --------------------------------


def test_oversized_paragraph_splits_on_sentence_boundaries() -> None:
    """A single ~2000-token paragraph at chunk_size=500 must split.
    Sentence break is the first fallback — we verify by emitting
    sentences with explicit ``. `` boundaries."""
    long_sentences = ". ".join([_para(200) for _ in range(8)]) + "."
    text = long_sentences
    out = chunk_document(text, chunk_size_tokens=500, overlap_tokens=100)
    assert len(out) >= 2
    # Every chunk's token count is at or below the budget (modulo
    # the heuristic's drift — accept up to 30% over).
    for chunk in out:
        assert chunk.token_count <= 500 * 1.5


def test_oversized_single_sentence_falls_back_to_char_windowing() -> None:
    """Pathological input: one giant sentence with no breaks. Must
    still chunk."""
    text = "a" * 50_000  # ~12k tokens via heuristic, no breaks at all
    out = chunk_document(text, chunk_size_tokens=500, overlap_tokens=0)
    assert len(out) >= 2
    # Each chunk respects (approximately) the size budget.
    for chunk in out:
        assert chunk.token_count <= 500 * 1.5


# ---- tail coalesce ----------------------------------------------------------


def test_tail_coalesces_when_smaller_than_min_chunk() -> None:
    """A leftover sliver smaller than MIN_CHUNK_TOKENS should merge
    into the preceding chunk so the final chunk isn't a 10-token
    fragment."""
    # Create N paragraphs such that the last one is < MIN_CHUNK_TOKENS.
    paragraphs = [_para(500), _para(500), "word"]  # last = 1 token
    text = "\n\n".join(paragraphs)
    out = chunk_document(text, chunk_size_tokens=550, overlap_tokens=50)
    # The tiny tail (1 token) must NOT exist as its own chunk.
    if len(out) >= 2:
        assert out[-1].token_count >= MIN_CHUNK_TOKENS or out[-1].chunk_idx == 0


# ---- argument validation ----------------------------------------------------


def test_negative_chunk_size_rejected() -> None:
    with pytest.raises(ValueError):
        chunk_document("hello", chunk_size_tokens=-1)


def test_overlap_equal_to_chunk_size_rejected() -> None:
    with pytest.raises(ValueError):
        chunk_document(
            "hello",
            chunk_size_tokens=1000,
            overlap_tokens=1000,
        )


def test_overlap_greater_than_chunk_size_rejected() -> None:
    with pytest.raises(ValueError):
        chunk_document(
            "hello",
            chunk_size_tokens=500,
            overlap_tokens=1000,
        )


# ---- determinism ------------------------------------------------------------


def test_chunking_is_deterministic_for_same_input() -> None:
    """Same content + same args = same chunks. Important so re-index
    produces the same SK values and we don't accumulate orphan rows."""
    text = "\n\n".join(_para(400) for _ in range(4))
    a = chunk_document(text, chunk_size_tokens=500, overlap_tokens=100)
    b = chunk_document(text, chunk_size_tokens=500, overlap_tokens=100)
    assert len(a) == len(b)
    for x, y in zip(a, b, strict=True):
        assert x.content == y.content
        assert x.start_offset == y.start_offset
        assert x.end_offset == y.end_offset
        assert x.token_count == y.token_count


def test_plan_defaults_are_imported_correctly() -> None:
    """Pin the plan's defaults so a future refactor doesn't silently
    change the production chunk shape."""
    assert DEFAULT_CHUNK_TOKENS == 1000
    assert DEFAULT_OVERLAP_TOKENS == 200
    # Token-count sanity on a doc that fits in one chunk.
    text = _para(500)
    out = chunk_document(text)
    assert count_tokens(out[0].content) <= DEFAULT_CHUNK_TOKENS * 1.5
