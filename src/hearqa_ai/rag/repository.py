"""DynamoDB storage for RAG chunks.

Row layout
==========

  PK = ``USER#<userId>``
  SK = ``CHUNK#<docId>#<chunkIdx zero-padded>``

  Attributes:
    userId            str
    docId             str
    chunkIdx          int
    content           str       (the chunk text)
    embedding         list[Decimal]  (Titan v2 vector — DDB stores
                                      floats as Decimal natively)
    tokenCount        int
    startOffset       int
    endOffset         int
    createdAt         int       (epoch ms)

Per-chunk rows so the 400 KB DDB attribute limit isn't a chunk-count
ceiling. ChunkIdx is zero-padded so ``begins_with(SK, CHUNK#<doc>#)``
returns chunks in document order without a re-sort.

Multi-writer status
===================

Python is the SOLE owner of CHUNK# rows. Java doesn't touch them.
That means ``BatchWriteItem`` PutRequest is safe here — the
multi-writer concern from A2 / A4 doesn't apply because nobody else
holds a slice of these rows. (Contrast: SessionSummary share-page
fields are Java's, so summary content must be UpdateExpression.)

This module is built behind a thin interface so a future storage
swap (pgvector / OpenSearch / Pinecone for scale > 1000 chunks/user)
replaces only this file.
"""

from __future__ import annotations

import os
import time
from collections import OrderedDict
from decimal import Decimal
from typing import Any

import aioboto3
from botocore.exceptions import ClientError

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item as _kv_get_item
from hearqa_ai.shared.dynamodb import update_item as _kv_update_item

log = get_logger(__name__)


def _table_name() -> str:
    return os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")


def _session() -> aioboto3.Session:
    return aioboto3.Session(region_name=get_settings().aws_region)


def _user_pk(user_id: str) -> str:
    return f"USER#{user_id}"


# Zero-padded chunkIdx so SK sorts lexically = numerically. 6 digits
# covers 1M chunks per doc which is well beyond any realistic input.
def _chunk_sk(doc_id: str, chunk_idx: int) -> str:
    return f"CHUNK#{doc_id}#{chunk_idx:06d}"


def _chunk_sk_prefix(doc_id: str) -> str:
    return f"CHUNK#{doc_id}#"


def _floats_to_decimals(vector: list[float]) -> list[Decimal]:
    """DDB stores numbers as Decimal. Convert lazily on write."""
    return [Decimal(str(x)) for x in vector]


def _decimals_to_floats(vector: Any) -> list[float]:
    """Inverse of the above. Tolerant of mixed lists."""
    return [float(x) for x in vector]


# Constants for batched operations. DDB BatchWriteItem caps at 25
# items per request; BatchGet at 100 keys per request.
_BATCH_WRITE_LIMIT = 25
_BATCH_QUERY_PAGE = 1000  # per-page cap on Query (DDB hard limit)


async def write_chunks(
    *,
    user_id: str,
    doc_id: str,
    chunks: list[dict[str, Any]],
) -> int:
    """Insert ``chunks`` for ``(user_id, doc_id)``. Returns the count
    of rows written.

    Each chunk dict carries: chunk_idx, content, embedding (list of
    floats), token_count, start_offset, end_offset.

    Uses BatchWriteItem in pages of 25. Failures are retried via
    UnprocessedItems handling (each batch is requeued until empty or
    a hard error). Sole-owner row contract — Python is the only
    writer to CHUNK# rows, so PutItem semantics are safe.
    """
    if not chunks:
        return 0

    now_ms = _now_ms()
    items: list[dict[str, Any]] = []
    for c in chunks:
        items.append(
            {
                "PK": _user_pk(user_id),
                "SK": _chunk_sk(doc_id, int(c["chunk_idx"])),
                "userId": user_id,
                "docId": doc_id,
                "chunkIdx": int(c["chunk_idx"]),
                "content": c["content"],
                "embedding": _floats_to_decimals(c["embedding"]),
                "tokenCount": int(c["token_count"]),
                "startOffset": int(c["start_offset"]),
                "endOffset": int(c["end_offset"]),
                "createdAt": now_ms,
            },
        )

    written = 0
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table_name = _table_name()
        client = ddb.meta.client
        for i in range(0, len(items), _BATCH_WRITE_LIMIT):
            batch_items = items[i : i + _BATCH_WRITE_LIMIT]
            request_items = {
                table_name: [{"PutRequest": {"Item": item}} for item in batch_items],
            }
            attempts = 0
            while request_items.get(table_name):
                attempts += 1
                if attempts > 5:
                    # Hard cap on retry — surface as exception so the
                    # caller can mark the index attempt failed.
                    raise RuntimeError(
                        f"BatchWriteItem could not drain after 5 retries "
                        f"({len(request_items.get(table_name, []))} items left)",
                    )
                try:
                    response = await client.batch_write_item(
                        RequestItems=request_items,
                    )
                except ClientError as exc:
                    log.exception(
                        "rag_batch_write_failed",
                        table=table_name,
                        error_code=exc.response.get("Error", {}).get("Code"),
                    )
                    raise
                unprocessed = response.get("UnprocessedItems") or {}
                request_items = unprocessed
            written += len(batch_items)

    log.info(
        "rag_chunks_written",
        user_id=user_id,
        doc_id=doc_id,
        chunks_written=written,
    )
    if written:
        await bump_chunk_version(user_id)
    return written


