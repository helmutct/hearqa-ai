"""Library pydantic schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

LibraryFileStatus = Literal["uploading", "processing", "ready", "failed"]


class LibraryFile(BaseModel):
    fileId: str
    name: str
    mimeType: str
    sizeBytes: int
    status: LibraryFileStatus
    pinnedProjectIds: list[str] = Field(default_factory=list)
    usageCount: int = 0
    createdAt: datetime
    updatedAt: datetime


class UploadPrepareRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    mimeType: str
    sizeBytes: int = Field(..., ge=0, le=500 * 1024 * 1024)


class UploadPrepareResponse(BaseModel):
    fileId: str
    uploadUrl: str
    headers: dict[str, str] | None = None


class ListFilesResponse(BaseModel):
    files: list[LibraryFile]


class PinRequest(BaseModel):
    projectId: str
