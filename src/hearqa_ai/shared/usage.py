"""Report a completed AI turn's token spend to Java's profit-guard.

EVERY Bedrock/Claude surface that has the user's ``Authorization`` should call
:func:`report_ai_usage` after the turn completes, so Java's
``AiBudgetGuard.recordCall`` sees the cost. This is what makes
``shouldDowngrade`` (the elastic fair-use ceiling + the monthly profit cap)
fire on every paid surface — not just the general chat. Java classifies the
model id (Haiku/Sonnet premium vs Nova economy) and computes the cost, so
callers just forward the real token counts + model id they already have.

Best-effort by contract: a slow or failed accounting call must never delay or
break the user's turn, so this swallows every error (and never raises). Fires
even with zero tokens so the per-call count stays honest.
"""

from __future__ import annotations

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


async def report_ai_usage(
    authorization: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    model_id: str | None,
) -> None:
    """POST one turn's token spend to ``/api/users/ai-usage``. Never raises."""
    if not authorization:
        return

    await _post_usage(
        authorization,
        {
            "inputTokens": int(input_tokens) if input_tokens else 0,
            "outputTokens": int(output_tokens) if output_tokens else 0,
            "modelId": model_id,
        },
    )


async def report_audio_usage(authorization: str | None, chars: int | None) -> None:
    """Bill AWS Polly TTS spend (char-based) to the profit-guard. Voice replies
    cost real money per character; Java converts chars→$ and books it to the
    daily/monthly ceilings without consuming the AI-call count. Never raises."""
    if not authorization or not chars or chars <= 0:
        return
    await _post_usage(authorization, {"audioChars": int(chars)})


async def _post_usage(authorization: str, body: dict) -> None:
    base = get_settings().hearqa_api_base_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            await client.post(
                f"{base}/api/users/ai-usage",
                headers={"Authorization": authorization},
                json=body,
            )
    except Exception:
        log.warning("report_ai_usage_failed", exc_info=True)
