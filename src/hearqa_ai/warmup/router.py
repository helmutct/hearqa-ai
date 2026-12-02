"""Warmup endpoint — frontend fires this on session-page mount.

Goal: load every model + open every long-lived client on a cold Lambda
instance BEFORE the user hits a real endpoint. Subsequent real calls land on
a warm container with all heavy state already resident.

This endpoint is intentionally fast-returning (returns 202 immediately) and
idempotent — calling it 10 times from the same browser tab during page load
is fine, no extra work happens after the first.
"""

from __future__ import annotations

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

router = APIRouter(prefix="/v1", tags=["warmup"])


class WarmupResponse(BaseModel):
    """Returned synchronously the first time per Lambda instance; the heavy
    warmup work happens on the import-time singletons (config, logging) so
    by the time this response is built, the container IS warm."""

    warm: bool = True


# Module-level marker so we only log the first warmup per container.
_warmed_up = False


@router.post("/warmup", status_code=status.HTTP_202_ACCEPTED)
async def warmup() -> JSONResponse:
    """Touch every initialised-on-first-use module so subsequent requests
    don't pay the load cost.

    Phase 3 of audio-pipeline migration: the smart-turn classifier warmup
    moved to hearqa-asr. This Lambda now only pre-warms the Bedrock pool.
    The lifespan hook covers provisioned-concurrency instances; this
    covers burst-overflow instances that spun up cold.
    """
    global _warmed_up
    if not _warmed_up:
        # Open + warm the Bedrock connection pool so the first live-AI
        # stream doesn't pay TCP/TLS handshake on top of model load.
        try:
            from hearqa_ai.live_ai.bedrock_stream import _get_session

            _get_session()
        except Exception as e:  # pragma: no cover — defensive
            log.warning("warmup_bedrock_session_failed", reason=str(e))

        log.info("warmup_first_call", message="Lambda container warmed up")
        _warmed_up = True
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=WarmupResponse().model_dump(),
    )
