"""POST /v1/voice/understand — a spoken command, understood in any language.

AUTH: the user's own bearer token, the same gate as `/v1/home/play`. This is
a user-facing route called directly by the music app, NOT a service-to-service
one, so it deliberately does not take the `X-Service-Token` that guards the
Bedrock endpoints — those have no per-user budget behind them, this does.

COST: one Gemini call per captured utterance. At ~32 audio tokens/second a
3-second command is well under $0.001 all-in.

THE CLIENT'S BUDGET GUARD IS NOT A CEILING. `ambientBudget.ts` refuses past 60
requests/hour, and this file used to claim that settled the matter because it
"is already enforced before a request is ever made". That is only true of our
own client: the limit lives in JavaScript we hand to the caller, its state is
in-memory, and toggling voice off and on resets it. Anything holding a valid
token can simply keep asking.

So the real ceiling is `cached_budget_precheck` below — the same guard
`live_ai`, `chats` and `practice` already use. The client guard stays, because
it saves a round trip and gives instant feedback; it is a courtesy, not a
control.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from hearqa_ai.chats.router import get_user_sub_or_anon
from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.precheck import cached_budget_precheck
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
# `get_user_sub_or_anon` nunca levanta: assinado devolve o sub do Cognito,
# anônimo devolve `anon:<uuid>`. O TETO DE GASTO CONTINUA — o
# `cached_budget_precheck` abaixo roda sempre que houver `Authorization`, que é
# exatamente quando há uma conta a quem cobrar.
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
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> VoiceUnderstandResponse:
    """Turn one captured utterance into a structured music command."""
    # THE ACTUAL SPEND CEILING — see the module docstring for why the client's
    # own guard is not one. Checked BEFORE the Gemini call, never after.
    #
    # 429 rather than 403: this is a temporary "you have had a lot today",
    # not a permanent "your plan excludes this", and the client renders
    # different copy for each. A 403 here would tell a paying user to upgrade
    # for something they already have.
    if authorization:
        budget = await cached_budget_precheck(user_sub, authorization)
        if not budget.allowed:
            log.info("voice_budget_denied", user_id=user_sub)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="ai_daily_limit",
            )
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
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> VoiceAskResponse:
    """Answer a spoken ask the six transport verbs cannot express.

    Reached ONLY when `/understand` returned `other_request=true`, so the common
    path — "next", "pause", "play X" — never touches a tool loop and keeps its
    measured latency and cost. This is the escalation, not the default.

    Same auth and the same real spend ceiling as `/understand`: this runs a tool
    loop, so it costs strictly more than the classify-only call, and the client's
    own budget guard is a courtesy rather than a control.
    """
    if authorization:
        budget = await cached_budget_precheck(user_sub, authorization)
        if not budget.allowed:
            log.info("voice_ask_budget_denied", user_id=user_sub)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="ai_daily_limit",
            )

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
