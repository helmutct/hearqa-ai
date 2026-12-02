"""DynamoDB storage for karaoke parties.

Mirrors `tv/store.py` — same single-table pattern, same TTL discipline. A party
is short-lived by design, so every row expires on its own:

    PK = PARTY#{party_code}        SK = META  → partyId, ownerSub, codeEpoch, …
    PK = PARTY#ID#{party_id}       SK = META  → reverse pointer (code lookup)

The QUEUE is deliberately NOT here. It lives in the `PartySession` Durable
Object, which is single-threaded and transactional — the right shape for a
dozen phones mutating one list every few seconds, where DynamoDB would be a
read-modify-write race.
"""

from __future__ import annotations

import time

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

# THE ROOM NO LONGER EXPIRES.
#
# A room belongs to a television, and a television does not stop being itself
# overnight. Its code is printed on a screen in someone's living room; making
# that code die every 24h meant the owner re-paired constantly and a guest who
# came back next weekend found nothing.
#
# THE INVARIANT THIS REPLACES — read before reintroducing any room TTL. The rule
# was `PARTY_TTL >= router.GUEST_TOKEN_TTL_SECONDS`, and it is not arbitrary:
# the room was once 8h against a 24h guest token, so a socket blip at hour 9
# sent the self-heal path to `/v1/party/join`, which 404'd on a code the backend
# had forgotten. The client read that 404 as "this room is gone" and wiped the
# guest's session — their only recovery a QR on a television that, the party
# being over, was probably switched off.
#
# A durable room satisfies that ordering trivially: nothing can outlive it. The
# two questions stay separate — "is this party over" (never, until the owner
# says so) and "must this phone scan again" (yes, every 24h, see
# `router.GUEST_TOKEN_TTL_SECONDS`).
#
# What bounds an eternal code is `rotate_code`, not a clock: knowing the code is
# the entire credential to join, so the owner needs a real way to invalidate it.
# That is a product control now, not a timer.


def _party_pk(code: str) -> str:
    return f"PARTY#{code.upper()}"


def _party_id_pk(party_id: str) -> str:
    return f"PARTY#ID#{party_id}"


def _device_party_pk(device_id: str) -> str:
    return f"TVDEVICE#{device_id}"


async def create_party(
    *,
    code: str,
    party_id: str,
    owner_sub: str,
    owner_email: str | None,
    device_id: str,
) -> None:
    """Register a television's room. Durable — no TTL on any row.

    The room belongs to the TV, and its code is meant to outlive the evening: a
    guest who was here last week can rejoin without anyone re-pairing anything,
    and the owner never reads a code off the screen to type it back into the
    phone they authorised that screen with.

    See `get_device_party` for why the pointer is keyed on the DEVICE.
    """
    now = int(time.time())
    await put_item(
        _party_pk(code),
        "META",
        {
            "partyId": party_id,
            "code": code.upper(),
            "ownerSub": owner_sub,
            "ownerEmail": owner_email or "",
            # WHICH TELEVISION this room belongs to. Without it a room is only
            # tied to an ACCOUNT, so a second TV on the same account resumed the
            # first one's room and both screens showed one code.
            "deviceId": device_id,
            # Bumped when the host rotates the code; guest tokens carry the
            # epoch they were minted under, so rotation invalidates them all
            # at once.
            "codeEpoch": 1,
            "createdAt": now,
        },
    )
    await put_item(
        _party_id_pk(party_id),
        "META",
        {"code": code.upper(), "createdAt": now},
    )
    await put_item(
        _device_party_pk(device_id),
        "PARTY#OWNED",
        {"code": code.upper(), "partyId": party_id, "createdAt": now},
    )
    log.info("party_created", party_id=party_id[:8], device=device_id[:8])


