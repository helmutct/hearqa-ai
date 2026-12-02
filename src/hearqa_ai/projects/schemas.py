"""Project pydantic schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ProjectType = Literal["general", "live_audio", "live_visual", "practice"]


class PracticeConfig(BaseModel):
    subFlavor: Literal["qa", "coding"]
    questionCount: int = Field(default=10, ge=1, le=100)


class Project(BaseModel):
    projectId: str
    name: str
    type: ProjectType
    customInstructions: str = ""
    pinnedFileIds: list[str] = Field(default_factory=list)
    voiceCalibrationEnabled: bool = False
    practiceConfig: PracticeConfig | None = None
    createdAt: datetime
    updatedAt: datetime
    chatCount: int = 0
    lastChatAt: datetime | None = None


class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    type: ProjectType
    customInstructions: str = ""
    pinnedFileIds: list[str] = Field(default_factory=list)
    voiceCalibrationEnabled: bool = False
    practiceConfig: PracticeConfig | None = None


class UpdateProjectRequest(BaseModel):
    name: str | None = None
    customInstructions: str | None = None
    pinnedFileIds: list[str] | None = None
    voiceCalibrationEnabled: bool | None = None
    practiceConfig: PracticeConfig | None = None


class ListProjectsResponse(BaseModel):
    projects: list[Project]
