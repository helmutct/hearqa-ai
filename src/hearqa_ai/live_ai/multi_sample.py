"""D1 — multi-sample self-consistency for high-stakes templates.

Why
===

Certification, exam, and high-stakes practice questions (coding +
exam sub-types) are the calls where the user is most accuracy-
sensitive: they're studying for AWS Solutions Architect, the bar
exam, USMLE, the GRE, a CodeSignal final round. A single Bedrock
sample at temperature=0.3 (the live-AI default) has measurable
non-determinism — for a multiple-choice physics question, you can
get a different answer on consecutive invocations ~5-10% of the
time, and the model's surface-confidence ("the answer is B") gives
no signal to the user that it's uncertain.

D1 trades streaming UX (~3-5 seconds of perceived wait) for
measurably higher correctness on these calls. The plan-mandated
trade: "Quality > cost; quality > streaming feel on the questions
where accuracy actually matters."

Algorithm
=========

1. Fire 3 parallel Bedrock invocations at temperature=0.4 (slightly
   higher than single-sample default to encourage genuine diversity,
   not just stochastic-noise variants).
2. Accumulate each sample to its complete text (no streaming to the
   user — we wait for all three).
3. Embed each completed response with Titan v2.
4. Compute the centroid of the three embeddings.
5. Pick the response closest (by cosine) to the centroid — this is
   the "most central" answer, the one that best represents the
   consensus of the three samples.
6. Compute mean pairwise cosine similarity across the three
   embeddings. This is the confidence — 1.0 means all three samples
   gave essentially the same answer (high agreement, treat the
   answer as reliable); ~0.5 means they diverged (low agreement,
   treat the answer as a best-guess and seek a second source).

Why centroid-pick + pairwise confidence (NOT a judge LLM call)
==============================================================

The plan said "majority-vote on the structured answer field" — for
free-form responses there's no clean majority. Two real options:

  - **Centroid-pick** (this implementation): embed each, pick the
    one closest to the centroid. Deterministic, fast (~150ms for the
    embed batch), no extra Bedrock invocation.
  - **Judge LLM call**: fire a 4th Bedrock call asking the model to
    pick the best of 3. Interpretable but adds latency + cost + a
    fourth source of non-determinism (the judge is also a model and
    can disagree with itself).

Centroid-pick won because: it's deterministic for a given set of
samples (you can audit the decision post-hoc); it directly measures
"which response best agrees with the others"; and it avoids
stacking another stochastic Bedrock call on top of the existing
three. The pairwise-similarity confidence is independent of the
pick — even if the centroid-picked response is wrong, the
confidence score tells the user "the three samples disagreed,
treat this carefully."

When D1 fires
=============

Per the plan: ``template ∈ {certification, exam}`` OR
``(template == practice AND sub_type ∈ {coding, exam})``.

These are the user surfaces where:
  - The user is studying for a high-stakes test.
  - The "right answer" matters more than the "fast answer."
  - The user is willing to wait for higher accuracy.

Cost
====

Per D1 call:
  - 3 parallel Bedrock invocations (the original would have been 1).
  - 1 batch embed (3 texts, ~3 × 100-500 tokens = ~1500 input
    tokens, ~$0.00003).

At full prod (100 sessions/day × 10 calls/session, 30% cert+exam
share, of which D1 fires on all = 300 D1 calls/day = 900 extra
Bedrock calls/day): ~$30/day = ~$900/mo at worst case. The user
explicitly mandated quality over cost; the cert/exam fraction is
exactly where the accuracy lift matters most.

UX trade-off
============

Streaming becomes a single non-streaming emit on the D1 path.
Perceived latency goes from "tokens flowing immediately, full
answer in ~5s" to "nothing for ~5-7s, then answer appears at once."
This is the right trade for cert/exam — users are studying, not
chatting. The frontend can show a "consulting multiple
perspectives..." indicator (UI work, not in this commit).

The non-D1 templates (interview, presentation, conversation,
practice/mock_interview, practice/free_study) keep the streaming
path.

Failure mode
============

When any of the 3 samples fails (Bedrock 5xx, timeout, etc.), the
remaining successful samples are used. If 2+ succeed we proceed
with whatever we got. If only 1 succeeds we still serve it but
emit confidence=null (we can't compute pairwise similarity with
one sample). If all 3 fail, the call surfaces as UpstreamUnavailable.

When the embed call fails, we still serve the chosen response —
fall back to picking the longest of the 3 (a weak proxy for "most
complete") and emit confidence=null. Better to ship a degraded
answer than to fail the whole D1 call on an embed outage.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

from hearqa_ai.embed.agent import embed_batch
from hearqa_ai.embed.schemas import DEFAULT_DIMENSIONS
from hearqa_ai.live_ai.bedrock_stream import stream_claude_response
from hearqa_ai.live_ai.schemas import (
    LiveAiRequest,
    PracticeSubType,
    TemplateType,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.shared.quality_events import FailureType, emit_failure

if TYPE_CHECKING:
    from hearqa_ai.live_ai.prompt_builder import ClaudeMessage


class _SampleAccumulator(TypedDict):
    """Internal shape for one accumulated sample. Typed so the
    sum/int() loop in run_multi_sample type-checks without casts."""

    text: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    stop_reason: str

log = get_logger(__name__)


# ---- Configuration --------------------------------------------------------


# Number of parallel samples to fire. The plan said 3; that's the
# sweet spot where pairwise confidence is meaningful (3 pairs vs 1
# pair for n=2) without runaway cost (n=4 is +33% cost for marginal
# confidence-resolution gain).
MULTI_SAMPLE_COUNT = 3

# Diversity-encouraging temperature. Higher than the single-sample
# 0.3 default; lower than 0.7 (which produces too much spurious
# variation on factual questions).
MULTI_SAMPLE_TEMPERATURE = 0.4

# Templates that ALWAYS fire D1 regardless of sub-type. Cert + exam
# are the highest-accuracy-sensitive user surfaces.
_FORCE_D1_TEMPLATES: frozenset[TemplateType] = frozenset(
    {TemplateType.CERTIFICATION, TemplateType.EXAM}
)

# Practice sub-types that fire D1. Coding (right/wrong answer to a
# challenge) and exam (right answer to a multi-choice or
# short-answer) are the practice variants where accuracy matters.
_D1_PRACTICE_SUB_TYPES: frozenset[PracticeSubType] = frozenset(
    {PracticeSubType.CODING, PracticeSubType.EXAM}
)


# ---- Decision -------------------------------------------------------------


def should_use_multi_sample(req: LiveAiRequest) -> bool:
    """True iff this request goes down the multi-sample path.

    Rules (in priority order):
      1. template ∈ {certification, exam} → True.
      2. template == practice AND sub_type ∈ {coding, exam} → True.
      3. Everything else → False (streaming path).
    """
    if req.template in _FORCE_D1_TEMPLATES:
        return True
    return (
        req.template == TemplateType.PRACTICE
        and req.practice_sub_type in _D1_PRACTICE_SUB_TYPES
    )


# ---- Result envelope ------------------------------------------------------


@dataclass(frozen=True)
class MultiSampleResult:
    """Output of the multi-sample run.

    ``chosen_text`` is the centroid-picked response (or the longest
    when embed failed). ``confidence`` is mean pairwise cosine
    similarity of the response embeddings, in [0, 1]. ``confidence``
    is None when fewer than 2 samples succeeded, OR when the embed
    call failed.

    Token-counting matches the streaming path's contract: we sum
    across all successful samples so the user-visible metadata
    reports the COMPLETE cost of the multi-sample turn.
    """

    chosen_text: str
    confidence: float | None
    sample_count_attempted: int
    sample_count_succeeded: int
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    stop_reason: str


# ---- Embedding helpers ----------------------------------------------------


def _dot(a: list[float], b: list[float]) -> float:
    """Dot product. With Titan v2 normalize=True the vectors are
    L2-unit, so the dot product is the cosine similarity. Defensive
    on dim-mismatch — returns 0 rather than crashing."""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    return sum(a[i] * b[i] for i in range(n))


def _clamp_unit(x: float) -> float:
    if x < 0.0:
        return 0.0
    if x > 1.0:
        return 1.0
    return x


def _mean_pairwise_cosine(vectors: list[list[float]]) -> float:
    """Mean cosine similarity across all unique pairs of vectors.

    For n samples there are n*(n-1)/2 pairs. With n=3 there are 3
    pairs which gives a reasonable confidence estimate while staying
    O(1) cost.
    """
    n = len(vectors)
    if n < 2:
        return 0.0
    pair_sum = 0.0
    pair_count = 0
    for i in range(n):
        for j in range(i + 1, n):
            pair_sum += _clamp_unit(_dot(vectors[i], vectors[j]))
            pair_count += 1
    return pair_sum / pair_count


def _pick_centroid_response(
    vectors: list[list[float]],
    texts: list[str],
) -> int:
    """Return the index of the response closest (by cosine) to the
    centroid of all responses. Centroid is the elementwise mean of
    the L2-unit vectors (re-normalising the centroid isn't necessary
    because cosine is scale-invariant).
    """
    n = len(vectors)
    assert n > 0
    if n == 1:
        return 0
    dim = len(vectors[0])
    centroid = [0.0] * dim
    for v in vectors:
        for i in range(min(dim, len(v))):
            centroid[i] += v[i]
    # No need to divide by n — cosine sim is invariant to scaling.
    best_idx = 0
    best_score = -1.0
    for i, v in enumerate(vectors):
        score = _dot(v, centroid)
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx


# ---- Single-sample accumulator -------------------------------------------


async def _accumulate_sample(
    *,
    system_prompt: str,
    messages: Sequence[ClaudeMessage],
    model_id: str,
    max_tokens: int,
    temperature: float,
) -> _SampleAccumulator:
    """Run one Bedrock call to completion, returning the full text +
    usage stats.

    Unlike the streaming router path, this drains the entire
    generator into memory before returning. No text reaches the
    SSE consumer until all samples finish (this is the D1 trade-off).

    Failure modes raise UpstreamUnavailable; the caller catches and
    discards failed samples.
    """
    full_text_parts: list[str] = []
    input_tokens = 0
    output_tokens = 0
    cache_creation = 0
    cache_read = 0
    stop_reason: str | None = None

    async for event in stream_claude_response(
        system_prompt=system_prompt,
        messages=messages,
        model_id=model_id,
        max_tokens=max_tokens,
        temperature=temperature,
        # The one caller where a prefix cache genuinely pays: multi-sample
        # fires N calls with an IDENTICAL system prompt, back to back, so the
        # write is amortised immediately. The chat path is the opposite shape
        # — 79 of 82 chats are a single turn — which is why the default is off.
        enable_caching=True,
    ):
        kind = event.get("kind")
        if kind == "text":
            full_text_parts.append(str(event.get("text", "")))
        elif kind == "stop":
            in_tok = event.get("input_tokens")
            out_tok = event.get("output_tokens")
            cc = event.get("cache_creation_input_tokens")
            cr = event.get("cache_read_input_tokens")
            sr = event.get("stop_reason")
            if isinstance(in_tok, int):
                input_tokens = in_tok
            if isinstance(out_tok, int):
                output_tokens = out_tok
            if isinstance(cc, int):
                cache_creation = cc
            if isinstance(cr, int):
                cache_read = cr
            if isinstance(sr, str):
                stop_reason = sr

    return _SampleAccumulator(
        text="".join(full_text_parts),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=cache_creation,
        cache_read_input_tokens=cache_read,
        stop_reason=stop_reason or "end_turn",
    )


# ---- Orchestrator --------------------------------------------------------


async def run_multi_sample(
    *,
    system_prompt: str,
    messages: Sequence[ClaudeMessage],
    model_id: str,
    max_tokens: int = 4096,
) -> MultiSampleResult:
    """Fire MULTI_SAMPLE_COUNT parallel Bedrock invocations, embed
    each completed response, pick the centroid-closest response,
    report confidence as mean pairwise cosine similarity.

    Cost: 3x Bedrock invocations + 1x embed batch call. Latency: max
    of the 3 samples (parallel) + embed latency (~150ms) — about
    1.1x a single streaming call's wall time because the 3 fire in
    parallel.

    Raises ``UpstreamUnavailable`` only when ALL samples fail. With
    2/3 or 1/3 success we proceed with the survivors.
    """
    log.info(
        "multi_sample_starting",
        sample_count=MULTI_SAMPLE_COUNT,
        model_id=model_id,
        temperature=MULTI_SAMPLE_TEMPERATURE,
    )

    # Step 1: fire N samples in parallel.
    coros = [
        _accumulate_sample(
            system_prompt=system_prompt,
            messages=messages,
            model_id=model_id,
            max_tokens=max_tokens,
            temperature=MULTI_SAMPLE_TEMPERATURE,
        )
        for _ in range(MULTI_SAMPLE_COUNT)
    ]
    raw_results = await asyncio.gather(*coros, return_exceptions=True)

    samples: list[_SampleAccumulator] = []
    for i, r in enumerate(raw_results):
        if isinstance(r, BaseException):
            log.warning(
                "multi_sample_one_failed",
                sample_index=i,
                error_type=type(r).__name__,
            )
            continue
        samples.append(r)

    succeeded = len(samples)
    if succeeded == 0:
        raise UpstreamUnavailable(
            "All multi-sample Bedrock invocations failed",
        )
    if succeeded < MULTI_SAMPLE_COUNT:
        # Partial — fired N samples, < N succeeded. Bedrock
        # reliability signal; aggregate rate climbing means
        # throughput is squeezed (rate-limit, regional issue, etc.).
        emit_failure(
            failure_type=FailureType.MULTI_SAMPLE_PARTIAL,
            endpoint="/v1/live-ai/stream",
            correlation_id=None,
            detail=f"succeeded={succeeded}/{MULTI_SAMPLE_COUNT}",
        )

    # Step 2: sum tokens across successful samples (the user pays
    # for all of them; the metadata should reflect that).
    total_input = sum(s["input_tokens"] for s in samples)
    total_output = sum(s["output_tokens"] for s in samples)
    total_cache_create = sum(
        s["cache_creation_input_tokens"] for s in samples
    )
    total_cache_read = sum(s["cache_read_input_tokens"] for s in samples)
    final_stop_reason = samples[0]["stop_reason"]  # all should be same

    texts = [s["text"] for s in samples]

    # Step 3: pick the centroid-closest response + compute confidence.
    chosen_text = texts[0]
    confidence: float | None = None
    if succeeded == 1:
        log.info(
            "multi_sample_only_one_succeeded",
            sample_count_attempted=MULTI_SAMPLE_COUNT,
        )
    else:
        try:
            vectors, _embed_tokens = await embed_batch(
                texts,
                dimensions=DEFAULT_DIMENSIONS,
                normalize=True,
            )
            chosen_idx = _pick_centroid_response(vectors, texts)
            chosen_text = texts[chosen_idx]
            confidence = _mean_pairwise_cosine(vectors)
            log.info(
                "multi_sample_picked",
                chosen_idx=chosen_idx,
                sample_count_succeeded=succeeded,
                confidence=round(confidence, 4),
            )
        except Exception:
            log.warning(
                "multi_sample_embed_failed_falling_back_to_longest",
                exc_info=True,
            )
            emit_failure(
                failure_type=FailureType.MULTI_SAMPLE_EMBED_FAILED,
                endpoint="/v1/live-ai/stream",
                correlation_id=None,
                detail="titan embed batch failed",
            )
            # Degraded: pick the longest response as a weak proxy for
            # "most complete." Confidence=None signals the embed
            # failure to the consumer.
            chosen_idx = max(
                range(succeeded), key=lambda i: len(texts[i]),
            )
            chosen_text = texts[chosen_idx]
            confidence = None

    return MultiSampleResult(
        chosen_text=chosen_text,
        confidence=confidence,
        sample_count_attempted=MULTI_SAMPLE_COUNT,
        sample_count_succeeded=succeeded,
        input_tokens=total_input,
        output_tokens=total_output,
        cache_creation_input_tokens=total_cache_create,
        cache_read_input_tokens=total_cache_read,
        stop_reason=final_stop_reason,
    )


__all__ = [
    "MULTI_SAMPLE_COUNT",
    "MULTI_SAMPLE_TEMPERATURE",
    "MultiSampleResult",
    "run_multi_sample",
    "should_use_multi_sample",
]
