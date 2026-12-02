"""FastAPI router for /v1/user/memory/*."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.memory.user_memory import (
    MemoryCategory,
    MemoryFact,
    MemoryState,
    get_store,
)

router = APIRouter(prefix="/v1/user/memory", tags=["memory"])


class AddFactRequest(BaseModel):
    text: str
    category: MemoryCategory
    source: str = "manual"


class UpdateFactRequest(BaseModel):
    text: str | None = None
    category: MemoryCategory | None = None


class ConfirmPendingRequest(BaseModel):
    pendingId: str


class RejectPendingRequest(BaseModel):
    pendingId: str


class SettingsRequest(BaseModel):
    enabled: bool


@router.get("", response_model=MemoryState)
async def get_memory(user_sub: str = Depends(get_user_sub)) -> MemoryState:
    return await get_store().get(user_sub)


@router.post("", response_model=MemoryFact)
async def add_fact(
    req: AddFactRequest,
    user_sub: str = Depends(get_user_sub),
) -> MemoryFact:
    try:
        return await get_store().add_fact(user_sub, req.text, req.category, source="manual")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/confirm", response_model=MemoryFact)
async def confirm_pending(
    req: ConfirmPendingRequest,
    user_sub: str = Depends(get_user_sub),
) -> MemoryFact:
    fact = await get_store().confirm_pending(user_sub, req.pendingId)
    if fact is None:
        raise HTTPException(status_code=404, detail="pending fact not found")
    return fact


@router.post("/reject")
async def reject_pending(
    req: RejectPendingRequest,
    user_sub: str = Depends(get_user_sub),
) -> dict[str, bool]:
    return {"ok": await get_store().reject_pending(user_sub, req.pendingId)}


@router.patch("/{fact_id}", response_model=MemoryFact)
async def update_fact(
    req: UpdateFactRequest,
    fact_id: str = Path(..., min_length=4),
    user_sub: str = Depends(get_user_sub),
) -> MemoryFact:
    updated = await get_store().update_fact(
        user_sub,
        fact_id,
        text=req.text,
        category=req.category,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="fact not found")
    return updated


@router.delete("/{fact_id}")
async def delete_fact(
    fact_id: str = Path(..., min_length=4),
    user_sub: str = Depends(get_user_sub),
) -> dict[str, bool]:
    return {"ok": await get_store().delete_fact(user_sub, fact_id)}


@router.patch("/settings", response_model=MemoryState)
async def set_enabled(
    req: SettingsRequest,
    user_sub: str = Depends(get_user_sub),
) -> MemoryState:
    return await get_store().set_enabled(user_sub, req.enabled)
