"""Async DynamoDB single-table client.

HearQA uses a single-table DynamoDB design — every row carries
``PK`` (partition key, e.g. ``USER#<userId>``) and ``SK`` (sort key,
prefixed with the entity type: ``MSG#<sessionId>#<timestamp>#<tie>``,
``SUMMARY#<sessionId>``, ``VIDEO_JOB#<jobId>``, etc.). Java
O backend Java (apagado em 2026-12) era quem escrevia a maior parte; este
module gives the Python service a thin async wrapper for the read
paths + the narrow partial-write paths the AI migrations need.

Write discipline (very important):

  - When a row has multiple writers across services, NEVER write the
    whole row via ``put_item``. Always use ``update_item`` with an
    explicit ``UpdateExpression`` that names ONLY the attributes
    this service owns. Java's PiiRedactor /
    SessionSummaryRepository writes other fields on the same row;
    overwriting them with a full ``put_item`` would silently corrupt
    the share-page lifecycle (shareableHash, pngS3Key, viewCount).
  - Use ``ConditionExpression`` to prevent races where both writers
    create the row simultaneously.
  - Atomic counters use ``ADD`` in ``UpdateExpression``; never read-
    modify-write.

The shared table name comes from the ``DYNAMODB_TABLE_NAME`` env var
(defaults to ``HearQA`` for parity with Java).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path
from typing import Any

import aioboto3
from botocore.exceptions import ClientError

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.local_store import local_store_path

log = get_logger(__name__)

# THE attribute DynamoDB evicts on. Declared once here, and asserted against
# terraform by `tests/test_ttl_attribute_contract.py`.
#
# It must match `hearqa-terraform/modules/dynamodb/mainl.tf`:
#     ttl { attribute_name = "ttl" }
#
# WHY THIS EXISTS
# ===============
# A TTL attribute name is a CONTRACT BETWEEN TWO FILES that nothing checked.
# Terraform said `ttl`; `iptv/cache.py` wrote `ttlSeconds` under the comment
# "DynamoDB TTL auto-evicts when ttlSeconds passes" — which is false. Writing
# an attribute DynamoDB is not configured for is not an error, not a warning,
# and not a test failure. It is simply a row that never expires.
#
# Measured on production before the fix: 314,227 stranded EPG rows, 42% of the
# table's items and 65% of its bytes, every one a TV programme that had already
# finished and that no code path read. They accumulated silently for months.
#
# So the name is written in ONE place and used through ONE helper. A caller
# cannot spell it wrong, because a caller never spells it at all.
TTL_ATTRIBUTE = "ttl"


def ttl_attrs(expires_at: int | float) -> dict[str, int]:
    """`{"ttl": <epoch seconds>}` — the eviction stamp, spelled correctly.

    Use this for every row that should expire. Pass an ABSOLUTE epoch second,
    not a duration.

    Rows that must NEVER expire simply omit it: the song identity stores do
    exactly that, because a resolved song is a fact whose only invalidation is
    a playback failure, not the passage of time.
    """
    return {TTL_ATTRIBUTE: int(expires_at)}


def _table_name() -> str:
    return os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")


def _session() -> aioboto3.Session:
    return aioboto3.Session(region_name=get_settings().aws_region)


# --- Shared, long-lived DynamoDB resource ------------------------------------
# Creating a resource PER CALL (the old `async with _session().resource(...)`
# pattern) re-ran credential resolution + TLS/endpoint setup on EVERY operation —
# ~0.7s of pure overhead per read/write. On DDB-heavy paths (the owned-catalog
# indexer does 2+ ops/title; every chat/memory/RAG read) that dominated wall time.
# One resource per container/event-loop, reused for the process's life, cuts that
# to a few ms. Lazily created inside the running loop and re-created if the loop it
# was bound to has been closed (keeps standalone scripts + Lambda both correct).
_ddb_ctx: Any = None
_ddb_resource: Any = None
_ddb_table: Any = None
_ddb_loop: asyncio.AbstractEventLoop | None = None
_ddb_lock = asyncio.Lock()


async def _resource() -> Any:
    global _ddb_ctx, _ddb_resource, _ddb_table, _ddb_loop

    # ⚠️ O BANCO LOCAL ENTRA AQUI *E* EM `_table()`, e os dois são necessários.
    # `get_items` usa `batch_get_item` direto no RECURSO, sem passar por
    # `_table()` — remendar só a tabela deixaria essa função falando com uma
    # AWS que não existe mais, e como os chamadores dela falham abertos, o
    # sintoma seria cache frio, nunca um erro. Ver `shared/local_store`.
    if (caminho := local_store_path()) is not None:
        return _recurso_local(caminho, _table_name())

    loop = asyncio.get_running_loop()
    if _ddb_resource is not None and _ddb_loop is loop:
        return _ddb_resource
    async with _ddb_lock:
        if _ddb_resource is not None and _ddb_loop is loop:
            return _ddb_resource
        # Bound to a different (dead) loop, or first use → (re)create.
        _ddb_ctx = _session().resource("dynamodb")
        _ddb_resource = await _ddb_ctx.__aenter__()
        _ddb_table = None
        _ddb_loop = loop
    return _ddb_resource


async def close_resource() -> None:
    """Release the cached DynamoDB resource and its HTTP session.

    Production never needs this — the resource is meant to outlive every
    request and is discarded with the container. Tests do: pytest gives each
    async test its own event loop, so the resource bound to the previous
    loop is abandoned rather than closed, and aiohttp's finaliser emits an
    "Unclosed client session" ResourceWarning. pytest escalates that to a
    failure, which is why two iptv tests failed only when run after a test
    that had touched DynamoDB — the leak came from the earlier test.

    Safe to call when nothing is open, and never raises: a failure here
    would mask the test result it is meant to keep clean.
    """
    global _ddb_ctx, _ddb_resource, _ddb_table, _ddb_loop
    ctx = _ddb_ctx
    _ddb_ctx = _ddb_resource = _ddb_table = _ddb_loop = None
    if ctx is None:
        return
    try:
        await ctx.__aexit__(None, None, None)
    except Exception:
        # The loop it was bound to may already be closed; the point is to
        # drop the reference, which happened above.
        pass


@lru_cache(maxsize=4)
def _recurso_local(caminho: Path, nome_tabela: str) -> Any:
    """O recurso/tabela local, UM por arquivo.

    ⚠️ CACHEADO, E A RAZÃO É CORREÇÃO, não velocidade: cada `LocalTable` abre
    conexões SQLite por thread e aplica o esquema. Construir um novo a cada
    chamada vazaria descritores de arquivo num pipeline que faz centenas de
    leituras por estação.
    """
    from hearqa_ai.shared.local_store.sqlite_table import (
        LocalResource,
        LocalTable,
    )

    log.info("local_store_em_uso", caminho=str(caminho), tabela=nome_tabela)
    return LocalResource(LocalTable(caminho), nome_tabela)


async def _table() -> Any:
    # O ponto de enxerto do banco local. Escolhido porque o `conftest.py` já
    # havia provado que é o único que nenhum estilo de import contorna: 34
    # módulos fazem `from ... import put_item`, ligando a função no namespace
    # deles em tempo de import.
    if (caminho := local_store_path()) is not None:
        return await _recurso_local(caminho, _table_name()).Table(_table_name())

    global _ddb_table
    res = await _resource()
    if _ddb_table is None:
        _ddb_table = await res.Table(_table_name())
    return _ddb_table


async def get_item(pk: str, sk: str, *, consistent: bool = False) -> dict[str, Any] | None:
    """Read one row by exact PK + SK. Returns the dict the row was
    serialised as, with attribute keys preserved verbatim (PascalCase
    on the Java side — matches ``@DynamoDbAttribute`` annotations).
    Returns ``None`` when the row does not exist.

    ``consistent=True`` requests a strongly-consistent read — use it for
    read-after-write paths where eventual-consistency lag would surface
    stale data (e.g. re-opening a project right after editing it).
    """
    table = await _table()
    try:
        response = await table.get_item(
            Key={"PK": pk, "SK": sk}, ConsistentRead=consistent
        )
    except ClientError as exc:
        log.exception(
            "ddb_get_item_failed",
            table=_table_name(),
            pk=pk,
            sk=sk,
            error_code=exc.response.get("Error", {}).get("Code"),
        )
        raise
    return response.get("Item")


async def query_by_pk_with_sk_prefix(
    pk: str,
    sk_prefix: str,
    *,
    scan_forward: bool = True,
    limit: int | None = None,
    consistent: bool = False,
    attributes: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Query all rows for a partition key whose SK starts with the
    given prefix. Pages internally — the returned list contains every
    matching row regardless of the 1 MB page boundary.

    ``scan_forward=True`` (default) returns ascending SK order which is
    chronological for our MSG#/VIDEO_JOB# patterns since they pad
    timestamps to 19 digits.

    ``limit`` caps the TOTAL items returned; pagination stops as soon
    as the cap is hit.

    ``attributes`` projects only the named fields. Read cost is billed on
    BYTES SCANNED, so pulling whole rows to read one field is pure waste —
    the radio's don't-repeat lookup reads up to 400 rows purely to collect
    ``envId``, which is ~10 RRU as a full read versus ~1 projected. Names are
    passed through ExpressionAttributeNames so a reserved word (``ttl``,
    ``name``…) can be projected safely.
    """
    items: list[dict[str, Any]] = []
    last_evaluated_key: dict[str, Any] | None = None

    table = await _table()
    while True:
        # UM PREFIXO VAZIO É A PARTIÇÃO INTEIRA, e tem de ser expresso pela
        # AUSÊNCIA da condição. `begins_with(SK, "")` é semanticamente "tudo",
        # mas o DynamoDB o REJEITA: "the AttributeValue for a key attribute
        # cannot contain an empty string value".
        #
        # Isto custou um bug real e instrutivo: `purge_old_versions` passava ""
        # para varrer todos os pools, sete testes unitários passavam (o duplo
        # não valida nada), e contra a tabela real a chamada levantava — dentro
        # de um `except` que devolve 0. A limpeza teria reportado saúde e
        # apagado nada, para sempre.
        key_cond = "#pk = :pk"
        values: dict[str, Any] = {":pk": pk}
        if sk_prefix:
            key_cond += " AND begins_with(#sk, :sk_prefix)"
            values[":sk_prefix"] = sk_prefix

        request: dict[str, Any] = {
            "KeyConditionExpression": key_cond,
            "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
            "ExpressionAttributeValues": values,
            "ScanIndexForward": scan_forward,
            "ConsistentRead": consistent,
        }
        if not sk_prefix:
            # `#sk` fica órfão sem a condição, e o DDB rejeita um nome
            # declarado e não usado.
            request["ExpressionAttributeNames"].pop("#sk")
        if attributes:
            # Alias every name: DDB rejects reserved words in a raw
            # ProjectionExpression, and the caller shouldn't have to know
            # which of its fields happen to be reserved.
            aliases = {f"#p{i}": name for i, name in enumerate(attributes)}
            request["ProjectionExpression"] = ", ".join(aliases)
            request["ExpressionAttributeNames"].update(aliases)
        if last_evaluated_key is not None:
            request["ExclusiveStartKey"] = last_evaluated_key
        if limit is not None:
            # DDB Limit is per-page; we still pull pages until total cap.
            request["Limit"] = min(1000, limit - len(items))

        try:
            response = await table.query(**request)
        except ClientError as exc:
            log.exception(
                "ddb_query_failed",
                table=_table_name(),
                pk=pk,
                sk_prefix=sk_prefix,
                error_code=exc.response.get("Error", {}).get("Code"),
            )
            raise

        for item in response.get("Items", []):
            items.append(item)
            if limit is not None and len(items) >= limit:
                return items

        last_evaluated_key = response.get("LastEvaluatedKey")
        if not last_evaluated_key:
            break

    return items


