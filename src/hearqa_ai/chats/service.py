"""Chats service — DDB-backed persistence.

Single-table design (PK=USER#{sub}, SK=CHAT#{chatId} for the chat row;
PK=CHAT#{chatId}, SK=MSG#{messageId} for messages). Per
``memory/java_python_data_ownership.md``, these row types are
Python-owned — no other service writes them — so ``put_item`` is the
right primitive.

Chat-row keys (CHAT#) intentionally embed a 13-digit zero-padded
millisecond timestamp so sort-key range queries return newest-first
when read with ``ScanIndexForward=False``. Same shape for MSG# keys
so a chat's messages render in arrival order.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime

from hearqa_ai.chats.schemas import (
    Chat,
    ChatMessage,
    ChatWithMessages,
    CreateChatRequest,
    MessageRole,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import (
    delete_item,
    get_item,
    iter_by_pk_with_sk_prefix,
    put_item,
    query_by_pk_with_sk_prefix,
    update_item,
)

log = get_logger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _genid(prefix: str) -> str:
    ms = int(time.time() * 1000)
    return f"{prefix}_{ms:013d}_{uuid.uuid4().hex[:12]}"


def _user_pk(user_sub: str) -> str:
    return f"USER#{user_sub}"


def _chat_sk(chat_id: str) -> str:
    return f"CHAT#{chat_id}"


def _chat_pk(chat_id: str) -> str:
    return f"CHAT#{chat_id}"


def _message_sk(message_id: str) -> str:
    return f"MSG#{message_id}"


def _serialise_dt(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt else None


def _parse_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    raise ValueError(f"unexpected datetime value: {value!r}")


def _chat_from_row(row: dict) -> Chat:
    return Chat(
        chatId=row["chatId"],
        chatType=row["chatType"],
        projectId=row.get("projectId"),
        title=row.get("title", "New chat"),
        topic=row.get("topic"),
        status=row.get("status", "active"),
        createdAt=_parse_dt(row["createdAt"]),
        updatedAt=_parse_dt(row["updatedAt"]),
        endedAt=_parse_dt(row["endedAt"]) if row.get("endedAt") else None,
        messageCount=int(row.get("messageCount", 0)),
        options=row.get("options"),
    )


def _message_from_row(row: dict) -> ChatMessage:
    return ChatMessage(
        messageId=row["messageId"],
        role=row["role"],
        content=row.get("content", ""),
        systemVariant=row.get("systemVariant"),
        attachedFileIds=list(row.get("attachedFileIds") or []),
        createdAt=_parse_dt(row["createdAt"]),
    )


class ChatStore:
    """Async DDB-backed chat repository."""

    async def create(self, user_sub: str, req: CreateChatRequest) -> Chat:
        chat_id = _genid("cht")
        now = _now()
        title = req.title or self._default_title(req)
        chat = Chat(
            chatId=chat_id,
            chatType=req.chatType,
            projectId=req.projectId,
            title=title,
            topic=req.topic,
            status="active",
            createdAt=now,
            updatedAt=now,
            messageCount=0,
            options=req.options,
        )
        await put_item(
            _user_pk(user_sub),
            _chat_sk(chat_id),
            {
                "chatId": chat_id,
                "chatType": req.chatType,
                "projectId": req.projectId,
                "title": title,
                "topic": req.topic,
                "status": "active",
                "createdAt": _serialise_dt(now),
                "updatedAt": _serialise_dt(now),
                "messageCount": 0,
                "options": req.options,
                "userSub": user_sub,
            },
        )
        log.info("chat_persisted", chat_id=chat_id, user_sub=user_sub)
        return chat

    async def get(self, user_sub: str, chat_id: str) -> ChatWithMessages | None:
        row = await get_item(_user_pk(user_sub), _chat_sk(chat_id))
        if row is None:
            return None
        chat = _chat_from_row(row)
        messages = await self._list_messages(chat_id)
        return ChatWithMessages(**chat.model_dump(), messages=messages)

    async def list_for_user(self, user_sub: str, limit: int = 25) -> list[Chat]:
        # Newest-first by querying with descending sort key — the SK
        # embeds a zero-padded ms timestamp so lexical ordering matches
        # chronological ordering.
        rows = await query_by_pk_with_sk_prefix(
            _user_pk(user_sub),
            "CHAT#",
            scan_forward=False,
            limit=limit,
        )
        return [_chat_from_row(r) for r in rows]

    async def append_message(
        self,
        user_sub: str,
        chat_id: str,
        *,
        role: MessageRole,
        content: str,
        system_variant: str | None = None,
        attached_file_ids: list[str] | None = None,
    ) -> ChatMessage | None:
        row = await get_item(_user_pk(user_sub), _chat_sk(chat_id))
        if row is None:
            return None
        now = _now()
        message_id = _genid("msg")
        attached = list(attached_file_ids or [])
        msg = ChatMessage(
            messageId=message_id,
            role=role,
            content=content,
            systemVariant=system_variant,
            attachedFileIds=attached,
            createdAt=now,
        )
        await put_item(
            _chat_pk(chat_id),
            _message_sk(message_id),
            {
                "messageId": message_id,
                "role": role,
                "content": content,
                "systemVariant": system_variant,
                "attachedFileIds": attached,
                "createdAt": _serialise_dt(now),
            },
        )
        # Bump messageCount + updatedAt on the chat row. ADD makes this
        # atomic across concurrent appends.
        await update_item(
            _user_pk(user_sub),
            _chat_sk(chat_id),
            update_expression="SET #u = :u ADD #c :one",
            expression_attribute_names={"#u": "updatedAt", "#c": "messageCount"},
            expression_attribute_values={":u": _serialise_dt(now), ":one": 1},
        )
        return msg

    async def update_title(
        self, user_sub: str, chat_id: str, title: str
    ) -> Chat | None:
        """Set the chat's display title (auto-title from the first message, or
        a manual rename). Returns the updated Chat, or None if it doesn't exist.
        """
        row = await get_item(_user_pk(user_sub), _chat_sk(chat_id))
        if row is None:
            return None
        now = _now()
        await update_item(
            _user_pk(user_sub),
            _chat_sk(chat_id),
            update_expression="SET #t = :t, #u = :u",
            expression_attribute_names={"#t": "title", "#u": "updatedAt"},
            expression_attribute_values={":t": title, ":u": _serialise_dt(now)},
        )
        row["title"] = title
        row["updatedAt"] = _serialise_dt(now)
        return _chat_from_row(row)

    async def end_chat(self, user_sub: str, chat_id: str) -> None:
        now = _now()
        await update_item(
            _user_pk(user_sub),
            _chat_sk(chat_id),
            update_expression="SET #s = :s, #e = :now, #u = :now",
            expression_attribute_names={"#s": "status", "#e": "endedAt", "#u": "updatedAt"},
            expression_attribute_values={":s": "ended", ":now": _serialise_dt(now)},
        )

    async def delete(self, user_sub: str, chat_id: str) -> None:
        # Delete every message row + the chat row itself. Messages live
        # under PK=CHAT#{chatId}; we iterate so the deletion scales to
        # long chats.
        await delete_item(_user_pk(user_sub), _chat_sk(chat_id))
        message_keys: list[tuple[str, str]] = []
        async for row in iter_by_pk_with_sk_prefix(_chat_pk(chat_id), "MSG#"):
            message_keys.append((_chat_pk(chat_id), row["SK"]))
        # Delete in bounded parallelism.
        for batch in _batched(message_keys, size=10):
            await asyncio.gather(*(delete_item(pk, sk) for pk, sk in batch))

    async def _list_messages(self, chat_id: str) -> list[ChatMessage]:
        rows = await query_by_pk_with_sk_prefix(_chat_pk(chat_id), "MSG#", scan_forward=True)
        return [_message_from_row(r) for r in rows]

    @staticmethod
    def _default_title(req: CreateChatRequest) -> str:
        if req.topic:
            return req.topic
        return {
            "general": "New chat",
            "live_audio": "Live session",
            "live_visual": "Live session",
            "practice": "Practice session",
            "home": "Home",
        }[req.chatType]


def _batched(items, size: int):
    for i in range(0, len(items), size):
        yield items[i : i + size]


_store = ChatStore()


def get_store() -> ChatStore:
    return _store