async def delete_doc_chunks(*, user_id: str, doc_id: str) -> int:
    """Delete ALL chunks for ``(user_id, doc_id)``. Returns the count
    of rows deleted. Used for re-index (atomic replace) and the
    explicit DELETE endpoint."""
    keys_to_delete: list[dict[str, str]] = []
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        last_key: dict[str, Any] | None = None
        while True:
            request: dict[str, Any] = {
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :sk_prefix)",
                "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
                "ExpressionAttributeValues": {
                    ":pk": _user_pk(user_id),
                    ":sk_prefix": _chunk_sk_prefix(doc_id),
                },
                "ProjectionExpression": "PK, SK",
            }
            if last_key is not None:
                request["ExclusiveStartKey"] = last_key
            response = await table.query(**request)
            for item in response.get("Items", []):
                keys_to_delete.append({"PK": item["PK"], "SK": item["SK"]})
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break

        if not keys_to_delete:
            return 0

        # Batch the deletes in pages of 25.
        client = ddb.meta.client
        table_name = _table_name()
        deleted = 0
        for i in range(0, len(keys_to_delete), _BATCH_WRITE_LIMIT):
            batch_keys = keys_to_delete[i : i + _BATCH_WRITE_LIMIT]
            request_items = {
                table_name: [{"DeleteRequest": {"Key": k}} for k in batch_keys],
            }
            attempts = 0
            while request_items.get(table_name):
                attempts += 1
                if attempts > 5:
                    raise RuntimeError(
                        "BatchWriteItem could not drain deletes after 5 retries",
                    )
                response = await client.batch_write_item(RequestItems=request_items)
                request_items = response.get("UnprocessedItems") or {}
            deleted += len(batch_keys)

    log.info(
        "rag_chunks_deleted",
        user_id=user_id,
        doc_id=doc_id,
        chunks_deleted=deleted,
    )
    if deleted:
        await bump_chunk_version(user_id)
    return deleted


async def user_has_chunks(user_id: str) -> bool:
    """Cheap existence probe — does the user have ANY indexed chunk?

    Query with ``Limit=1`` + a key-only projection so we read one tiny
    row instead of pulling the whole corpus. Used to decide whether a
    chat turn should enable document retrieval at all — a user with no
    documents shouldn't pay the embed + search round-trip (or have
    Claude offered a tool that can only ever return nothing)."""
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        response = await table.query(
            KeyConditionExpression="#pk = :pk AND begins_with(#sk, :sk_prefix)",
            ExpressionAttributeNames={"#pk": "PK", "#sk": "SK"},
            ExpressionAttributeValues={
                ":pk": _user_pk(user_id),
                ":sk_prefix": "CHUNK#",
            },
            ProjectionExpression="PK",
            Limit=1,
        )
        return bool(response.get("Items"))


async def user_has_chunks_for_docs(user_id: str, doc_ids: list[str]) -> bool:
    """Existence probe scoped to specific doc ids — returns True as soon as
    one chunk for any of ``doc_ids`` is found.

    Used to wait out the async RAG-index window: Java's document-process
    endpoint fires chunk+embed fire-and-forget, so a freshly attached doc
    can exist (text extracted) seconds before its CHUNK# rows land. Polling
    this lets the chat turn ground on the FIRST question instead of missing.
    Key-only projection (docId) keeps each page light."""
    if not doc_ids:
        return False
    wanted = set(doc_ids)
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        last_key: dict[str, Any] | None = None
        while True:
            request: dict[str, Any] = {
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :sk_prefix)",
                "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
                "ExpressionAttributeValues": {
                    ":pk": _user_pk(user_id),
                    ":sk_prefix": "CHUNK#",
                },
                "ProjectionExpression": "docId",
            }
            if last_key is not None:
                request["ExclusiveStartKey"] = last_key
            response = await table.query(**request)
            for item in response.get("Items", []):
                if item.get("docId") in wanted:
                    return True
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return False


