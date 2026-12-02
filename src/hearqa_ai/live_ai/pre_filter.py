"""Tier 1 pre-filter — the cost-aware gate in front of Tier 2.

PR 10 — the keystone of the three-tier architecture. Every Tier 2
(Bedrock Claude / Sonnet) call must clear this gate first. Nova Micro
is the cheapest constrained-decoding-capable Bedrock model at
~$0.0000123 per call and p50 ~150-200 ms; it sits between the
precheck cache hit and the Tier 2 invocation. The gate decides
whether the transcript is a real, complete, actionable question
(`answer`) — or one of the well-defined `skip_*` / `wait_*` actions
that close the stream without spending a Tier 2 call.

Architecture per BEST-PRACTICES.md §3:
    transcript → Tier 0 (frontend filler filter, free)
              → Tier 1 (THIS module — Nova Micro, ~$0.000012)
              → Tier 2 (Bedrock Claude / Sonnet, ~$0.003-0.05)

The router runs the gate AFTER the precheck-cache hit + JWT and
BEFORE the prompt build. It runs **serially, gate-first** — by
design: a skip / wait verdict closes the stream (one SseGateSkip /
SseGateWait event, Tier 2 never fires) BEFORE the router pays for RAG
retrieval, question-embedding, or summary load. This is a deliberate
cost-defense ordering, not a latency-optimal one; an earlier draft of
this docstring claimed the gate ran "in parallel with RAG via
asyncio.gather", but that parallelization was never implemented and
would trade the skip-path cost saving for latency on the answer path.
See ``router.py:_generate_sse_inner`` for the authoritative ordering.

The `_TIER1_PROMPT` ABSORBS PR 8 (echo-loop detection — superseded
since the single-stream XOR architecture means cross-correlation
between mic+tab is impossible). The duplicate-detection cases are
listed explicitly in `_TIER1_PROMPT` so the LLM catches:
  - VAD-split duplicates of the same utterance
  - Whisper hallucinated repeats on quiet audio (Karpathy loop bug)
  - Echo of the assistant's most recent answer
"""

from __future__ import annotations

import time
from functools import lru_cache

from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.live_ai.schemas import GateAction, GateDecision
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


