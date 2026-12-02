"""Projects service — DDB-backed.

PK=USER#{sub}, SK=PROJECT#{projectId}. Python-owned row type (no other
service writes it) so ``put_item`` is appropriate.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

from hearqa_ai.projects.schemas import (
    CreateProjectRequest,
    PracticeConfig,
    Project,
    UpdateProjectRequest,
)
from hearqa_ai.shared.dynamodb import (
    delete_item,
    get_item,
    put_item,
    query_by_pk_with_sk_prefix,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _user_pk(user_sub: str) -> str:
    return f"USER#{user_sub}"


def _project_sk(project_id: str) -> str:
    return f"PROJECT#{project_id}"


def _serialise_dt(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


def _parse_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    raise ValueError(f"unexpected datetime value: {value!r}")


def _project_from_row(row: dict) -> Project:
    practice_config = row.get("practiceConfig")
    parsed_practice: PracticeConfig | None = None
    if isinstance(practice_config, dict) and "subFlavor" in practice_config:
        parsed_practice = PracticeConfig(**practice_config)
    return Project(
        projectId=row["projectId"],
        name=row["name"],
        type=row["type"],
        customInstructions=row.get("customInstructions", ""),
        pinnedFileIds=list(row.get("pinnedFileIds") or []),
        voiceCalibrationEnabled=bool(row.get("voiceCalibrationEnabled", False)),
        practiceConfig=parsed_practice,
        createdAt=_parse_dt(row["createdAt"]),
        updatedAt=_parse_dt(row["updatedAt"]),
        chatCount=int(row.get("chatCount", 0)),
        lastChatAt=_parse_dt(row["lastChatAt"]) if row.get("lastChatAt") else None,
    )


def _project_to_attributes(p: Project, user_sub: str) -> dict:
    return {
        "projectId": p.projectId,
        "name": p.name,
        "type": p.type,
        "customInstructions": p.customInstructions,
        "pinnedFileIds": p.pinnedFileIds,
        "voiceCalibrationEnabled": p.voiceCalibrationEnabled,
        "practiceConfig": p.practiceConfig.model_dump() if p.practiceConfig else None,
        "createdAt": _serialise_dt(p.createdAt),
        "updatedAt": _serialise_dt(p.updatedAt),
        "chatCount": p.chatCount,
        "lastChatAt": _serialise_dt(p.lastChatAt),
        "userSub": user_sub,
    }


class ProjectStore:
    async def create(self, user_sub: str, req: CreateProjectRequest) -> Project:
        project_id = f"prj_{int(time.time() * 1000):013d}_{uuid.uuid4().hex[:12]}"
        now = _now()
        project = Project(
            projectId=project_id,
            name=req.name,
            type=req.type,
            customInstructions=req.customInstructions,
            pinnedFileIds=req.pinnedFileIds,
            voiceCalibrationEnabled=req.voiceCalibrationEnabled,
            practiceConfig=req.practiceConfig,
            createdAt=now,
            updatedAt=now,
            chatCount=0,
            lastChatAt=None,
        )
        await put_item(_user_pk(user_sub), _project_sk(project_id), _project_to_attributes(project, user_sub))
        return project

    async def get(self, user_sub: str, project_id: str) -> Project | None:
        # Strongly-consistent: the detail page reads right after an edit, so an
        # eventually-consistent read could show the pre-edit row.
        row = await get_item(_user_pk(user_sub), _project_sk(project_id), consistent=True)
        return _project_from_row(row) if row else None

    async def list_for_user(self, user_sub: str) -> list[Project]:
        rows = await query_by_pk_with_sk_prefix(
            _user_pk(user_sub), "PROJECT#", consistent=True
        )
        return [_project_from_row(r) for r in rows]

    async def update(
        self,
        user_sub: str,
        project_id: str,
        patch: UpdateProjectRequest,
    ) -> Project | None:
        project = await self.get(user_sub, project_id)
        if project is None:
            return None
        data = project.model_dump()
        for field in (
            "name",
            "customInstructions",
            "pinnedFileIds",
            "voiceCalibrationEnabled",
            "practiceConfig",
        ):
            value = getattr(patch, field)
            if value is not None:
                data[field] = value
        data["updatedAt"] = _now()
        updated = Project(**data)
        await put_item(_user_pk(user_sub), _project_sk(project_id), _project_to_attributes(updated, user_sub))
        return updated

    async def delete(self, user_sub: str, project_id: str) -> None:
        await delete_item(_user_pk(user_sub), _project_sk(project_id))


_store = ProjectStore()


def get_store() -> ProjectStore:
    return _store
