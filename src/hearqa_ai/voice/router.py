"""POST /v1/voice/understand — a spoken command, understood in any language.

AUTH: the user's own bearer token, the same gate as `/v1/home/play`. This is
a user-facing route called directly by the music app, NOT a service-to-service
one, so it deliberately does not take the `X-Service-Token` that guards the
Bedrock endpoints — those have no per-user budget behind them, this does.

COST: one Gemini call per captured utterance. At ~32 audio tokens/second a
3-second command is well under $0.001 all-in.

THERE IS NO SERVER-SIDE SPEND CEILING, and that is deliberate. The quota
guard this route used to call lived in the Java backend, which was a billing
control for a product that no longer exists; it was removed in 2026-12 along
with the rest of the commerce code.

`ambientBudget.ts` still refuses past 60 requests/hour, but understand what it
is: the limit lives in JavaScript handed to the caller, its state is in-memory,
and toggling voice off and on resets it. Anything holding a valid token can
keep asking. It saves a round trip and gives instant feedback — a courtesy,
not a control. If a real ceiling is ever needed, it belongs here, server-side,
counted against something durable.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from hearqa_ai.chats.router import get_user_sub_or_anon
from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.telemetry import AICallTelemetry
from hearqa_ai.voice.agent import understand_voice
from hearqa_ai.voice.ask import answer_spoken_ask
from hearqa_ai.voice.schemas import (
    VoiceAskRequest,
    VoiceAskResponse,
    VoiceUnderstandRequest,
    VoiceUnderstandResponse,
)

# ⚠️ A VOZ NÃO EXIGE CONTA, e exigir era um defeito medido: o app de música
# perdeu o login (a biblioteca foi para o aparelho e uma busca por estação, em
# vez de quatro, deixou de precisar de alguém a quem cobrar), mas estas duas
# rotas continuavam com `Depends(get_user_sub)`. Medido no navegador:
# `POST /v1/voice/understand` devolvia **401**, então a palavra "Adi" não
# funcionaria nem dentro do APK.
#
# `get_user_sub_or_anon` nunca levanta: assinado devolve o sub do token,
# anônimo devolve `anon:<uuid>`.
router = APIRouter(prefix="/v1/voice", tags=["voice"])
log = get_logger(__name__)


@router.post(
    "/understand",
    status_code=status.HTTP_200_OK,
    response_model=VoiceUnderstandResponse,
)
async def understand(
    req: VoiceUnderstandRequest,
    request: Request,
    user_sub: str = Depends(get_user_sub_or_anon),
) -> VoiceUnderstandResponse:
    """Turn one captured utterance into a structured music command."""
    async with AICallTelemetry(
        endpoint="/v1/voice/understand",
        correlation_id=get_correlation_id(request),
        user_id=user_sub,
    ) as t:
        t.model_id = get_settings().vertex_voice_model_id
        result = await understand_voice(req)
        # Recorded so a noisy room burning the budget is visible in week one
        # rather than discovered on a bill.
        t.custom["addressed"] = result.intent.addressed
        t.custom["verb"] = result.intent.verb
        t.custom["spoken_language"] = result.intent.spoken_language
        t.custom["gemini_latency_ms"] = result.gemini_latency_ms
        return result


@router.post(
    "/ask",
    status_code=status.HTTP_200_OK,
    response_model=VoiceAskResponse,
)
async def ask(
    req: VoiceAskRequest,
    request: Request,
    user_sub: str = Depends(get_user_sub_or_anon),
) -> VoiceAskResponse:
    """Answer a spoken ask the six transport verbs cannot express.

    Reached ONLY when `/understand` returned `other_request=true`, so the common
    path — "next", "pause", "play X" — never touches a tool loop and keeps its
    measured latency and cost. This is the escalation, not the default.

    Same auth as `/understand`: this runs a tool loop, so it costs strictly
    more than the classify-only call.
    """
    async with AICallTelemetry(
        endpoint="/v1/voice/ask",
        correlation_id=get_correlation_id(request),
        user_id=user_sub,
    ) as t:
        t.model_id = get_settings().vertex_voice_model_id
        # DOCUMENTS ARE GATED THE SAME WAY THE CHAT PATH GATES THEM. Offering a
        # document search to a user with no documents invites the model to call
        # it and report nothing found, which reads as broken rather than empty.
        try:
            from hearqa_ai.rag.repository import user_has_chunks

            has_docs = await user_has_chunks(user_sub)
        except Exception:  # a RAG probe failure must not cost the whole answer
            has_docs = False

        turn = await answer_spoken_ask(
            user_sub=user_sub,
            query=req.query,
            locale=req.locale,
            has_docs=has_docs,
        )
        t.custom["tools_used"] = ",".join(turn.tool_names)[:80]
        t.custom["rounds"] = turn.rounds
        t.custom["actions"] = len(turn.actions)
        return VoiceAskResponse(
            reply=turn.text,
            actions=turn.actions,
            tools_used=turn.tool_names,
            latency_ms=turn.latency_ms,
        )