async def query_chunks_for_user(
    user_id: str,
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Return all chunks for the user, optionally filtered to a doc-id
    subset. Pulls full rows including the embedding vector.

    For users with hundreds of chunks this returns hundreds of rows
    holding 1024 floats each — memory footprint ~4 KB per chunk.
    At the current pre-launch scale (3 users, < 100 chunks each)
    this is fine. The DDB scan cost is the read units; per-call
    cost is bounded.
    """
    chunks: list[dict[str, Any]] = []
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        last_key: dict[str, Any] | None = None
        while True:
            request: dict[str, Any] = {
                "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :sk_prefix)",
                "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
                "ExpressionAttributeValues": {
                    ":pk": _user_pk(user_id),
                    ":sk_prefix": "CHUNK#",
                },
            }
            if last_key is not None:
                request["ExclusiveStartKey"] = last_key
            response = await table.query(**request)
            for item in response.get("Items", []):
                if doc_ids and item.get("docId") not in doc_ids:
                    continue
                chunks.append(
                    {
                        "user_id": item.get("userId", user_id),
                        "doc_id": item["docId"],
                        "chunk_idx": int(item["chunkIdx"]),
                        "content": item["content"],
                        "embedding": _decimals_to_floats(item["embedding"]),
                        "token_count": int(item["tokenCount"]),
                        "start_offset": int(item["startOffset"]),
                        "end_offset": int(item["endOffset"]),
                    },
                )
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break

    return chunks


# ---------------------------------------------------------------------------
# Warm per-user vector matrix (Wave 2c)
# ---------------------------------------------------------------------------
# Brute-force search re-reads ALL of a user's chunk rows (hundreds of 1024-float
# vectors) from DynamoDB on every grounding turn. Cache the matrix in-process,
# keyed by a per-user version counter so it invalidates the instant chunks
# change — even when the change happens in the OTHER Lambda (the video-worker
# also indexes), because the version row is shared in DynamoDB and a cheap
# read. A wall-time TTL backstops the rare case where a version bump failed.
_CHUNK_VERSION_SK = "CHUNK_VERSION"
_MATRIX_CACHE: OrderedDict[str, tuple[int, float, list[dict[str, Any]]]] = OrderedDict()
_MATRIX_CACHE_MAX_USERS = 64
_MATRIX_TTL_SECONDS = 300


async def get_chunk_version(user_id: str) -> int:
    """Monotonic per-user chunk version (0 when never written). Cheap: one
    tiny row vs the whole vector matrix."""
    try:
        row = await _kv_get_item(_user_pk(user_id), _CHUNK_VERSION_SK)
    except Exception:
        return 0
    if not row:
        return 0
    try:
        return int(row.get("v") or 0)
    except (TypeError, ValueError):
        return 0


async def bump_chunk_version(user_id: str) -> None:
    """Atomically advance the per-user chunk version so warm matrix caches in
    ANY container invalidate on the next search. Best-effort — a failed bump
    only risks briefly stale cache (bounded by the TTL backstop), never a
    write failure."""
    try:
        await _kv_update_item(
            _user_pk(user_id),
            _CHUNK_VERSION_SK,
            update_expression="ADD #v :one",
            expression_attribute_names={"#v": "v"},
            expression_attribute_values={":one": 1},
        )
    except Exception:
        log.warning("rag_chunk_version_bump_failed", user_id=user_id, exc_info=True)


async def query_chunks_for_user_cached(
    user_id: str,
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """``query_chunks_for_user`` fronted by the warm per-user matrix cache.

    Always loads the FULL matrix (the underlying query does too — ``doc_ids``
    is a post-filter), caches it by version + timestamp, and applies the
    ``doc_ids`` filter in Python. Callers MUST treat the returned chunk dicts
    as read-only (the all-docs result is the cached object itself)."""
    version = await get_chunk_version(user_id)
    now = time.time()
    cached = _MATRIX_CACHE.get(user_id)
    if cached is not None and cached[0] == version and (now - cached[1]) < _MATRIX_TTL_SECONDS:
        full = cached[2]
        _MATRIX_CACHE.move_to_end(user_id)
    else:
        full = await query_chunks_for_user(user_id)
        _MATRIX_CACHE[user_id] = (version, now, full)
        _MATRIX_CACHE.move_to_end(user_id)
        while len(_MATRIX_CACHE) > _MATRIX_CACHE_MAX_USERS:
            _MATRIX_CACHE.popitem(last=False)
    if doc_ids:
        wanted = set(doc_ids)
        return [c for c in full if c["doc_id"] in wanted]
    return full


def _now_ms() -> int:
    return int(time.time() * 1000)


__all__ = [
    "bump_chunk_version",
    "delete_doc_chunks",
    "get_chunk_version",
    "query_chunks_for_user",
    "query_chunks_for_user_cached",
    "write_chunks",
]