async def iter_by_pk_with_sk_prefix(
    pk: str,
    sk_prefix: str,
    *,
    scan_forward: bool = True,
) -> AsyncIterator[dict[str, Any]]:
    """Lazy variant of :func:`query_by_pk_with_sk_prefix`. Useful when
    the caller wants to stop reading after some condition (e.g. the
    500-summary-per-user cap path)."""
    last_evaluated_key: dict[str, Any] | None = None

    table = await _table()
    while True:
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :sk_prefix)",
            "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
            "ExpressionAttributeValues": {":pk": pk, ":sk_prefix": sk_prefix},
            "ScanIndexForward": scan_forward,
        }
        if last_evaluated_key is not None:
            request["ExclusiveStartKey"] = last_evaluated_key

        response = await table.query(**request)
        for item in response.get("Items", []):
            yield item

        last_evaluated_key = response.get("LastEvaluatedKey")
        if not last_evaluated_key:
            break


async def update_item(
    pk: str,
    sk: str,
    *,
    update_expression: str,
    expression_attribute_names: dict[str, str] | None = None,
    expression_attribute_values: dict[str, Any] | None = None,
    condition_expression: str | None = None,
) -> dict[str, Any] | None:
    """Partial-write helper. Use this for every multi-writer row so we
    only touch attributes we own.

    Returns the updated item's full attribute set (``ReturnValues=ALL_NEW``)
    or ``None`` when the condition expression fires (item not updated).
    """
    table = await _table()
    request: dict[str, Any] = {
        "Key": {"PK": pk, "SK": sk},
        "UpdateExpression": update_expression,
        "ReturnValues": "ALL_NEW",
    }
    if expression_attribute_names:
        request["ExpressionAttributeNames"] = expression_attribute_names
    if expression_attribute_values:
        request["ExpressionAttributeValues"] = expression_attribute_values
    if condition_expression:
        request["ConditionExpression"] = condition_expression

    try:
        response = await table.update_item(**request)
    except ClientError as exc:
        error_code = exc.response.get("Error", {}).get("Code")
        if error_code == "ConditionalCheckFailedException":
            log.info(
                "ddb_update_condition_failed",
                table=_table_name(),
                pk=pk,
                sk=sk,
            )
            return None
        log.exception(
            "ddb_update_failed",
            table=_table_name(),
            pk=pk,
            sk=sk,
            error_code=error_code,
        )
        raise
    return response.get("Attributes")


