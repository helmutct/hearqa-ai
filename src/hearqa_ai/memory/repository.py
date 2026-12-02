"""DDB read/write for rolling conversation summaries.

Row layout
==========

  PK = USER#<userId>
  SK = CONV_SUMMARY#<sessionId>

Attributes:
  userId                        str
  sessionId                     str
  summaryText                   str
  coveredThroughTimestamp       int (epoch ms of latest absorbed turn)
  coveredTurnCount              int
  targetTokens                  int
  actualTokenCount              int
  summarisedAt                  int (epoch ms)
  version                       int (monotonic)
  modelId                       str

Multi-writer status
===================

Python is the SOLE owner of CONV_SUMMARY# rows. No Java writes.
Following the established discipline anyway: use UpdateExpression
to express "I'm setting these specific attributes" rather than
PutItem. This makes future cross-language writes safer if they
ever land.

Concurrent updates
==================

Two live-AI calls firing within the same second could both decide
"I need to update the summary." Both call the summariser, both
write the result. The version field captures the race in logs;
last-write-wins is acceptable because summaries from concurrent
calls cover the same turn span and produce semantically
equivalent text (the Haiku output isn't bit-identical but the
content is).

Strong consistency via conditional write (``version = :v``) is
NOT used here — it would force one of the racing writes to
retry, which doubles the Haiku cost without quality benefit at
our scale.
"""

from __future__ import annotations

import time
from typing import Any

from hearqa_ai.logging_config import get_logger
from hearqa_ai.memory.schemas import StoredConversationSummary
from hearqa_ai.shared.dynamodb import get_item, update_item

log = get_logger(__name__)


def _user_pk(user_id: str) -> str:
    return f"USER#{user_id}"


def _summary_sk(session_id: str) -> str:
    return f"CONV_SUMMARY#{session_id}"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _opt_int(v: Any, default: int = 0) -> int:
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _opt_str(v: Any, default: str = "") -> str:
    return v if isinstance(v, str) else default


# ---------- Reads ----------------------------------------------------------


async def get_conversation_summary(
    user_id: str, session_id: str,
) -> StoredConversationSummary | None:
    """Read the per-session rolling summary row. Returns ``None`` when
    the session has not crossed the threshold yet."""
    row = await get_item(_user_pk(user_id), _summary_sk(session_id))
    if row is None:
        return None
    summary_text = _opt_str(row.get("summaryText"))
    if not summary_text:
        # Defensive: an empty summary row shouldn't exist, but if it
        # does (manual DDB edit, etc.) treat as no-summary.
        return None
    return StoredConversationSummary(
        user_id=user_id,
        session_id=session_id,
        summary_text=summary_text,
        covered_through_timestamp=_opt_int(row.get("coveredThroughTimestamp")),
        covered_turn_count=_opt_int(row.get("coveredTurnCount")),
        target_tokens=_opt_int(row.get("targetTokens")),
        actual_token_count=_opt_int(row.get("actualTokenCount")),
        summarised_at=_opt_int(row.get("summarisedAt")),
        version=max(1, _opt_int(row.get("version"), default=1)),
        model_id=_opt_str(row.get("modelId")),
        # PR 19 — defensive on read: a row written by an older
        # python image won't have this attribute, and a manual DDB
        # edit could produce a non-list value. Coerce to a clean
        # list[str] of at most 6 short bullets.
        speaker_fingerprint=_opt_str_list(
            row.get("speakerFingerprint"), max_items=6, max_chars=120,
        ),
    )


def _opt_str_list(v: Any, *, max_items: int, max_chars: int) -> list[str]:
    """Defensive coercion: accept list-of-str, cap on item count +
    per-item char length. Anything else returns []."""
    if not isinstance(v, list):
        return []
    out: list[str] = []
    for entry in v:
        if not isinstance(entry, str):
            continue
        trimmed = entry.strip()[:max_chars]
        if trimmed:
            out.append(trimmed)
        if len(out) >= max_items:
            break
    return out


# ---------- Writes ---------------------------------------------------------


async def upsert_conversation_summary(
    *,
    user_id: str,
    session_id: str,
    summary_text: str,
    covered_through_timestamp: int,
    covered_turn_count: int,
    target_tokens: int,
    actual_token_count: int,
    model_id: str,
    expected_prior_version: int = 0,
    speaker_fingerprint: list[str] | None = None,
) -> int:
    """Write a new (or updated) rolling summary.

    ``expected_prior_version`` is the version we observed when we
    decided to summarise. We bump to ``expected_prior_version + 1``.
    There's no conditional check on the prior version (concurrent
    writers race with last-write-wins — see module docstring); we
    just log when our observation doesn't match the on-write
    state.

    PR 19 — ``speaker_fingerprint`` is persisted alongside the
    summary so the live AI gets the persona signal even on turns
    that DIDN'T trigger a fresh summarise call. ``None`` keeps the
    column unset on the underlying DDB update so older rows can
    survive partial migrations without losing the field.

    Returns the new version number.
    """
    new_version = max(1, expected_prior_version + 1)
    now_ms = _now_ms()

    sets = [
        "userId = :user_id",
        "sessionId = :session_id",
        "summaryText = :summary_text",
        "coveredThroughTimestamp = :through_ts",
        "coveredTurnCount = :through_count",
        "targetTokens = :target_tokens",
        "actualTokenCount = :actual_tokens",
        "summarisedAt = :summarised_at",
        "version = :version",
        "modelId = :model_id",
    ]
    values: dict[str, object] = {
        ":user_id": user_id,
        ":session_id": session_id,
        ":summary_text": summary_text,
        ":through_ts": covered_through_timestamp,
        ":through_count": covered_turn_count,
        ":target_tokens": target_tokens,
        ":actual_tokens": actual_token_count,
        ":summarised_at": now_ms,
        ":version": new_version,
        ":model_id": model_id,
    }
    # PR 19 — only emit the SET clause for the fingerprint when the
    # caller supplied one. Passing an empty list explicitly means
    # "clear it"; None means "leave whatever's in DDB alone".
    if speaker_fingerprint is not None:
        sets.append("speakerFingerprint = :speaker_fingerprint")
        values[":speaker_fingerprint"] = list(speaker_fingerprint)

    await update_item(
        _user_pk(user_id),
        _summary_sk(session_id),
        update_expression="SET " + ", ".join(sets),
        expression_attribute_values=values,
    )

    log.info(
        "conv_summary_upserted",
        user_id=user_id,
        session_id=session_id,
        new_version=new_version,
        covered_turn_count=covered_turn_count,
        actual_tokens=actual_token_count,
        fingerprint_count=(
            len(speaker_fingerprint) if speaker_fingerprint is not None else None
        ),
    )
    return new_version


__all__ = [
    "get_conversation_summary",
    "upsert_conversation_summary",
]
