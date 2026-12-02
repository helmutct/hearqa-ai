"""Token-aware paragraph-respecting document chunker.

Why this design (vs simpler alternatives)
==========================================

  - **Character windows** (``content[i:i+N]``): fast but slices
    semantic units arbitrarily — a single sentence routinely lands in
    two chunks, killing retrieval quality.
  - **Token windows** (raw token slicing): respects token boundaries
    but still slices mid-paragraph. The model gets fragments that
    don't read as complete thoughts.
  - **Paragraph windows** (this): packs whole paragraphs until the
    chunk's token budget is hit. The OVERLAP between consecutive
    chunks is also paragraph-aligned — we backtrack to the last
    paragraphs whose combined token count covers the overlap
    target. Semantic units survive intact across the boundary.

When paragraphs are absent (HTML blob, code with no blank lines),
we fall back to sentence splitting. When sentences are absent (a
single 5000-word block — extremely rare in OCR / Textract output),
we fall back to character windows at the per-token char-budget so
the chunker never refuses to chunk.

Token counting uses ``shared.tokenizer.count_tokens`` (anthropic
SDK when an API key is set, char heuristic otherwise — same path
B10 ships). The heuristic is accurate within 10-15% which is fine
for chunk-size budgeting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from hearqa_ai.shared.tokenizer import count_tokens

# Plan's defaults. The 200-token overlap covers ~1 paragraph in typical
# prose, ~2 paragraphs in code. 1000-token chunks fit ~750 words of
# prose or ~50 lines of code.
DEFAULT_CHUNK_TOKENS = 1000
DEFAULT_OVERLAP_TOKENS = 200

# Hard floor for a chunk's content. Below this the chunk is too small
# to be a useful retrieval target; we coalesce into the previous chunk.
MIN_CHUNK_TOKENS = 50

# Pre-compiled boundary detectors.
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
# Sentence end detection — conservative. Looks for ``[.!?]`` followed by
# whitespace + capital letter or end-of-string. Doesn't try to be
# clever about abbreviations (Mr., Dr., etc.) — over-splitting is
# safer than under-splitting at the chunk boundary.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z]|$)")


@dataclass(frozen=True)
class Chunk:
    """One indexed chunk of a document.

    ``start_offset`` and ``end_offset`` index into the ORIGINAL
    document — the caller (or the retrieval consumer) can use them
    to show source location or to re-extract the exact span when
    the index is stale.
    """

    chunk_idx: int
    content: str
    token_count: int
    start_offset: int
    end_offset: int


def _split_paragraphs(content: str) -> list[tuple[str, int, int]]:
    """Return [(paragraph, start_offset, end_offset)]. Preserves any
    intra-paragraph structure (single newlines, bullet markers, code
    indentation)."""
    segments: list[tuple[str, int, int]] = []
    pos = 0
    for match in _PARAGRAPH_BREAK.finditer(content):
        end = match.start()
        text = content[pos:end].strip("\n")
        if text:
            segments.append((text, pos, end))
        pos = match.end()
    tail = content[pos:].strip("\n")
    if tail:
        segments.append((tail, pos, len(content)))
    if not segments and content.strip():
        # No paragraph breaks at all — return the whole document as one
        # segment so the sentence-fallback path can re-split.
        segments.append((content, 0, len(content)))
    return segments


def _split_sentences(content: str, base_offset: int = 0) -> list[tuple[str, int, int]]:
    """Sentence fallback. Used when a single paragraph exceeds the
    chunk budget — we slice it on sentence boundaries so the chunker
    doesn't have to char-split until the very last resort."""
    sentences: list[tuple[str, int, int]] = []
    pos = 0
    for match in _SENTENCE_BREAK.finditer(content):
        end = match.start() + 1  # include the period
        text = content[pos:end].strip()
        if text:
            sentences.append(
                (text, base_offset + pos, base_offset + end),
            )
        pos = match.end()
    tail = content[pos:].strip()
    if tail:
        sentences.append(
            (tail, base_offset + pos, base_offset + len(content)),
        )
    if not sentences and content.strip():
        sentences.append((content, base_offset, base_offset + len(content)))
    return sentences


