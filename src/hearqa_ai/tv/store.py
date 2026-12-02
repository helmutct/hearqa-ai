"""DynamoDB store for TV device-flow pairing (shares the main HearQA table).

    PK = TVPAIR#{user_code}           SK = META   (ephemeral, ~10min TTL)
        {deviceCode, status, approvedSub, approvedEmail, createdAt, ttlSeconds}
    PK = TVPAIR#DEVICE#{device_code}  SK = META   (poll-lookup pointer, same TTL)
        {userCode, ttlSeconds}
    PK = TVDEVICE#{device_id}         SK = META   (durable — a bound TV)
        {boundSub, boundEmail, refreshHash, label, createdAt, lastSeenAt}

Security: ``user_code`` is short + single-use + TTL'd (so a brute-forcer has a
tiny window); ``device_code`` is the long secret the TV polls with (so a guessed
user_code alone never yields tokens); approve requires an authenticated phone
JWT. Only the SHA-256 *hash* of the refresh token is stored at rest (mirrors the
"never persist the secret" rule for Xtream creds).
"""

from __future__ import annotations

import os
import time

import aioboto3
from botocore.exceptions import ClientError

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# A pairing code lives 10 minutes — long enough for the user to grab their phone,
# short enough that a guessed user_code is almost never live.
PAIR_TTL_SECONDS = 600

# Short-TTL presence: the TV pings /v1/tv/presence every ~60s while foregrounded and
# stamps `onlineUntil = now + this`. The phone reads it so "TV is awake" survives the
# two control sockets not being simultaneously live. A missed stop (TV yanked off)
# self-heals within this window. 120s = 2 heartbeats of slack.
PRESENCE_TTL_SECONDS = 120

# Per-account device pointers older than this (unseen) are pruned on the next pair so
# the phone's device list doesn't accumulate dead TVs and pick a wrong/offline id.
DEVICE_POINTER_STALE_SECONDS = 60 * 86400


def _table_name() -> str:
    return os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")


def _session() -> aioboto3.Session:
    return aioboto3.Session(region_name=get_settings().aws_region)


def _pair_pk(user_code: str) -> str:
    return f"TVPAIR#{user_code}"


def _device_ptr_pk(device_code: str) -> str:
    return f"TVPAIR#DEVICE#{device_code}"


def _device_pk(device_id: str) -> str:
    return f"TVDEVICE#{device_id}"


async def _get(table, pk: str) -> dict | None:
    resp = await table.get_item(Key={"PK": pk, "SK": "META"})
    return resp.get("Item")


async def get_account_locale(email: str) -> str | None:
    """Read the user's PreferredLanguage (e.g. "pt-BR") off the account row so the
    TV can match the language the user already chose in Adi. The User record is
    keyed PK = SK = USER#{email} (Java owns the row; we only read it)."""
    if not email or "@" not in email:
        return None
    pk = f"USER#{email}"
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        resp = await table.get_item(Key={"PK": pk, "SK": pk})
        item = resp.get("Item") or {}
    lang = item.get("PreferredLanguage")
    return str(lang) if lang else None


async def create_pairing(*, user_code: str, device_code: str, app: str = "tv") -> None:
    """Write the pending pairing + the device→user_code poll pointer (both TTL'd).

    ⚠️ `app` EXISTE PORQUE DOIS APPS COMPARTILHAM ESTE FLUXO e o destino final
    difere. O app de TV (`hearqa-tv`) e o de karaoke chamam o MESMO
    `/pair/start`, que devolvia sempre `.../portal/link-tv/` — e essa página
    redireciona para `/portal/karaoke/` ao aprovar. Relatado: *"escaneei o QR
    do app de TV, loguei, e me levou pra tela inicial do app de karaoke"*.

    O pareamento em si sempre funcionou nos dois; só o destino estava errado
    para um. Guardar quem pediu é o que permite a página decidir — nada no fluxo
    carregava essa informação.
    """
    now = int(time.time())
    ttl = now + PAIR_TTL_SECONDS
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        await table.put_item(Item={
            "PK": _pair_pk(user_code), "SK": "META",
            "deviceCode": device_code, "status": "pending",
            "approvedSub": None, "approvedEmail": None,
            "app": app,
            "createdAt": now, "ttl": ttl,
        })
        await table.put_item(Item={
            "PK": _device_ptr_pk(device_code), "SK": "META",
            "userCode": user_code, "ttl": ttl,
        })


