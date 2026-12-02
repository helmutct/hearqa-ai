"""D7 — tool_use definitions for the live-AI stream.

Why
===

Before D7 the live-AI flow pre-bakes a single static
``reference_context`` via hybrid retrieval (D4) and hands it to
Claude as a sealed input. The model can't ask follow-up retrievals,
can't refine its query mid-thought, can't say "I have enough about
X; let me look up Y now." The result: complex multi-document
questions either ship with too much context (token-budget waste) or
too little (wrong sub-section of the right doc).

D7 turns retrieval into a TOOL Claude can call when it needs to.
The pre-baked static context still ships (Claude gets it as a
starting point), but if mid-response Claude decides it needs
different chunks, it emits a ``tool_use`` block, we execute the
search, return the chunks, and Claude continues.

Why this is a quality lift, not a token-cost one
================================================

The plan calls this out as one of the highest-impact D-track items.
Worked example for a CERTIFICATION user studying for AWS Solutions
Architect, asking "how does IAM cross-account access work with
SCP-restricted accounts?":

  - Pre-D7: hybrid retrieval over the user's notes returns the top
    8 chunks ranked by overall question-similarity. The chunks are
    a mix of IAM, SCP, and cross-account — none deep enough on
    either sub-topic.
  - D7: hybrid retrieval still front-loads the 8 chunks. Claude
    starts the response with "let me look at IAM cross-account
    access first" — invokes ``search_user_docs(query="IAM
    cross-account role assumption with AssumeRole")`` — gets back
    the precise chunks on AssumeRole. Continues with "now the SCP
    restrictions..." — invokes ``search_user_docs(query="Service
    Control Policy effects on cross-account role assumption")`` —
    gets the precise SCP chunks. Final answer cites both with
    specifics from the actual docs.

The tool is the difference between "Claude reasons over a mediocre
context window" and "Claude steers retrieval like a senior engineer
walking through their own notes." User cost: ~2 extra Bedrock
round-trips (~400 ms each), capped at 3 rounds. Quality > cost.

Schema
======

The tool definition follows Anthropic's Bedrock tool_use protocol —
JSON-schema input + free-text description. The description is
deliberately verbose: Claude tunes "should I call this tool now?"
on the description text, so under-describing it leads to either
zero invocations (Claude doesn't know what it's for) or
indiscriminate invocations (Claude treats it as a generic search).

Closing the loop
================

The executor (``execute_search_user_docs``) reuses the existing
hybrid RAG path. When it fails (Cohere outage, no chunks found,
RAG service error), it returns an ``is_error=True`` tool_result —
NEVER raises. The model is trained to handle is_error=True
gracefully ("the search failed, let me work with what I have");
raising would terminate the stream and waste the rest of the
tokens Claude was about to generate.
"""

from __future__ import annotations

from typing import TypedDict

from hearqa_ai.logging_config import get_logger
from hearqa_ai.rag.service import RAG_MIN_SCORE, search_chunks
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.shared.quality_events import FailureType, emit_failure

log = get_logger(__name__)


# ---------- Tool schema (sent to Claude) ----------------------------------


SEARCH_USER_DOCS_TOOL_NAME = "search_user_docs"


SEARCH_USER_DOCS_TOOL: dict[str, object] = {
    "name": SEARCH_USER_DOCS_TOOL_NAME,
    "description": (
        "Search the user's uploaded study materials (course notes, "
        "textbooks, slides, PDFs, past exams, transcripts) for "
        "passages relevant to a specific query. Use this tool when you "
        "need to look up a specific concept, term, formula, regulation, "
        "or quote that the pre-loaded reference context doesn't already "
        "fully cover, OR when the user's question touches on multiple "
        "sub-topics and you want to retrieve focused passages on each "
        "in turn rather than reason over the broad pre-loaded context.\n\n"
        "Each call returns up to 8 of the most relevant chunks across "
        "the user's selected documents, ranked by a hybrid lexical + "
        "semantic + multilingual neural reranker.\n\n"
        "When to call:\n"
        "  - You need a precise definition / formula / regulation the "
        "    pre-loaded context lacks.\n"
        "  - The question has multiple distinct sub-topics; retrieve "
        "    each separately for sharper focus.\n"
        "  - You want to verify a specific claim against the user's "
        "    actual source material.\n"
        "  - You've already drafted part of the answer and realised you "
        "    need a different sub-section of the same document.\n\n"
        "When NOT to call:\n"
        "  - The pre-loaded reference context already fully covers the "
        "    question.\n"
        "  - The question is conversational / personal / outside the "
        "    document scope (e.g. 'how should I feel about this exam?').\n"
        "  - You've already called this tool 3 times in this turn — "
        "    each additional call adds latency the user feels.\n\n"
        "Query phrasing:\n"
        "  Phrase the query as you'd phrase a search query, not as a "
        "    conversational question. Include the specific term / "
        "    concept / quote you're searching for. Examples:\n"
        "  GOOD: 'AssumeRole cross-account trust policy syntax'\n"
        "  GOOD: 'big-O complexity of quicksort worst case'\n"
        "  BAD:  'can you explain how cross-account access works'\n"
        "  BAD:  'I'd like to know about sorting algorithms'"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "The search query. Phrase as a focused search "
                    "phrase including the specific term / concept / "
                    "quote you want to find."
                ),
            },
        },
        "required": ["query"],
    },
}