async def get_device_party(device_id: str) -> dict | None:
    """The room belonging to THIS television.

    Keyed on the device rather than the account, which is the whole point: one
    person can own several TVs, and each is its own room. An account-scoped
    pointer made the second TV resume the first one's party, so both screens
    advertised the same code to different rooms of people.
    """
    if not device_id:
        return None
    try:
        row = await get_item(_device_party_pk(device_id), "PARTY#OWNED")
    except Exception as exc:
        log.warning("device_party_lookup_failed", error=str(exc))
        return None
    if not row or not row.get("code"):
        return None
    # The pointer is a cache of a fact the party row owns. If the party is gone
    # (rotated away, or the device was forgotten), the pointer is a lie.
    party = await get_party(str(row["code"]))
    if not party:
        return None
    return {"code": str(party.get("code") or ""), "party_id": str(party.get("partyId") or "")}


async def forget_device_party(device_id: str) -> None:
    """Drop a television's room pointer. Used when the owner forgets the device.

    The party row itself is left to stand on its own: guests already holding
    tokens keep working until those expire, which is kinder than cutting a room
    off mid-song. What goes is the DEVICE's claim on it, so a re-paired TV
    starts fresh.
    """
    if not device_id:
        return
    from hearqa_ai.shared.dynamodb import delete_item

    try:
        await delete_item(_device_party_pk(device_id), "PARTY#OWNED")
    except Exception as exc:  # forgetting is best-effort; the row has no TTL
        log.warning("forget_device_party_failed", error=str(exc))


async def get_party(code: str) -> dict | None:
    """Look up a party by its human-typed code. None when unknown or expired."""
    if not code:
        return None
    try:
        return await get_item(_party_pk(code), "META")
    except Exception as exc:  # a lookup failure is indistinguishable from "no party"
        log.warning("party_lookup_failed", error=str(exc))
        return None


async def rotate_code(*, old_code: str, new_code: str) -> dict | None:
    """Give a party a new join code and retire the old one.

    THE point of rotation is removing someone. Bumping an epoch alone does not
    do that: the room's epoch lives in Durable Object storage while `join`
    reads `codeEpoch` from HERE, so an ejected guest could immediately rejoin
    with the SAME code and be minted a fresh, valid token. Both halves have to
    move together — new code, higher epoch — or rotation is theatre.

    The old `PARTY#<code>` row is deleted, so the retired code stops resolving
    at all. Returns the updated party, or None if the old code is unknown.
    """
    from hearqa_ai.shared.dynamodb import delete_item

    party = await get_party(old_code)
    if not party:
        return None

    epoch = int(party.get("codeEpoch", 1)) + 1
    party_id = str(party["partyId"])
    device_id = str(party.get("deviceId") or "")

    updated = {
        "partyId": party_id,
        "code": new_code.upper(),
        "ownerSub": party.get("ownerSub", ""),
        "ownerEmail": party.get("ownerEmail", ""),
        "deviceId": device_id,
        "codeEpoch": epoch,
        "createdAt": party.get("createdAt", int(time.time())),
    }
    # Write the new row BEFORE deleting the old one: a failure between the two
    # leaves a party reachable by both codes, which is recoverable. The reverse
    # order would leave it reachable by neither.
    await put_item(_party_pk(new_code), "META", updated)
    await put_item(
        _party_id_pk(party_id),
        "META",
        {"code": new_code.upper(), "createdAt": updated["createdAt"]},
    )
    # Keep the DEVICE pointer in step, or rotation silently orphans the
    # television: the pointer would still name the code this call is about to
    # DELETE, so the TV's next `start_party` would find nothing and mint a
    # SECOND room — the exact duplication this design removes. Same reasoning
    # as the epoch: both halves move together or the rotation is half done.
    if device_id:
        await put_item(
            _device_party_pk(device_id),
            "PARTY#OWNED",
            {
                "code": new_code.upper(),
                "partyId": party_id,
                "createdAt": updated["createdAt"],
            },
        )
    try:
        await delete_item(_party_pk(old_code), "META")
    except Exception as exc:  # the new code already works; the old one expires
        log.warning("party_old_code_delete_failed", error=str(exc))

    log.info("party_code_rotated", party_id=party_id[:8], epoch=epoch)
    return updated