async def approve_pairing(*, user_code: str, sub: str, email: str | None) -> str:
    """Bind an approving (authenticated) user to a pending pairing.

    Returns ``"approved"`` on success, ``"not_found"`` if the code is unknown or
    expired, or ``"already"`` if it was already approved/claimed."""
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        try:
            await table.update_item(
                Key={"PK": _pair_pk(user_code), "SK": "META"},
                UpdateExpression="SET #s = :approved, approvedSub = :sub, approvedEmail = :email",
                ConditionExpression="attribute_exists(PK) AND #s = :pending",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":approved": "approved", ":pending": "pending",
                    ":sub": sub, ":email": email,
                },
            )
            return "approved"
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                existing = await _get(table, _pair_pk(user_code))
                return "already" if existing else "not_found"
            raise


async def claim_pairing(*, device_code: str) -> dict | None:
    """The TV polls with its ``device_code``. If the pairing is approved AND not
    yet claimed, atomically mark it claimed (single-use) and return
    ``{"sub", "email"}``. Otherwise ``None`` (still pending / unknown / claimed)."""
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        ptr = await _get(table, _device_ptr_pk(device_code))
        if not ptr:
            return None
        user_code = str(ptr.get("userCode") or "")
        if not user_code:
            return None
        try:
            resp = await table.update_item(
                Key={"PK": _pair_pk(user_code), "SK": "META"},
                UpdateExpression="SET #s = :claimed",
                ConditionExpression="#s = :approved",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":claimed": "claimed", ":approved": "approved"},
                ReturnValues="ALL_OLD",
            )
            old = resp.get("Attributes") or {}
            return {
                "sub": str(old.get("approvedSub") or ""),
                "email": old.get("approvedEmail"),
            }
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None  # not approved yet, or already claimed
            raise


async def put_device(
    *, device_id: str, sub: str, email: str | None, refresh_hash: str, label: str,
) -> None:
    """Create/refresh the durable bound-TV record (stores only the refresh HASH),
    plus a per-account pointer row so the phone can LIST the user's paired TVs
    (PK = USER#{sub}, SK = TVDEVICE#{device_id}) — no GSI / table change needed."""
    now = int(time.time())
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        await table.put_item(Item={
            "PK": _device_pk(device_id), "SK": "META",
            "boundSub": sub, "boundEmail": email, "refreshHash": refresh_hash,
            "label": label[:80], "createdAt": now, "lastSeenAt": now,
        })
        if sub:
            await table.put_item(Item={
                "PK": f"USER#{sub}", "SK": f"TVDEVICE#{device_id}",
                "deviceId": device_id, "label": label[:80], "createdAt": now, "lastSeenAt": now,
            })
            await _prune_stale_pointers(table, sub, keep_device_id=device_id, now=now)


async def _prune_stale_pointers(table, sub: str, *, keep_device_id: str, now: int) -> None:
    """Delete per-account device pointers unseen for > DEVICE_POINTER_STALE_SECONDS so the
    phone doesn't pick a long-dead TV as `devices[0]`. Best-effort; never blocks pairing."""
    from boto3.dynamodb.conditions import Key
    try:
        resp = await table.query(
            KeyConditionExpression=Key("PK").eq(f"USER#{sub}") & Key("SK").begins_with("TVDEVICE#"),
        )
        cutoff = now - DEVICE_POINTER_STALE_SECONDS
        for it in resp.get("Items", []):
            did = str(it.get("deviceId") or "")
            if did and did != keep_device_id and int(it.get("lastSeenAt") or 0) < cutoff:
                await table.delete_item(Key={"PK": f"USER#{sub}", "SK": f"TVDEVICE#{did}"})
    except Exception:
        log.warning("tv_prune_pointers_failed", sub=sub[:8], exc_info=True)