async def put_item(pk: str, sk: str, attributes: dict[str, Any]) -> None:
    """Full-row write — ONLY for rows that have a single writer.

    Use this for the Adi-owned row types (CHAT#, CHAT_MSG#, PROJECT#,
    USER_MEMORY#) that no other service writes. Multi-writer rows
    (SESSION#, SUMMARY#, USER_DOCUMENT#) MUST keep using
    :func:`update_item` with explicit attribute names so we never
    clobber attributes the Java side owns.
    """
    item = {"PK": pk, "SK": sk, **attributes}
    table = await _table()
    try:
        await table.put_item(Item=item)
    except ClientError as exc:
        log.exception(
            "ddb_put_item_failed",
            table=_table_name(),
            pk=pk,
            sk=sk,
            error_code=exc.response.get("Error", {}).get("Code"),
        )
        raise


async def get_items(
    keys: list[tuple[str, str]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Batch-read many rows by (PK, SK) in one round-trip per 100 keys.

    Returns a dict keyed by ``(pk, sk)`` containing only the rows that
    exist (missing keys are simply absent). Far cheaper than N
    :func:`get_item` calls — used by the verdict caches (oEmbed / IPTV
    health) that look up dozens of ids at once. De-dups input keys and
    drains ``UnprocessedKeys`` with a bounded retry loop. Never partial-
    fails silently: a ClientError propagates so the caller can fall open.
    """
    unique = list(dict.fromkeys(keys))  # preserve order, drop dupes
    if not unique:
        return {}

    result: dict[tuple[str, str], dict[str, Any]] = {}
    table_name = _table_name()
    ddb = await _resource()
    for start in range(0, len(unique), 100):
        chunk = unique[start : start + 100]
        request: dict[str, Any] = {
            table_name: {"Keys": [{"PK": pk, "SK": sk} for pk, sk in chunk]}
        }
        attempts = 0
        while request:
            try:
                response = await ddb.batch_get_item(RequestItems=request)
            except ClientError as exc:
                log.exception(
                    "ddb_batch_get_failed",
                    table=table_name,
                    count=len(chunk),
                    error_code=exc.response.get("Error", {}).get("Code"),
                )
                raise
            for item in response.get("Responses", {}).get(table_name, []):
                result[(item["PK"], item["SK"])] = item
            request = response.get("UnprocessedKeys") or {}
            attempts += 1
            if attempts >= 8:  # safety: stop draining after a few rounds
                break
    return result


async def put_items(items: list[dict[str, Any]]) -> None:
    """Batch-write many single-writer rows. Each item MUST already carry
    its ``PK`` + ``SK``. Uses ``batch_writer`` which auto-chunks (25/req)
    and retries ``UnprocessedItems``. Same single-writer discipline as
    :func:`put_item` — never use for multi-writer rows.
    """
    if not items:
        return
    table = await _table()
    try:
        async with table.batch_writer() as batch:
            for item in items:
                await batch.put_item(Item=item)
    except ClientError as exc:
        log.exception(
            "ddb_batch_write_failed",
            table=_table_name(),
            count=len(items),
            error_code=exc.response.get("Error", {}).get("Code"),
        )
        raise


async def delete_item(pk: str, sk: str) -> None:
    """Best-effort delete. Raises on ClientError so callers can log /
    surface; missing item is NOT an error (DynamoDB's delete_item is
    idempotent)."""
    table = await _table()
    try:
        await table.delete_item(Key={"PK": pk, "SK": sk})
    except ClientError as exc:
        log.exception(
            "ddb_delete_failed",
            table=_table_name(),
            pk=pk,
            sk=sk,
            error_code=exc.response.get("Error", {}).get("Code"),
        )
        raise


__all__ = [
    "delete_item",
    "get_item",
    "get_items",
    "iter_by_pk_with_sk_prefix",
    "put_item",
    "put_items",
    "query_by_pk_with_sk_prefix",
    "update_item",
]
