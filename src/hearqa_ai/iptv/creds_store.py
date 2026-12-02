"""Encrypted storage for Xtream provider credentials.

The password is the user's paid IPTV subscription secret. We store it encrypted
at the application layer (defense in depth on top of DynamoDB's at-rest
encryption) so a table dump / mis-scoped read never exposes a plaintext
password. Only the host/port/username/scheme are stored in the clear (they're
needed to derive URLs and are not secret on their own).

Crypto: AWS KMS direct ``Encrypt``/``Decrypt`` of the (small) password using the
``hearqa-xtream-creds`` CMK. The plaintext key never leaves KMS; the Lambda role
holds a kms:Encrypt/Decrypt grant (terraform). When ``xtream_kms_key_id`` is not
configured we REFUSE to store rather than silently persist a plaintext password —
the connect endpoint surfaces a clean "not available yet" error.

DynamoDB schema (shares the main table):
    PK = IPTV#USER#{user_id}   SK = XTREAM#{source_id}
        host, port, username, scheme, encPassword (base64 KMS blob), createdAt
"""

from __future__ import annotations

import asyncio
import base64
import os
import time
from dataclasses import dataclass
from typing import Any

import aioboto3

from hearqa_ai.config import get_settings
from hearqa_ai.iptv.stalker import StalkerCreds
from hearqa_ai.iptv.xtream import XtreamCreds, XtreamError
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import dynamodb as ddb_shared

log = get_logger(__name__)

# Encryption context binds a ciphertext to its purpose — KMS refuses to decrypt a
# blob produced for a different context, so a password blob can't be replayed
# elsewhere even with the same key. Each secret type gets its own context so an
# Xtream-password blob can't be decrypted as a Stalker-MAC blob or vice-versa.
_ENC_CONTEXT = {"purpose": "hearqa-xtream-creds"}
_STALKER_ENC_CONTEXT = {"purpose": "hearqa-stalker-creds"}


def _table_name() -> str:
    return os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")


def _session() -> aioboto3.Session:
    return aioboto3.Session(region_name=get_settings().aws_region)


def _xtream_sk(source_id: str) -> str:
    return f"XTREAM#{source_id}"


def _stalker_sk(source_id: str) -> str:
    return f"STALKER#{source_id}"


def _key_id() -> str:
    key = get_settings().xtream_kms_key_id
    if not key:
        raise XtreamError(
            "Provider login isn't available yet — please try again shortly."
        )
    return key


# --- Cliente KMS compartilhado ------------------------------------------------
# Mesmo desenho (e mesma razão) do recurso DynamoDB em `shared/dynamodb.py`: a
# PRIMEIRA chamada de uma conexão paga resolução de credenciais + TLS, e abrir
# uma por chamada joga isso fora todas as vezes. Medido contra a us-east-1:
#
#     conexão nova por chamada    623 / 338 / 339 ms
#     conexão reutilizada         345 / 106 / 105 ms
#
# `get_creds` decifra a senha em TODA requisição de lista de canais — a mesma
# rota que o fundador relatou lenta —, então eram ~230 ms por requisição gastos
# em aperto de mão.
#
# ⚠️ PRESO AO EVENT LOOP QUE O CRIOU, como o recurso do DynamoDB: um cliente
# guardado num módulo sobrevive ao loop, e um loop novo (o que `asyncio.run` faz,
# e o que a suíte faz por teste) receberia um cliente amarrado a um loop morto —
# falha obscura, longe daqui, dentro do aiohttp.
_kms_ctx: Any = None
_kms_client: Any = None
_kms_loop: asyncio.AbstractEventLoop | None = None
_kms_lock = asyncio.Lock()


async def _kms() -> Any:
    global _kms_ctx, _kms_client, _kms_loop
    loop = asyncio.get_running_loop()
    if _kms_client is not None and _kms_loop is loop:
        return _kms_client
    async with _kms_lock:
        if _kms_client is not None and _kms_loop is loop:
            return _kms_client
        _kms_ctx = _session().client("kms")
        _kms_client = await _kms_ctx.__aenter__()
        _kms_loop = loop
    return _kms_client


async def close_kms() -> None:
    """Libera o cliente KMS. Produção nunca precisa — ele deve sobreviver a toda
    requisição e morre com o contêiner. Os testes precisam: o pytest dá um event
    loop novo por teste, então o cliente do loop anterior seria abandonado em vez
    de fechado, e o aiohttp emite "Unclosed client session" — que o pytest
    escala para falha. Mesmo motivo (e mesma forma) do `close_resource` de
    `shared/dynamodb.py`, que o `conftest.py` já chama."""
    global _kms_ctx, _kms_client, _kms_loop
    ctx = _kms_ctx
    _kms_ctx = _kms_client = _kms_loop = None
    if ctx is None:
        return
    try:
        await ctx.__aexit__(None, None, None)
    except Exception:
        # O loop pode já estar fechado; o que importa é ter soltado a
        # referência acima.
        pass