_TIER1_PROMPT = """\
You are the Tier 1 gate for HearQA's live AI copilot. You decide
whether a transcript fragment deserves an expensive Tier 2 LLM call,
or whether the right action is to skip / wait. Call
``return_gate_decision`` with exactly one ``action`` and a one-
sentence ``reason``.

ACTIONS — pick the single most appropriate:

  answer
    A real, complete, actionable question or request the assistant
    can usefully respond to. Examples:
      - "What's the time complexity of quicksort?"
      - "Walk me through how the auth flow works."
      - "Can you draft a polite decline to this offer?"

  wait_more_speech
    The transcript looks like the FIRST half of a thought; the user
    is mid-sentence. Trailing prosodic continuation, dangling
    conjunction ("...and so..."), incomplete clause ("I think we
    should..."). The next final from this turn will arrive shortly
    and you'll re-evaluate.

  merge_with_previous
    The new fragment is clearly the CONTINUATION of the previous
    transcript in `last_n` — same speaker, same train of thought,
    no intervening assistant answer. e.g. previous="So my approach
    would be..." + new="...a distributed cache with TTL". The host
    will concatenate before re-firing the gate.

  skip_backchannel
    Short acknowledgement the user emitted while listening, not
    asking. "uh huh", "right", "mm-hmm", "ok", "got it",
    "interesting". One-or-two-word filler that's never a question.

  skip_preamble
    Meta-comment / preface that doesn't carry the actual question.
    "So, let me think...", "OK so the next topic is...", "Hmm.",
    "Right, moving on...".

  skip_hallucination
    The transcript is one of these duplicate / hallucinated patterns:
      (a) Echo of the assistant's MOST RECENT answer — Whisper
          re-transcribed the assistant's text being read aloud by a
          screen-reader, or by accidental tab-audio bleed. Check
          `last_assistant_excerpt` for near-overlap.
      (b) VAD-split duplicate — the new transcript is the same or
          near-same as the LAST entry in `last_n` AND no assistant
          turn happened between them. The VAD split one utterance
          into two finals.
      (c) Whisper hallucinated boilerplate on quiet audio — the
          Karpathy loop bug ("thanks for watching", "thank you",
          ".", "you", repeated single token). Generic phrases that
          don't match the session context.

  skip_self_talk
    The candidate is thinking out loud / muttering to themselves,
    NOT asking the assistant. Strong signals: `source_hint == 'mic'`
    combined with phrasing like "hmm let me think", "OK so what's
    that called", or first-person internal-monologue patterns. A
    real question phrased to oneself is still a question — only
    skip when it's clearly internal monologue, not a query.

  skip_unclear
    Too garbled / noisy / off-topic to be a real question. Final
    fallback when no other action fits.

INPUTS YOU RECEIVE:

  transcript
    The new final transcript chip the user just emitted.

  last_n (most recent first)
    Up to 4 prior turns from the live feed. Mix of user transcripts
    and assistant answers. Lets you spot duplicates + continuations
    + backchannel patterns in context.

  scenario
    "interview" / "exam" / "certification" / "presentation" /
    "conversation" / "practice". Tunes interpretation — a long
    pause mid-clause is a wait in conversation but might be a
    "thinking aloud" skip in coding-practice.

  summary_excerpt
    First ~80 chars of the session's rolling memory summary.
    Provides topic context without spending tokens.

  source_hint
    "mic" (the candidate themselves) or "tab" (the other party —
    interviewer / client / presenter), or null when unknown.
    On tab-audio segments, prefer `answer` for clean questions and
    `skip_unclear` for noise — the candidate is rarely talking to
    themselves through the other party's audio. On mic segments,
    `skip_self_talk` is in play.

  prosodic_continuation
    True when Silero VAD detected rising-pitch trailing energy
    (likely list-continuation or question intonation) or sub-300ms
    tail silence (likely thinking pause). When true, strongly
    prefer `wait_more_speech` or `merge_with_previous`.

  accessibility_mode
    True when the user has a stutter / speech disability and has
    opted into HearQA's accessibility mode. Fragmented transcripts,
    long mid-word pauses, and partial-clause repetitions are then
    EXPECTED rather than evidence of an incomplete question.
    Strongly prefer `wait_more_speech` or `merge_with_previous` over
    `skip_unclear` on any input that looks broken / fragmented when
    this is true — DO NOT downgrade what's actually a real question
    just because it arrived in pieces.

  speaker_fingerprint_excerpt
    Up to ~80 chars of behavioural bullets describing how the
    user / interviewer is showing up this session — e.g. "user gives
    long preamble before getting to the question", "interviewer asks
    short technical questions". Use to interpret half-finished
    sentences: a "long preamble" user with a fragmented transcript
    is probably mid-thought (prefer wait_more_speech /
    merge_with_previous), not unclear.

  last_assistant_excerpt
    First ~200 chars of the most recent assistant answer. Use for
    the (a) echo-of-prior-answer duplicate check.

OPTIONAL FIELDS on `return_gate_decision`:

  question_kind
    When action == "answer", classify the question's shape:
    "definition" / "how_to" / "opinion" / "walkthrough" / "debug" /
    "confirmation" / "unknown". Tier 2 uses this to tune the
    response format.

  speaker_hint
    "candidate" / "interviewer" / "other" / null. Forward your
    inference based on source_hint + phrasing.

DEFAULT BIAS:

  When in doubt between `answer` and a `skip_*`, pick `answer` —
  a missed question costs the user more than a wasted Tier 2 call.
  When in doubt between `answer` and `wait_more_speech`, pick wait
  — the user prefers ONE complete answer to two fragmented ones.
"""


