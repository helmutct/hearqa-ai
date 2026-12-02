"""POST /v1/dialogue/generate — two-person dialogue generation.

Replaces ``DialogueService.generateDialogueViaAi`` on the Java
side. The Java service still owns:
  - DDB persistence (Dialogue + DialogueLine entities)
  - Polly TTS pipeline
  - Listing / CRUD / audio-URL minting

This endpoint owns only the AI call. Java calls it via
HearqaAiClient.

Auth: o segredo compartilhado `X-Origin-Verify` é o perímetro, e a chamada é
de serviço para serviço (`require_service_token`), não do browser. Era
originada de dentro do backend Java, que validava o token do operador antes;
o Java saiu em 2026-12 e esta rota ficou sem chamador — ver
`docs/TODO-depois-do-java.md` (fora do repositório).
"""

from __future__ import annotations

from fastapi import Depends, APIRouter, Request, status

from hearqa_ai.shared.service_auth import require_service_token

from hearqa_ai.config import get_settings
from hearqa_ai.dialogue.agent import generate_dialogue
from hearqa_ai.dialogue.schemas import (
    DialogueGenerateRequest,
    DialogueGenerateResponse,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.shared.telemetry import AICallTelemetry

log = get_logger(__name__)

# SERVICE-TO-SERVICE ONLY.
#
# These routes spend Bedrock/Titan inference and have NO per-user budget behind
# them (a per-user budget check would need auth, so it cannot
# apply). They were written as internal calls and carried no auth dependency at
# all, on the assumption that `X-Origin-Verify` was the perimeter — but that is
# a CloudFront ORIGIN custom header, added by the CDN to every request from
# anyone, so it proves the request came via our CDN and says nothing about who
# sent it. Anyone could POST here and spend inference.
#
# The dependency is declared on the ROUTER, not per route: a route added to
# this file later inherits the guard instead of silently shipping open.
router = APIRouter(prefix="/v1/dialogue", tags=["dialogue"], dependencies=[Depends(require_service_token)])


@router.post(
    "/generate",
    status_code=status.HTTP_200_OK,
    response_model=DialogueGenerateResponse,
)
async def generate_endpoint(
    req: DialogueGenerateRequest,
    request: Request,
) -> DialogueGenerateResponse:
    """Generate a two-person dialogue with ``line_count`` lines."""
    async with AICallTelemetry(
        endpoint="/v1/dialogue/generate",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.model_id = get_settings().bedrock_primary_model_id
        t.locale = req.language
        t.custom["prompt_chars"] = len(req.prompt)
        t.custom["requested_line_count"] = req.line_count
        try:
            result = await generate_dialogue(
                prompt=req.prompt,
                language=req.language,
                line_count=req.line_count,
            )
        except Exception as exc:
            t.error_code = "UPSTREAM_UNAVAILABLE"
            log.exception("dialogue_generate_failed")
            raise UpstreamUnavailable(
                f"Dialogue generation failed: {type(exc).__name__}",
            ) from exc
        t.custom["actual_line_count"] = len(result.lines)
        return result


__all__ = ["router"]
