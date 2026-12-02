"""FastAPI router for /v1/chats/intent."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.intent.agent import extract_intent as extract_intent_gated
from hearqa_ai.intent.schemas import IntentRequest, IntentResult

router = APIRouter(prefix="/v1/chats", tags=["intent"])


@router.post("/intent", response_model=IntentResult)
async def extract_intent(
    req: IntentRequest,
    _user_sub: str = Depends(get_user_sub),
) -> IntentResult:
    # Heuristic-first + Nova-Micro residual for the ambiguous tail (cached, multilingual).
    return await extract_intent_gated(req.input)