async def forget_device(*, device_id: str, sub: str) -> bool:
    """Unbind a television from an account. Returns False if it was not theirs.

    WHY THIS HAS TO EXIST
    =====================
    A `device_id` is minted fresh on every pairing (`tv/router.py`), and the
    durable `TVDEVICE#` row is never deleted — so one physical television that
    has been reinstalled twice leaves three rows behind, and the owner's device
    list only ever grows. Pruning is 60-day and pointer-only, which never
    reaches the bound record.

    It is also the only way to revoke a TV: the refresh hash lives on that row,
    so deleting it is what stops a device that has left the house from
    refreshing its way back in.

    OWNER-CHECKED against `boundSub`. Without that check any signed-in account
    could unbind anyone's television by guessing an id.
    """
    if not device_id or not sub:
        return False
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        resp = await table.get_item(Key={"PK": _device_pk(device_id), "SK": "META"})
        row = resp.get("Item")
        if not row or str(row.get("boundSub") or "") != sub:
            return False
        await table.delete_item(Key={"PK": _device_pk(device_id), "SK": "META"})
        await table.delete_item(Key={"PK": f"USER#{sub}", "SK": f"TVDEVICE#{device_id}"})
    # The room's claim goes with the device. The party row itself is left
    # standing so guests already holding tokens are not cut off mid-song; what
    # dies is this television's ability to resume it.
    from hearqa_ai.party import store as party_store

    await party_store.forget_device_party(device_id)
    log.info("tv_device_forgotten", device_id=device_id[:8], sub=sub[:8])
    return True


async def list_user_devices(sub: str) -> list[dict]:
    """The TVs bound to this account — for the phone's 'control my TV' entry, so it
    can open the remote without re-scanning the QR. Reads the pointer rows."""
    if not sub:
        return []
    from boto3.dynamodb.conditions import Key
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        resp = await table.query(
            KeyConditionExpression=Key("PK").eq(f"USER#{sub}") & Key("SK").begins_with("TVDEVICE#"),
        )
    out: list[dict] = []
    for it in resp.get("Items", []):
        did = it.get("deviceId")
        if did:
            out.append({
                "device_id": str(did),
                "label": str(it.get("label") or "Smart TV"),
                "last_seen_at": int(it.get("lastSeenAt") or 0),
                "online_until": int(it.get("onlineUntil") or 0),
            })
    return out


async def touch_user_device(*, sub: str, device_id: str, label: str) -> None:
    """Upsert the per-account device pointer + bump lastSeenAt. Also BACKFILLS TVs
    that were paired before the pointer row existed, on their next token refresh."""
    if not sub:
        return
    now = int(time.time())
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        await table.put_item(Item={
            "PK": f"USER#{sub}", "SK": f"TVDEVICE#{device_id}",
            "deviceId": device_id, "label": (label or "Smart TV")[:80], "lastSeenAt": now,
        })


async def mark_online(*, device_id: str, sub: str, ttl: int = PRESENCE_TTL_SECONDS) -> None:
    """Stamp a short-TTL presence marker so the phone can tell the TV is AWAKE even when
    their control sockets aren't simultaneously live (that's why the Home 'sync' dot was
    stuck off / didn't auto-sync on power-on). `onlineUntil` is written on BOTH the durable
    device row and the per-account pointer row (the phone's `list_user_devices` reads the
    pointer → no extra read). `deviceId` is back-filled defensively so the pointer stays a
    valid list entry even if it predates presence."""
    now = int(time.time())
    online_until = now + max(30, ttl)
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        await table.update_item(
            Key={"PK": _device_pk(device_id), "SK": "META"},
            UpdateExpression="SET onlineUntil = :ou, lastSeenAt = :t",
            ExpressionAttributeValues={":ou": online_until, ":t": now},
        )
        if sub:
            await table.update_item(
                Key={"PK": f"USER#{sub}", "SK": f"TVDEVICE#{device_id}"},
                UpdateExpression=(
                    "SET onlineUntil = :ou, lastSeenAt = :t, "
                    "deviceId = if_not_exists(deviceId, :did)"
                ),
                ExpressionAttributeValues={":ou": online_until, ":t": now, ":did": device_id},
            )


async def get_device(device_id: str) -> dict | None:
    """The durable bound-TV record (for the refresh-token rotation path)."""
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        return await _get(table, _device_pk(device_id))


async def rotate_device_refresh(*, device_id: str, refresh_hash: str) -> None:
    """Replace the stored refresh hash + bump lastSeenAt (refresh rotation)."""
    now = int(time.time())
    async with _session().resource("dynamodb") as ddb:  # type: ignore[reportGeneralTypeIssues]
        table = await ddb.Table(_table_name())
        await table.update_item(
            Key={"PK": _device_pk(device_id), "SK": "META"},
            UpdateExpression="SET refreshHash = :h, lastSeenAt = :t",
            ExpressionAttributeValues={":h": refresh_hash, ":t": now},
        )