def _explode_oversized_segment(
    segment: tuple[str, int, int], max_tokens: int,
) -> list[tuple[str, int, int]]:
    """A single paragraph exceeds the chunk budget. Split on sentence
    boundaries; if a single sentence ALSO exceeds the budget, slice
    on character windows at the per-token char ratio."""
    text, start, end = segment
    if count_tokens(text) <= max_tokens:
        return [segment]

    pieces = _split_sentences(text, base_offset=start)
    out: list[tuple[str, int, int]] = []
    for piece_text, ps, pe in pieces:
        if count_tokens(piece_text) <= max_tokens:
            out.append((piece_text, ps, pe))
            continue
        # Single sentence still too big — character window fallback.
        # Use ~4 chars per token as a conservative estimate; the worst-
        # case oversize is still bounded.
        approx_char_budget = max_tokens * 3  # bias toward safer (smaller)
        local_pos = 0
        while local_pos < len(piece_text):
            slice_text = piece_text[local_pos : local_pos + approx_char_budget]
            slice_text = slice_text.rstrip()
            if not slice_text:
                break
            slice_end = local_pos + len(slice_text)
            out.append((slice_text, ps + local_pos, ps + slice_end))
            local_pos = slice_end
    assert end >= 0  # silence ruff F841 — keep `end` referenced for clarity
    return out


def chunk_document(
    content: str,
    *,
    chunk_size_tokens: int = DEFAULT_CHUNK_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """Split ``content`` into overlapping token-aware chunks.

    Returns chunks in document order, indexed 0, 1, 2, ...

    Empty / whitespace-only input returns ``[]``. Content that's
    smaller than one chunk returns exactly one Chunk covering the
    whole thing.
    """
    if not content or not content.strip():
        return []
    if chunk_size_tokens <= 0:
        raise ValueError("chunk_size_tokens must be positive")
    if overlap_tokens < 0 or overlap_tokens >= chunk_size_tokens:
        raise ValueError(
            "overlap_tokens must be in [0, chunk_size_tokens)",
        )

    # 1. Get paragraph segments. Explode any single paragraph that's
    #    larger than the chunk budget so packing can always make
    #    progress.
    segments: list[tuple[str, int, int]] = []
    for para in _split_paragraphs(content):
        segments.extend(_explode_oversized_segment(para, chunk_size_tokens))

    if not segments:
        return []

    # 2. Pack segments greedily into chunks. Track per-segment token
    #    counts so the overlap backtrack is exact.
    seg_tokens = [count_tokens(t) for t, _, _ in segments]

    chunks: list[Chunk] = []
    i = 0
    while i < len(segments):
        # Pack forward until adding the next segment would exceed
        # chunk_size_tokens. Always include at least one segment per
        # chunk (the explode step guarantees no single segment is
        # itself oversized).
        j = i
        running_tokens = 0
        while j < len(segments):
            if running_tokens + seg_tokens[j] > chunk_size_tokens and j > i:
                break
            running_tokens += seg_tokens[j]
            j += 1
        # j is now exclusive end of the packed window. i..j-1 inclusive.
        chunk_segments = segments[i:j]
        chunk_text = "\n\n".join(s[0] for s in chunk_segments)
        start_off = chunk_segments[0][1]
        end_off = chunk_segments[-1][2]
        chunks.append(
            Chunk(
                chunk_idx=len(chunks),
                content=chunk_text,
                token_count=running_tokens,
                start_offset=start_off,
                end_offset=end_off,
            ),
        )

        if j >= len(segments):
            break

        # 3. Backtrack for overlap. Move i back so that segments
        #    [i..j-1] from the previous chunk include ~overlap_tokens
        #    of tail content. Concretely: starting from j-1, walk
        #    backwards summing token counts until we cover the
        #    overlap target, then START the next chunk there.
        overlap_acc = 0
        new_i = j
        for k in range(j - 1, i - 1, -1):
            overlap_acc += seg_tokens[k]
            if overlap_acc >= overlap_tokens:
                new_i = k
                break
        # Guard against infinite loop: if backtracking didn't move
        # forward (the overlap target couldn't be met with available
        # segments), force progress by setting i = j.
        if new_i <= i:
            new_i = j
        i = new_i

    # 4. Coalesce a too-small tail into the previous chunk so the
    #    last chunk isn't a 10-token sliver. Min-size invariant only
    #    matters when there's a previous chunk to coalesce INTO.
    if len(chunks) >= 2 and chunks[-1].token_count < MIN_CHUNK_TOKENS:
        prev = chunks[-2]
        merged_content = prev.content + "\n\n" + chunks[-1].content
        merged = Chunk(
            chunk_idx=prev.chunk_idx,
            content=merged_content,
            token_count=count_tokens(merged_content),
            start_offset=prev.start_offset,
            end_offset=chunks[-1].end_offset,
        )
        chunks = [*chunks[:-2], merged]

    return chunks