# ---------- Tool executor (run server-side, results fed back to Claude) ----


class ToolResultChunk(TypedDict):
    """One retrieved chunk in the tool-result envelope sent back to Claude."""

    doc_id: str
    content: str
    score: float


class ToolResult(TypedDict):
    """Wire envelope for one tool_use result we return to Claude.

    On success, ``chunks`` is the list of retrieved chunks (possibly
    empty if nothing matched). On failure, ``error`` carries a human-
    readable string AND ``is_error`` flags the tool_result so Claude
    knows to handle the failure gracefully rather than re-quoting it
    as authoritative text.
    """

    chunks: list[ToolResultChunk]
    is_error: bool
    error: str | None


# Plan-mandated cap. Each tool round adds ~300-500 ms of latency on
# the user's perceived wait. Cap at 3 to keep total worst-case at
# ~1.5 s of added latency before the final answer starts streaming.
MAX_TOOL_USE_ROUNDS = 3

# Per-call retrieval cap. The hybrid path returns ranked chunks; we
# trim to this many before sending back to Claude. Higher = more
# context per call (better recall) but more output-token cost on the
# next Claude turn (it tries to cite all of them).
TOOL_USE_RESULT_TOP_K = 8


async def execute_search_user_docs(
    *,
    user_id: str,
    doc_ids: list[str],
    raw_input: dict[str, object],
) -> ToolResult:
    """Execute one ``search_user_docs`` invocation from Claude.

    ``raw_input`` is the JSON Claude streamed in the tool_use block.
    The shape is validated against the tool schema before this
    function runs (parsing happens in the streaming layer); here we
    pull ``query`` out and call the hybrid-retrieval pipeline.

    Returns an envelope ALWAYS — never raises. RAG failures become
    ``is_error=True`` results that the model handles natively. This
    matters because raising mid-stream terminates the user's response
    and there's no recovery; an is_error result lets Claude pivot
    ("the search failed; let me work with the pre-loaded context").
    """
    query = ""
    if isinstance(raw_input, dict):
        q = raw_input.get("query")
        if isinstance(q, str):
            query = q.strip()
    if not query:
        return {
            "chunks": [],
            "is_error": True,
            "error": "search_user_docs called without a query",
        }

    try:
        result = await search_chunks(
            user_id=user_id,
            query=query,
            doc_ids=doc_ids,
            top_k=TOOL_USE_RESULT_TOP_K,
            min_score=RAG_MIN_SCORE,
            rerank=True,
        )
    except UpstreamUnavailable as exc:
        # Cohere reranker unavailable. Retry vector-only — same fall-
        # back as the upfront RAG path. If THAT also fails we surface
        # is_error to Claude and let it pivot.
        log.warning(
            "tool_use_rag_rerank_unavailable_retrying_vector_only",
            query_chars=len(query),
            exc_info=True,
        )
        try:
            result = await search_chunks(
                user_id=user_id,
                query=query,
                doc_ids=doc_ids,
                top_k=TOOL_USE_RESULT_TOP_K,
                min_score=RAG_MIN_SCORE,
                rerank=False,
            )
        except Exception as inner_exc:
            log.warning(
                "tool_use_rag_vector_also_failed",
                query_chars=len(query),
                exc_info=True,
            )
            emit_failure(
                failure_type=FailureType.RAG_BOTH_PATHS_FAILED,
                endpoint="/v1/live-ai/stream",
                correlation_id=None,
                detail=f"tool_use: {type(inner_exc).__name__}",
            )
            return {
                "chunks": [],
                "is_error": True,
                "error": (
                    f"search failed: {type(inner_exc).__name__}; "
                    f"reranker also unavailable: {exc.error_code}"
                ),
            }
    except Exception as exc:
        log.warning(
            "tool_use_rag_unexpected_error",
            query_chars=len(query),
            exc_info=True,
        )
        emit_failure(
            failure_type=FailureType.RAG_BOTH_PATHS_FAILED,
            endpoint="/v1/live-ai/stream",
            correlation_id=None,
            detail=f"tool_use unexpected: {type(exc).__name__}",
        )
        return {
            "chunks": [],
            "is_error": True,
            "error": f"search failed: {type(exc).__name__}",
        }

    raw_chunks = result.get("chunks", [])
    assert isinstance(raw_chunks, list)

    chunks: list[ToolResultChunk] = []
    for c in raw_chunks:
        if not isinstance(c, dict):
            continue
        doc_id = c.get("doc_id")
        content = c.get("content")
        score = c.get("score", 0.0)
        if not isinstance(doc_id, str) or not isinstance(content, str):
            continue
        chunks.append(
            {
                "doc_id": doc_id,
                "content": content,
                "score": float(score) if isinstance(score, (int, float)) else 0.0,
            }
        )

    log.info(
        "tool_use_search_user_docs_complete",
        query_chars=len(query),
        results=len(chunks),
        doc_ids=len(doc_ids),
    )
    return {
        "chunks": chunks,
        "is_error": False,
        "error": None,
    }


__all__ = [
    "MAX_TOOL_USE_ROUNDS",
    "SEARCH_USER_DOCS_TOOL",
    "SEARCH_USER_DOCS_TOOL_NAME",
    "TOOL_USE_RESULT_TOP_K",
    "ToolResult",
    "ToolResultChunk",
    "execute_search_user_docs",
]
