"""DynamoDB access for session summary generation.

Reads:
  - ``UserSession`` row at PK=USER#<userId> SK=SESSION#<sessionId>
  - All ``SessionMessage`` rows at PK=USER#<userId> SK=MSG#<sessionId>#*
  - Cached ``SessionSummary`` at PK=USER#<userId> SK=SUMMARY#<sessionId>
  - All summary rows for a user (for the 500-per-user cap)

Writes (partial — UpdateExpression touches only the attributes the
summary path owns; share-page lifecycle fields stay intact):
  - Summary content fields: Summary, GeneratedAt, Template, Subject,
    Language, SessionDurationMinutes, SessionId, UserId
  - 500-per-user cap: DELETE oldest summary rows

The PascalCase attribute names match Java's
``@DynamoDbAttribute("…")`` annotations exactly; Java's Enhanced
Client and our boto3 client write to the same physical attribute
names so cross-language reads/writes interoperate.
"""

from __future__ import annotations

import time

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import (
    delete_item,
    get_item,
    query_by_pk_with_sk_prefix,
    update_item,
)

log = get_logger(__name__)


SUMMARY_USER_CAP = 500
"""Same soft cap the Java path enforced (500 SessionSummary rows per
user). Once exceeded, oldest row is deleted before the new write."""


def _user_pk(user_id: str) -> str:
    return f"USER#{user_id}"


def _session_sk(session_id: str) -> str:
    return f"SESSION#{session_id}"


def _summary_sk(session_id: str) -> str:
    return f"SUMMARY#{session_id}"


def _msg_sk_prefix(session_id: str) -> str:
    return f"MSG#{session_id}#"


# ---------- Reads ----------------------------------------------------------


async def get_session(user_id: str, session_id: str) -> dict[str, object] | None:
    """Read the UserSession row. Returns the DDB attribute map; field
    name accessors are inlined in the caller because the schema is
    Java-owned and porting the full domain model would be churn."""
    return await get_item(_user_pk(user_id), _session_sk(session_id))


async def get_cached_summary(user_id: str, session_id: str) -> dict[str, object] | None:
    """Read the cached SessionSummary row, if any."""
    return await get_item(_user_pk(user_id), _summary_sk(session_id))


async def get_session_messages(
    user_id: str,
    session_id: str,
) -> list[dict[str, object]]:
    """Read all SessionMessage rows for a session, chronological order.

    SessionMessage SKs are ``MSG#<sessionId>#<19-digit-timestamp>#<tie>``
    so ascending sort = chronological. No content-side dedup or
    filtering here; the prompt builder applies per-section limits.
    """
    return await query_by_pk_with_sk_prefix(
        _user_pk(user_id),
        _msg_sk_prefix(session_id),
        scan_forward=True,
    )


# ---------- Writes ---------------------------------------------------------


async def upsert_summary(
    *,
    user_id: str,
    session_id: str,
    template: str,
    subject: str | None,
    language: str,
    summary_json: str,
    session_duration_minutes: int | None,
) -> None:
    """Write the summary content fields with a partial UpdateExpression.

    Critical: this MUST be an UpdateExpression touching only the
    content fields. Java's share-page path writes ShareableHash,
    PngS3Key, PngGeneratedAt, PublicShareEnabled, ViewCount on the
    same row. A blanket ``put_item`` would clobber those silently.
    """
    now = int(time.time() * 1000)

    # Attribute names match Java's SessionSummary field names verbatim.
    # The Enhanced Client (Java) uses the field name as the DDB
    # attribute name when @DynamoDbAttribute is absent — so the
    # content fields are camelCase (`summary`, `generatedAt`, etc.).
    # Share-page fields are PascalCase (`ShareableHash`, `ViewCount`,
    # etc.) because they DO carry @DynamoDbAttribute. We touch ONLY
    # the camelCase content set, leaving the PascalCase share fields
    # untouched — the load-bearing safety property of this redo.
    sets: list[str] = [
        "sessionId = :session_id",
        "userId = :user_id",
        "template = :template",
        "summary = :summary",
        "generatedAt = :generated_at",
        "language = :language",
    ]
    values: dict[str, object] = {
        ":session_id": session_id,
        ":user_id": user_id,
        ":template": template,
        ":summary": summary_json,
        ":generated_at": now,
        ":language": language,
    }
    if subject is not None:
        sets.append("subject = :subject")
        values[":subject"] = subject
    if session_duration_minutes is not None:
        sets.append("sessionDurationMinutes = :duration")
        values[":duration"] = session_duration_minutes

    update_expression = "SET " + ", ".join(sets)

    await update_item(
        _user_pk(user_id),
        _summary_sk(session_id),
        update_expression=update_expression,
        expression_attribute_values=values,
    )


async def enforce_user_cap(user_id: str) -> None:
    """If the user has more than SUMMARY_USER_CAP summaries, delete the
    oldest until the count is back under the cap.

    Java's path checked count >= 500, deleted ONE oldest, then wrote
    the new row. We mirror that — delete oldest if over cap. Caller
    invokes BEFORE the new write so the write itself counts toward
    the cap.
    """
    all_summaries = await query_by_pk_with_sk_prefix(
        _user_pk(user_id),
        "SUMMARY#",
        scan_forward=False,  # newest first so we can read from the tail
    )
    if len(all_summaries) < SUMMARY_USER_CAP:
        return

    # Sort by generatedAt ascending; oldest at index 0. Rows missing
    # generatedAt (legacy) sort to the end of the oldest bucket via 0.
    all_summaries.sort(key=lambda r: int(r.get("generatedAt") or 0))
    oldest = all_summaries[0]
    oldest_sk = oldest.get("SK")
    if not isinstance(oldest_sk, str):
        log.warning("ddb_oldest_summary_missing_sk", user_id=user_id)
        return
    await delete_item(_user_pk(user_id), oldest_sk)
    log.info(
        "summary_cap_enforced",
        user_id=user_id,
        deleted_sk=oldest_sk,
        total_before=len(all_summaries),
    )


__all__ = [
    "SUMMARY_USER_CAP",
    "enforce_user_cap",
    "get_cached_summary",
    "get_session",
    "get_session_messages",
    "upsert_summary",
]