async def _encrypt(plaintext: str, context: dict[str, str] = _ENC_CONTEXT) -> str:
    kms = await _kms()
    resp = await kms.encrypt(
        KeyId=_key_id(),
        Plaintext=plaintext.encode("utf-8"),
        EncryptionContext=context,
    )
    return base64.b64encode(resp["CiphertextBlob"]).decode("ascii")


async def _decrypt(blob_b64: str, context: dict[str, str] = _ENC_CONTEXT) -> str:
    blob = base64.b64decode(blob_b64)
    kms = await _kms()
    resp = await kms.decrypt(
        CiphertextBlob=blob,
        EncryptionContext=context,
    )
    return resp["Plaintext"].decode("utf-8")


@dataclass(slots=True)
class StoredXtream:
    source_id: str
    host: str
    port: int
    username: str
    scheme: str
    created_at: int


async def put_creds(
    user_id: str, source_id: str, creds: XtreamCreds,
) -> None:
    """Encrypt the password and persist the credential row (idempotent upsert)."""
    enc = await _encrypt(creds.password)
    item: dict[str, Any] = {
        "PK": f"IPTV#USER#{user_id}",
        "SK": _xtream_sk(source_id),
        "host": creds.host,
        "port": creds.port,
        "username": creds.username,
        "scheme": creds.scheme,
        "encPassword": enc,
        "createdAt": int(time.time()),
    }
    table = await ddb_shared._table()
    await table.put_item(Item=item)
    log.info("xtream_creds_stored", user_id=user_id, source_id=source_id)


async def get_creds(user_id: str, source_id: str) -> XtreamCreds | None:
    """Load + decrypt a stored credential. Returns None if not found."""
    table = await ddb_shared._table()
    resp = await table.get_item(
        Key={"PK": f"IPTV#USER#{user_id}", "SK": _xtream_sk(source_id)}
    )
    item = resp.get("Item")
    if not item or not item.get("encPassword"):
        return None
    password = await _decrypt(str(item["encPassword"]))
    return XtreamCreds(
        host=str(item.get("host") or ""),
        port=int(item.get("port") or 80),
        username=str(item.get("username") or ""),
        password=password,
        scheme=str(item.get("scheme") or "http"),
    )


async def delete_creds(user_id: str, source_id: str) -> None:
    """Remove a stored credential row (called on source delete)."""
    table = await ddb_shared._table()
    await table.delete_item(
        Key={"PK": f"IPTV#USER#{user_id}", "SK": _xtream_sk(source_id)}
    )


# --- Stalker / Ministra portal creds -----------------------------------------
# Same defense-in-depth as Xtream, but the SECRET is the MAC address (the box
# identity a portal authorizes), not a password. portal_url is stored in the clear
# (needed to reach the portal, not secret on its own); the MAC is KMS-encrypted
# under a stalker-specific context so it can't be replayed as an Xtream blob.
#   PK = IPTV#USER#{user_id}   SK = STALKER#{source_id}
#       portalUrl, encMac (base64 KMS blob), createdAt

async def put_stalker_creds(user_id: str, source_id: str, creds: StalkerCreds) -> None:
    """Encrypt the MAC and persist the Stalker credential row (idempotent upsert)."""
    enc = await _encrypt(creds.mac, _STALKER_ENC_CONTEXT)
    item: dict[str, Any] = {
        "PK": f"IPTV#USER#{user_id}",
        "SK": _stalker_sk(source_id),
        "portalUrl": creds.portal_url,
        "encMac": enc,
        "createdAt": int(time.time()),
    }
    table = await ddb_shared._table()
    await table.put_item(Item=item)
    log.info("stalker_creds_stored", user_id=user_id, source_id=source_id)


async def get_stalker_creds(user_id: str, source_id: str) -> StalkerCreds | None:
    """Load + decrypt a stored Stalker credential. Returns None if not found."""
    table = await ddb_shared._table()
    resp = await table.get_item(
        Key={"PK": f"IPTV#USER#{user_id}", "SK": _stalker_sk(source_id)}
    )
    item = resp.get("Item")
    if not item or not item.get("encMac"):
        return None
    mac = await _decrypt(str(item["encMac"]), _STALKER_ENC_CONTEXT)
    return StalkerCreds(portal_url=str(item.get("portalUrl") or ""), mac=mac)


async def delete_stalker_creds(user_id: str, source_id: str) -> None:
    """Remove a stored Stalker credential row (called on source delete)."""
    table = await ddb_shared._table()
    await table.delete_item(
        Key={"PK": f"IPTV#USER#{user_id}", "SK": _stalker_sk(source_id)}
    )


__all__ = [
    "StoredXtream",
    "delete_creds",
    "delete_stalker_creds",
    "get_creds",
    "get_stalker_creds",
    "put_creds",
    "put_stalker_creds",
]
