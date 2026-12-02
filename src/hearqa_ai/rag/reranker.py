"""Cohere multilingual reranker for D4.

Why Cohere (vs other rerankers)
================================

  - **Multilingual quality**: HearQA serves 8 locales. Cohere's
    multilingual rerank models (v3.5 and forward) are trained on
    100+ languages and consistently outperform single-language
    rerankers (and most embedding-only ranking) on the BEIR
    multilingual benchmarks.
  - **Production maturity**: Cohere has been shipping rerank as a
    product since 2023; the model + API has stabilised.
  - **Cost**: ~$1 per 1000 calls. At a maintenance-gate scale of 3
    users × 30 queries/session × 1 session/day = ~$0.09/month.
    Scales to ~$3/month at 1000 sessions/day.

Why direct API (vs Bedrock-hosted Cohere)
==========================================

Bedrock exposes rerank via `bedrock-agent-runtime` Retrieve+Rerank
which expects an associated Knowledge Base — heavier than we need
for a single rerank call. Direct Cohere API is one HTTP POST against
``/v2/rerank``: model + query + docs in, results out. Vendor lock-in
is moot for rerank (the input/output shape is portable across
providers).

Fail-loud, not fail-soft
========================

When the Cohere API key is empty or the call errors, the reranker
raises ``UpstreamUnavailable`` rather than silently degrading. The
caller decides what to do — for the hybrid retrieval path, we
surface a clean 503 because the reranker IS the quality bar of D4.
The B5 lesson: silent cross-model fallback creates accuracy drift
that's invisible at the time and impossible to debug later.
"""

from __future__ import annotations

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable

log = get_logger(__name__)


# Reasonable per-call timeout. Cohere's p99 on a 100-doc rerank is
# ~500ms; 10s gives generous slack without burning the calling
# request budget on a single hung upstream.
_RERANK_TIMEOUT_SECONDS = 10.0


async def rerank(
    *,
    query: str,
    documents: list[str],
    top_n: int,
) -> list[tuple[int, float]]:
    """Rerank ``documents`` against ``query`` via Cohere.

    Returns at most ``top_n`` (index, relevance_score) tuples in
    descending score order. The ``index`` references the input
    ``documents`` list so the caller can map back to the original
    chunk objects.

    Raises ``UpstreamUnavailable`` when the Cohere API key is empty,
    the call errors, or the response is malformed. The hybrid
    orchestrator catches this and propagates as a structured 503.
    """
    if not documents:
        return []
    if not query.strip():
        return []

    settings = get_settings()
    api_key = settings.cohere_api_key
    if not api_key:
        raise UpstreamUnavailable(
            "Cohere API key is not configured — reranker unavailable",
        )

    base_url = settings.cohere_api_base_url.rstrip("/")
    url = f"{base_url}/v2/rerank"

    body = {
        "model": settings.cohere_rerank_model_id,
        "query": query,
        "documents": documents,
        "top_n": min(top_n, len(documents)),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=_RERANK_TIMEOUT_SECONDS) as client:
            response = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        log.exception("cohere_rerank_http_error")
        raise UpstreamUnavailable(
            f"Cohere rerank HTTP error: {type(exc).__name__}",
        ) from exc

    if response.status_code != 200:
        log.error(
            "cohere_rerank_non_2xx",
            status=response.status_code,
            body_preview=response.text[:200],
        )
        raise UpstreamUnavailable(
            f"Cohere rerank returned {response.status_code}",
        )

    try:
        payload = response.json()
    except ValueError as exc:
        log.exception("cohere_rerank_unparseable_body")
        raise UpstreamUnavailable(
            "Cohere rerank returned unparseable JSON",
        ) from exc

    results = payload.get("results") or []
    out: list[tuple[int, float]] = []
    for item in results:
        try:
            idx = int(item["index"])
            score = float(item["relevance_score"])
        except (KeyError, TypeError, ValueError):
            log.warning("cohere_rerank_malformed_result", item=item)
            continue
        out.append((idx, score))

    log.info(
        "cohere_rerank_complete",
        input_docs=len(documents),
        returned=len(out),
        model_id=settings.cohere_rerank_model_id,
    )
    return out


__all__ = ["rerank"]