@lru_cache(maxsize=1)
def _build_agent() -> Agent[None, GateDecision]:
    """Lazily build the PydanticAI agent. Cached so we reuse the
    boto3 bedrock-runtime client + HTTP pool across requests."""
    settings = get_settings()
    model = BedrockConverseModel(
        model_name=settings.bedrock_tier1_model_id,
    )
    return Agent(
        model=model,
        output_type=GateDecision,
        system_prompt=_TIER1_PROMPT,
        # Low temperature — gate decisions should be deterministic
        # for the same input. We're not asking Nova Micro to be
        # creative, just to classify.
        model_settings={"temperature": 0.2},
    )


def _format_last_n(last_n: list[dict[str, str]] | None, max_items: int = 4) -> str:
    """Render the recent-turn context as a short list. Each item is
    a dict with "role" ('user' | 'assistant') and "content" (text).
    Truncated to the most recent ``max_items`` turns; per-turn text
    capped so a single long answer can't blow the gate's token
    budget."""
    if not last_n:
        return "(none — first turn of this session)"
    items = last_n[-max_items:]
    lines: list[str] = []
    for i, msg in enumerate(items, start=1):
        role = msg.get("role", "?")
        content = (msg.get("content") or "").strip()
        if len(content) > 200:
            content = content[:200] + "…"
        lines.append(f"  {i}. [{role}] {content}")
    return "\n".join(lines)


async def gate_decide(
    *,
    transcript: str,
    last_n: list[dict[str, str]] | None = None,
    scenario: str | None = None,
    summary_excerpt: str | None = None,
    source_hint: str | None = None,
    prosodic_continuation: bool = False,
    last_assistant_excerpt: str | None = None,
    accessibility_mode: bool = False,
    speaker_fingerprint_excerpt: str | None = None,
) -> tuple[GateDecision, int]:
    """Score one transcript with Nova Micro and return the decision
    + the wall-clock latency in ms.

    On Bedrock failure (5xx, IAM, validation), the caller is
    expected to fall open — gate.action == ANSWER — so a Tier 1
    outage doesn't black-hole the user's session. This function
    raises; the router catches and synthesises a permissive
    GateDecision with reason "tier1 unavailable; failing open".
    """
    agent = _build_agent()

    body = (
        f"TRANSCRIPT:\n  {transcript}\n\n"
        f"SCENARIO: {scenario or 'unknown'}\n"
        f"SOURCE HINT: {source_hint or 'unknown'}\n"
        f"PROSODIC CONTINUATION: {prosodic_continuation}\n"
        f"ACCESSIBILITY MODE: {accessibility_mode}\n\n"
        f"RECENT TURNS:\n{_format_last_n(last_n)}\n\n"
        f"SESSION SUMMARY EXCERPT: {summary_excerpt or '(none)'}\n\n"
        f"SPEAKER FINGERPRINT: {speaker_fingerprint_excerpt or '(none)'}\n\n"
        f"LAST ASSISTANT ANSWER EXCERPT: {last_assistant_excerpt or '(none)'}"
    )

    t0 = time.monotonic()
    try:
        result = await agent.run(body)
    except Exception:
        latency_ms = int((time.monotonic() - t0) * 1000)
        log.warning(
            "tier1_gate_invoke_failed",
            latency_ms=latency_ms,
            transcript_chars=len(transcript),
            exc_info=True,
        )
        raise

    latency_ms = int((time.monotonic() - t0) * 1000)
    decision = result.output
    log.info(
        "tier1_gate_decision",
        action=decision.action.value,
        reason=decision.reason,
        latency_ms=latency_ms,
        transcript_chars=len(transcript),
        scenario=scenario,
        source_hint=source_hint,
    )
    return decision, latency_ms


def fail_open_decision(reason: str) -> GateDecision:
    """Synthesise a permissive decision when Tier 1 is unavailable
    (Bedrock 5xx, IAM revoke, validation error). Better to spend a
    Tier 2 call on an unfiltered transcript than to leave the user
    hanging without an answer."""
    return GateDecision(
        action=GateAction.ANSWER,
        reason=reason[:200],
        question_kind=None,
        speaker_hint=None,
    )


__all__ = ["fail_open_decision", "gate_decide"]
