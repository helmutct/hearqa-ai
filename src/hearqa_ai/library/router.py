"""FastAPI router for /v1/library/files/*.

Library is a Java-owned domain (per
``memory/java_python_data_ownership.md``: multi-writer rows belong to
Java). This router proxies to the existing `/api/library/files/*`
endpoints so the new Adi UI gets a consistent /v1/library/files/*
surface without re-implementing the battle-tested presigned-upload +
duplicate-detection + thumbnail-generation pipeline.

Upload itself happens directly from the website's
``features/library/hooks/useFileUpload.ts`` to Java's presigned URL —
that's the right path for performance (zero proxy hop on the large
payload). This router covers list + get + pin + delete.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Path

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.config import get_settings
from hearqa_ai.library.schemas import (
    LibraryFile,
    ListFilesResponse,
    PinRequest,
    UploadPrepareRequest,
    UploadPrepareResponse,
)
from hearqa_ai.logging_config import get_logger

router = APIRouter(prefix="/v1/library", tags=["library"])
log = get_logger(__name__)


def _java_base() -> str:
    return get_settings().hearqa_api_base_url.rstrip("/")


async def _proxy_to_java(
    method: str,
    path: str,
    authorization: str | None,
    json: dict | None = None,
) -> httpx.Response:
    if not authorization:
        raise HTTPException(status_code=401, detail="missing authorization")
    async with httpx.AsyncClient(timeout=15.0) as client:
        return await client.request(
            method,
            f"{_java_base()}{path}",
            headers={"Authorization": authorization},
            json=json,
        )


def _document_to_library_file(doc: dict) -> LibraryFile:
    """Marshal Java's DocumentItem shape into the new LibraryFile contract."""
    return LibraryFile(
        fileId=doc["docId"],
        name=doc.get("displayName") or doc.get("fileName") or "File",
        mimeType=doc.get("contentType") or "application/octet-stream",
        sizeBytes=int(doc.get("fileSize") or 0),
        status="ready",
        pinnedProjectIds=list(doc.get("pinnedProjectIds") or []),
        usageCount=int(doc.get("usageCount") or 0),
        createdAt=_to_dt(doc.get("uploadedAt")),
        updatedAt=_to_dt(doc.get("lastUsedAt") or doc.get("uploadedAt")),
    )


def _to_dt(value) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000.0, tz=UTC)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            try:
                ms = int(value)
                return datetime.fromtimestamp(ms / 1000.0, tz=UTC)
            except ValueError:
                return datetime.now(UTC)
    return datetime.now(UTC)


@router.get("/files", response_model=ListFilesResponse)
async def list_files(
    _user_sub: str = Depends(get_user_sub),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> ListFilesResponse:
    resp = await _proxy_to_java("GET", "/api/library/files", authorization)
    if resp.status_code == 404:
        return ListFilesResponse(files=[])
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:500])
    raw = resp.json() if resp.text else []
    documents = raw if isinstance(raw, list) else raw.get("documents", [])
    return ListFilesResponse(files=[_document_to_library_file(d) for d in documents])


@router.get("/files/{file_id}", response_model=LibraryFile)
async def get_file(
    file_id: str = Path(..., min_length=4),
    _user_sub: str = Depends(get_user_sub),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> LibraryFile:
    resp = await _proxy_to_java("GET", f"/api/library/files/{file_id}", authorization)
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="library file not found")
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:500])
    return _document_to_library_file(resp.json())


@router.post("/files/upload", response_model=UploadPrepareResponse)
async def prepare_upload(
    req: UploadPrepareRequest,
    _user_sub: str = Depends(get_user_sub),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> UploadPrepareResponse:
    """Proxy to Java's presigned-URL helper. The frontend can call
    Java directly (recommended for the upload-PUT itself) or call this
    endpoint when the client only wants the new vocabulary."""
    resp = await _proxy_to_java(
        "POST",
        "/api/library/files/upload",
        authorization,
        json={"fileName": req.name, "contentType": req.mimeType},
    )
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:500])
    data = resp.json()
    return UploadPrepareResponse(
        fileId=data["docId"],
        uploadUrl=data["uploadUrl"],
        headers={"Content-Type": req.mimeType},
    )


@router.post("/files/{file_id}/pin")
async def pin_to_project(
    req: PinRequest,
    file_id: str = Path(..., min_length=4),
    _user_sub: str = Depends(get_user_sub),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, str]:
    # Java does not yet expose a per-project-pin endpoint; until the
    # rename pass lands, treat pin/unpin as no-ops that still succeed
    # so the UI flow works. The pin metadata moves to the LibraryFile
    # row in Java during Phase G (Java rename).
    log.info("library_pin_pending_java_rename", file_id=file_id, project_id=req.projectId)
    return {"status": "queued"}


@router.post("/files/{file_id}/unpin")
async def unpin_from_project(
    req: PinRequest,
    file_id: str = Path(..., min_length=4),
    _user_sub: str = Depends(get_user_sub),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, str]:
    log.info("library_unpin_pending_java_rename", file_id=file_id, project_id=req.projectId)
    return {"status": "queued"}


@router.delete("/files/{file_id}")
async def delete_file(
    file_id: str = Path(..., min_length=4),
    _user_sub: str = Depends(get_user_sub),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, str]:
    resp = await _proxy_to_java(
        "DELETE",
        f"/api/library/files/{file_id}",
        authorization,
    )
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=resp.text[:500])
    return {"status": "deleted"}
