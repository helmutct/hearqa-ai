"""Bedrock Titan Embed Text v2 wrapper.

Why Titan Embed v2 (vs alternatives)
====================================

The plan locked in ``amazon.titan-embed-text-v2:0``:
  - **Already inside our Bedrock IAM scope** — no new vendor
    credentials, no separate observability pane. Cost rolls into the
    same monthly Bedrock bill.
  - **Multilingual** — HearQA serves 8 locales. Titan v2 is one of
    the few Bedrock-hosted embedding models with first-class non-
    English support; this matters for B7 (semantic re-ranking of
    JA/PT/ES/KO/HI/FR/DE history) and B5 (cross-lingual topic
    similarity).
  - **Configurable dimensionality** (256 / 512 / 1024) — lets future
    storage layers trade recall for cost without a model swap.

Why raw aioboto3 (vs PydanticAI)
================================

PydanticAI's value is structured-output enforcement via tool_use. The
embedding endpoint has no JSON schema for the model to violate — the
output IS the vector. Raw aioboto3 ``invoke_model`` against the
Titan endpoint is the lowest-overhead path and matches the live-AI
streaming layer's discipline of "use PydanticAI for tool_use,
aioboto3 for everything else".

Latency
=======

~25-60 ms p50 on a warm container for a single ≤500-token text.
Batches scale near-linearly — a 32-item batch is ~250-700 ms total.
Acceptable for the foreground per-message-insert path; B5 / B7
queries that need an embedding on the hot path are paid this latency
once per user turn.
"""

from __future__ import annotations

import asyncio
import json

import aioboto3

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable

log = get_logger(__name__)


# Pinned via settings; the IAM policy (C4 + D6) gates which models
# the Lambda role can invoke. Production:
#   amazon.titan-embed-text-v2:0
def _model_id() -> str:
    return get_settings().bedrock_embed_model_id


def _session() -> aioboto3.Session:
    return aioboto3.Session(region_name=get_settings().aws_region)


# Shared, long-lived bedrock-runtime client. Creating a client per invoke_model call
# (the old `async with _session().client(...)`) re-ran credential resolution + TLS every
# time — far more than the ~25-60ms invoke itself, and it serialized enrichment /
# semantic-search / taste embeds. One client per container/event-loop, reused, healed if
# the loop it bound to is dead. Mirrors shared/dynamodb.py's resource reuse.
_br_ctx = None
_br_client = None
_br_loop: asyncio.AbstractEventLoop | None = None
_br_lock = asyncio.Lock()


async def _client():
    global _br_ctx, _br_client, _br_loop
    loop = asyncio.get_running_loop()
    if _br_client is not None and _br_loop is loop:
        return _br_client
    async with _br_lock:
        if _br_client is not None and _br_loop is loop:
            return _br_client
        _br_ctx = _session().client("bedrock-runtime")
        _br_client = await _br_ctx.__aenter__()
        _br_loop = loop
    return _br_client


def _build_payload(text: str, dimensions: int, normalize: bool) -> bytes:
    """Titan Embed v2 native request body shape."""
    return json.dumps(
        {
            "inputText": text,
            "dimensions": dimensions,
            "normalize": normalize,
        },
    ).encode("utf-8")


async def _embed_single(
    text: str, *, dimensions: int, normalize: bool,
) -> tuple[list[float], int]:
    """One Bedrock invoke_model call. Returns (vector, input_token_count)."""
    body = _build_payload(text, dimensions, normalize)
    try:
        client = await _client()
        response = await client.invoke_model(
            modelId=_model_id(),
            body=body,
            contentType="application/json",
            accept="application/json",
        )
        raw_body = await response["body"].read()
    except Exception as exc:
        log.exception("titan_embed_invoke_failed", model_id=_model_id())
        raise UpstreamUnavailable(
            f"Titan embed call failed: {type(exc).__name__}",
        ) from exc

    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        log.error("titan_embed_unparseable_body", chunk_len=len(raw_body))
        raise UpstreamUnavailable("Titan embed returned unparseable JSON") from exc

    vector = parsed.get("embedding")
    if not isinstance(vector, list) or not vector:
        log.error("titan_embed_missing_vector", model_id=_model_id())
        raise UpstreamUnavailable("Titan embed returned empty vector")
    token_count = int(parsed.get("inputTextTokenCount", 0) or 0)
    return [float(x) for x in vector], token_count


async def embed_one(
    text: str, *, dimensions: int = 1024, normalize: bool = True,
) -> tuple[list[float], int]:
    """Embed a single text. Returns (vector, input_token_count)."""
    return await _embed_single(text, dimensions=dimensions, normalize=normalize)


async def embed_batch(
    texts: list[str], *, dimensions: int = 1024, normalize: bool = True,
) -> tuple[list[list[float]], int]:
    """Embed a batch of texts concurrently. Bedrock's Titan endpoint
    accepts one text per request; we parallelise via ``asyncio.gather``
    instead of looping serially so a 32-item batch finishes in
    roughly the same wall-clock time as a single call (modulo
    throttling, which our 32-item cap stays well below).

    Returns (vectors, total_input_token_count). Order matches input.
    """
    if not texts:
        return [], 0

    results = await asyncio.gather(
        *(
            _embed_single(t, dimensions=dimensions, normalize=normalize)
            for t in texts
        ),
        return_exceptions=False,
    )
    vectors = [r[0] for r in results]
    tokens = sum(r[1] for r in results)
    log.info(
        "titan_embed_batch_complete",
        batch_size=len(texts),
        dimensions=dimensions,
        total_input_tokens=tokens,
    )
    return vectors, tokens


__all__ = ["embed_batch", "embed_one"]
