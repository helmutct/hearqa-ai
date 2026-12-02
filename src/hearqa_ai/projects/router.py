"""FastAPI router for /v1/projects/*."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.projects.schemas import (
    CreateProjectRequest,
    ListProjectsResponse,
    Project,
    UpdateProjectRequest,
)
from hearqa_ai.projects.service import get_store

router = APIRouter(prefix="/v1/projects", tags=["projects"])


@router.get("", response_model=ListProjectsResponse)
async def list_projects(user_sub: str = Depends(get_user_sub)) -> ListProjectsResponse:
    return ListProjectsResponse(projects=await get_store().list_for_user(user_sub))


@router.post("", response_model=Project)
async def create_project(
    req: CreateProjectRequest,
    user_sub: str = Depends(get_user_sub),
) -> Project:
    return await get_store().create(user_sub, req)


@router.get("/{project_id}", response_model=Project)
async def get_project(
    project_id: str = Path(..., min_length=4),
    user_sub: str = Depends(get_user_sub),
) -> Project:
    project = await get_store().get(user_sub, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return project


@router.patch("/{project_id}", response_model=Project)
async def update_project(
    patch: UpdateProjectRequest,
    project_id: str = Path(..., min_length=4),
    user_sub: str = Depends(get_user_sub),
) -> Project:
    updated = await get_store().update(user_sub, project_id, patch)
    if updated is None:
        raise HTTPException(status_code=404, detail="project not found")
    return updated


@router.delete("/{project_id}")
async def delete_project(
    project_id: str = Path(..., min_length=4),
    user_sub: str = Depends(get_user_sub),
) -> dict[str, str]:
    await get_store().delete(user_sub, project_id)
    return {"status": "deleted"}
