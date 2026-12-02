"""D3 — rule-based multi-model routing.

Decides which Bedrock model handles each live-AI call:
  - **Sonnet 4.5** for high-complexity routes where the quality lift
    justifies the ~12× per-token cost premium.
  - **Haiku 4.5** for everything else (the ~95% of calls).

Routing rules (in evaluation order)
====================================

  1. Practice mode == GENERATE_CHALLENGE for the CODING sub-type
     → Sonnet. The model produces the next coding problem; quality
     matters because the user is about to spend 10-30 minutes
     solving it.

  2. Practice mode == EVALUATE_RESPONSE for the CODING sub-type
     → Sonnet. Scoring a code solution needs to catch edge cases,
     complexity issues, and stylistic problems that Haiku misses.

  3. Template == CERTIFICATION AND question shows linguistic
     complexity → Sonnet. Certification questions (AWS / PMP /
     CISSP / CFA) often involve multi-clause reasoning; Sonnet
     handles those reliably, Haiku occasionally truncates the
     trace.

  4. Question contains code blocks (triple-backtick fences) and is
     long (>500 chars) → Sonnet. The user is asking about specific
     code rather than a casual conceptual question.

  5. Everything else → Haiku 4.5.

Linguistic complexity heuristics
================================

Looking for question shape that suggests multi-step reasoning:
  - Contains 'compare', 'contrast', 'explain why', 'trace through',
    'walk through', 'step by step', 'analyse', 'analyze'.
  - Multi-clause structure: ≥ 2 sub-clauses connected by 'and' /
    'or' / 'but' / 'because' / 'while'.
  - Multiple question marks or imperatives.

These are crude regex/substring checks — false positives are
acceptable because routing Haiku-tier work to Sonnet just costs
more, doesn't hurt quality. False negatives (under-routing
genuinely hard questions to Haiku) are the failure mode we tune
against.

Plan-stated principle: the routing decision is rule-based, NOT a
second LLM call. A meta-LLM router would add latency + cost +
stochasticity for a binary decision that rules handle cleanly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from hearqa_ai.config import get_settings
from hearqa_ai.live_ai.schemas import (
    LiveAiRequest,
    PracticeMode,
    PracticeSubType,
    TemplateType,
)

# Linguistic complexity tokens — substrings (case-insensitive) that
# signal multi-step reasoning is likely required. False positives are
# acceptable (over-routing to Sonnet just costs more); the list
# focuses on phrases that strongly imply complexity over phrases that
# might.
_COMPLEXITY_TOKENS = (
    "compare",
    "contrast",
    "explain why",
    "trace through",
    "walk through",
    "walk me through",
    "step by step",
    "step-by-step",
    "step by step,",
    "analyse",
    "analyze",
    "in detail",
    "in depth",
    "deep dive",
)

# Multi-clause connector words. We require >= 2 hits within a single
# question to count as multi-clause, so a single "and" doesn't trigger.
_MULTI_CLAUSE_CONNECTORS = (
    " and ",
    " or ",
    " but ",
    " because ",
    " while ",
    " however ",
    " therefore ",
    " whereas ",
)

# Code-block detection. Triple backtick fences are the strongest
# signal; we also catch the "```language" pattern.
_CODE_BLOCK_RE = re.compile(r"```")

# Question-length thresholds.
_CODE_QUESTION_MIN_CHARS = 500
_VERY_LONG_QUESTION_CHARS = 1500


@dataclass(frozen=True)
class ModelSelection:
    """The router's output. Carries the model_id to invoke and a
    human-readable ``reason`` for observability — the per-call
    structured log line (E1, future) will include this so we can
    audit routing decisions against outcomes."""

    model_id: str
    is_complex: bool
    reason: str


def _has_complexity_tokens(question: str) -> bool:
    lower = question.lower()
    return any(tok in lower for tok in _COMPLEXITY_TOKENS)


def _is_multi_clause(question: str) -> bool:
    """≥ 2 connector hits → multi-clause. Lowercased + padded with
    spaces so 'and' doesn't match 'sand' but DOES match the connector
    sense."""
    padded = " " + question.lower() + " "
    return sum(padded.count(c) for c in _MULTI_CLAUSE_CONNECTORS) >= 2


def _contains_code_block(question: str) -> bool:
    return bool(_CODE_BLOCK_RE.search(question))


def select_model_for(
    question: str,
    *,
    template: TemplateType | None = None,
    practice_sub_type: PracticeSubType | None = None,
    mode: PracticeMode | None = None,
    downgrade: bool = False,
) -> ModelSelection:
    """Request-agnostic D3 routing core — the single source of truth
    shared by the live-AI path (`select_model`), the typed Adi chat
    (`chats/router.py`), and the practice endpoints (`practice/router.py`).

    Pure function — no I/O, no side effects, no model call. Same input
    always produces the same output (modulo config changes between
    invocations). Callers that don't have a template/practice context
    (e.g. a general Adi chat) pass only ``question`` + ``downgrade`` and
    get complexity-based routing (rules 4-5) over Haiku by default.
    """
    settings = get_settings()
    haiku = settings.bedrock_primary_model_id
    sonnet = settings.bedrock_complex_model_id
    question = question or ""

    # Rule 0 — Elastic fair-use. A downgraded (heavy) user is served by the
    # economy model regardless of complexity: the per-tier cost ceiling wins
    # over the quality lift. Graceful degradation, never a hard wall. Decided
    # upstream by Java's AiBudgetGuard.shouldDowngrade and relayed via req.downgrade.
    if downgrade:
        return ModelSelection(
            model_id=settings.bedrock_fallback_model_id,
            is_complex=False,
            reason="downgrade_economy",
        )

    # Rule 1+2 — Coding practice (generate or evaluate). Highest
    # quality lift from Sonnet because the alternative is a wrong
    # problem or wrong evaluation, both of which waste user time.
    if (
        mode in (PracticeMode.GENERATE_CHALLENGE, PracticeMode.EVALUATE_RESPONSE)
        and practice_sub_type == PracticeSubType.CODING
    ):
        return ModelSelection(
            model_id=sonnet,
            is_complex=True,
            reason="practice_coding",
        )

    # Rule 3 — Certification + linguistic complexity. Cert questions
    # (AWS, PMP, CISSP, CFA, medical boards) frequently require multi-
    # step reasoning under specific terminology; Sonnet handles them
    # more reliably.
    if (
        template == TemplateType.CERTIFICATION
        and (_has_complexity_tokens(question) or _is_multi_clause(question))
    ):
        return ModelSelection(
            model_id=sonnet,
            is_complex=True,
            reason="certification_complex",
        )

    # Rule 4 — Code in the question with substantial length. User
    # is debugging / analysing real code, not asking a casual
    # conceptual question.
    if (
        _contains_code_block(question)
        and len(question) >= _CODE_QUESTION_MIN_CHARS
    ):
        return ModelSelection(
            model_id=sonnet,
            is_complex=True,
            reason="code_block_in_long_question",
        )

    # Rule 5 — Very long questions that combine complexity tokens.
    # The threshold is intentionally generous: a thoughtful user
    # who wrote a 1500-char question containing "explain why" or
    # "compare" deserves Sonnet's attention.
    if (
        len(question) >= _VERY_LONG_QUESTION_CHARS
        and _has_complexity_tokens(question)
    ):
        return ModelSelection(
            model_id=sonnet,
            is_complex=True,
            reason="long_complex_question",
        )

    # Default — Haiku 4.5 for the ~95% of conversational, Q&A,
    # transcription-driven, and simple-reasoning calls.
    return ModelSelection(
        model_id=haiku,
        is_complex=False,
        reason="default_haiku",
    )


def select_model(req: LiveAiRequest) -> ModelSelection:
    """Thin adapter over :func:`select_model_for` for the live-AI path."""
    return select_model_for(
        req.question or "",
        template=req.template,
        practice_sub_type=req.practice_sub_type,
        mode=req.mode,
        downgrade=getattr(req, "downgrade", False),
    )


__all__ = ["ModelSelection", "select_model", "select_model_for"]
