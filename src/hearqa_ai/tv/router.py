"""FastAPI router for `/v1/tv/*` — Smart TV device-flow pairing.

A Smart TV has no keyboard for the Cognito hosted-UI OAuth flow, so we use an
RFC 8628-style device authorization grant:

  1. TV  → POST /v1/tv/pair/start  → {device_code, user_code, verification_uri, qr}
  2. user scans the QR / types the user_code on their phone (already signed in to
     the Adi PWA) → POST /v1/tv/pair/approve {user_code}  (JWT-authenticated)
  3. TV  → POST /v1/tv/pair/poll {device_code} → {pending} … then a minted bearer

The minted bearer (``iss="hearqa-tv"``) is verified in ``shared/auth.py`` and
carries the approving user's sub+email, so the TV reaches /v1/iptv/* + /v1/home/*
AS that user — account-synced sources just work. pair/start + pair/poll +
token/refresh are intentionally UNAUTHENTICATED (the TV has no token yet); the
maintenance gate bites at pair/approve (the phone's JWT chokepoint).
"""

from __future__ import annotations

import hashlib
import secrets
import time

from fastapi import APIRouter, Header, HTTPException
from jose import jwt
from pydantic import BaseModel, Field

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.auth import (
    _TV_AUDIENCE,
    _TV_ISSUER,
    AuthError,
    MaintenanceModeError,
    validate_jwt,
)
from hearqa_ai.tv import store

router = APIRouter(prefix="/v1/tv", tags=["tv"])
log = get_logger(__name__)

# A minted access token lasts a day (a TV is a persistent, user-owned device);
# the opaque refresh token (hashed at rest) lets it renew without re-pairing.
_ACCESS_TTL_SECONDS = 24 * 60 * 60
_POLL_INTERVAL_SECONDS = 4
# Unambiguous alphabet (no 0/O/1/I/L) — read off a TV across the room.
_USER_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_WEB_BASE = "https://hearqa.com"


def _gen_user_code() -> str:
    raw = "".join(secrets.choice(_USER_CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _mint_access(sub: str, email: str | None) -> tuple[str, int]:
    key = (get_settings().tv_signing_key or "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="TV sign-in is not available yet.")
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": _TV_ISSUER, "aud": _TV_AUDIENCE,
            "sub": sub, "email": email,
            "iat": now, "exp": now + _ACCESS_TTL_SECONDS,
        },
        key,
        algorithm="HS256",
    )
    return token, _ACCESS_TTL_SECONDS


# --- request / response models ----------------------------------------------

class PairStartResponse(BaseModel):
    device_code: str
    user_code: str
    verification_uri: str
    qr: str  # the full deep-link string the TV renders as a QR code
    interval: int
    expires_in: int


class PairApproveRequest(BaseModel):
    user_code: str = Field(..., min_length=4, max_length=16)


class PairPollRequest(BaseModel):
    device_code: str = Field(..., min_length=8, max_length=256)
    # What to call this television in the owner's device list.
    #
    # Every device was labelled "Smart TV", which is useless the moment an
    # account has more than one row — and accounts collect rows, because a
    # `device_id` is minted fresh on every pairing. Observed 2026-08-05: five
    # entries, all reading "Smart TV", all the same physical television.
    #
    # Sent by the TV because only the TV knows (Android exposes the model, e.g.
    # "Xiaomi MiTV-MOOR2"). Optional: an older build that does not send one
    # still pairs, it just falls back to the generic name.
    label: str = Field(default="", max_length=80)


class RefreshRequest(BaseModel):
    device_id: str = Field(..., min_length=8, max_length=128)
    refresh_token: str = Field(..., min_length=8, max_length=256)


class PresenceRequest(BaseModel):
    device_id: str = Field(..., min_length=8, max_length=128)
    #: Marcos de abertura da TV, uma linha por etapa (``"pronto @4210ms"``).
    #:
    #: ⚠️ ISTO EXISTE PORQUE A TV NÃO É OBSERVÁVEL DE FORA. Numa Samsung de
    #: varejo (`secure_protocol:enabled`) não há shell, dlog nem inspector — e
    #: testado: `sdb debug` responde "not supported", as portas 9998/7011/26099
    #: estão fechadas, `sdb pull` é negado. A única via é o app se reportar.
    #:
    #: Ia pelo badge na tela, mas o fundador não consegue transcrever seis
    #: linhas de números enquanto usa o app — e um medidor que atrapalha o uso
    #: deixa de ser observação e vira custo.
    #:
    #: Reusa o `presence`, que a TV já chama no boot: sem endpoint novo, sem
    #: chamada nova, sem custo extra. Opcional — um app antigo simplesmente não
    #: manda, e nada quebra.
    boot_marks: list[str] | None = Field(default=None, max_length=24)


# --- endpoints ---------------------------------------------------------------

# The locales hearqa-website actually exports. A pairing link must point at a
# page that EXISTS: the site is a static export, so an unknown prefix is a 404,
# not a graceful fallback to English.
_PAIR_LOCALES = frozenset({"en", "pt", "es", "hi", "ja", "ko", "fr", "de"})
#: Apps que compartilham este fluxo de pareamento. Validado contra a lista pelo
#: mesmo motivo que `locale`: o valor vira parte de um redirecionamento, e um
#: valor inesperado tem de virar o padrão em vez de chegar ao navegador.
_PAIR_APPS = frozenset({"tv", "karaoke"})


@router.post("/pair/start", response_model=PairStartResponse)
async def pair_start(locale: str | None = None, app: str | None = None) -> PairStartResponse:
    """TV starts pairing: returns a short user_code + a QR deep-link. Unauth.

    `locale` is the language the TV is already showing. It was hardcoded to
    `/en/`, so a Spanish TV printed an English URL under Spanish instructions —
    seen on real hardware 2026-08-05, where the screen read "En tu teléfono, ve
    a hearqa.com/en/portal/link-tv". The phone then opened an English page to
    finish a flow the user started in Spanish.

    Validated against the locales the site actually exports rather than passed
    through: this string goes straight into a URL a user is asked to type, and
    an unrecognised prefix is a 404 on a static export.

    ⚠️ `app` DISTINGUE OS DOIS APPS QUE COMPARTILHAM ESTE ENDPOINT. O de TV
    (IPTV) e o de karaoke pediam o mesmo código e recebiam o mesmo
    `verification_uri` — e a página `/portal/link-tv/`, escrita em 05/08 para o
    karaoke, redireciona para `/portal/karaoke/` ao aprovar. Relatado:
    *"escaneei o QR do app de iptv, loguei, e me levou pra tela inicial do app
    de karaoke"*.

    Vai como query na URL do QR (não só no registro) porque a página precisa
    dela ANTES de aprovar — ela decide o destino, e o `approve` só responde
    depois que o usuário já confirmou.
    """
    if not (get_settings().tv_signing_key or "").strip():
        raise HTTPException(status_code=503, detail="TV sign-in is not available yet.")
    user_code = _gen_user_code()
    device_code = secrets.token_urlsafe(32)
    kind = (app or "").strip().lower()[:16]
    if kind not in _PAIR_APPS:
        kind = "tv"
    await store.create_pairing(user_code=user_code, device_code=device_code, app=kind)
    lang = (locale or "").strip().lower()[:5]
    # Accept "pt-BR" for "pt": the TV reports a full BCP-47 tag, the site
    # exports bare language prefixes.
    lang = lang.split("-")[0]
    if lang not in _PAIR_LOCALES:
        lang = "en"
    verification_uri = f"{_WEB_BASE}/{lang}/portal/link-tv/"
    return PairStartResponse(
        device_code=device_code,
        user_code=user_code,
        verification_uri=verification_uri,
        qr=f"{verification_uri}?code={user_code}&app={kind}",
        interval=_POLL_INTERVAL_SECONDS,
        expires_in=store.PAIR_TTL_SECONDS,
    )


@router.post("/pair/approve")
async def pair_approve(
    req: PairApproveRequest,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """The signed-in PHONE approves a TV's user_code. The phone's JWT enforces the
    maintenance gate here — the one authenticated chokepoint of the flow."""
    try:
        claims = validate_jwt(authorization)
    except MaintenanceModeError as exc:
        raise HTTPException(status_code=403, detail="Your account isn't enabled yet.") from exc
    except AuthError as exc:
        raise HTTPException(status_code=401, detail="Please sign in again.") from exc
    code = req.user_code.strip().upper()
    result = await store.approve_pairing(user_code=code, sub=claims.sub, email=claims.email)
    if result == "not_found":
        raise HTTPException(status_code=404, detail="That code is wrong or has expired — check your TV.")
    if result == "already":
        raise HTTPException(status_code=409, detail="That code was already used.")
    log.info("tv_pair_approved", sub=claims.sub)
    return {"ok": True}


@router.get("/devices")
async def tv_devices(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """List the TVs paired to the signed-in account, so the phone's 'control my
    TV' entry can open the remote without re-scanning the QR each time."""
    try:
        claims = validate_jwt(authorization)
    except MaintenanceModeError as exc:
        raise HTTPException(status_code=403, detail="Your account isn't enabled yet.") from exc
    except AuthError as exc:
        raise HTTPException(status_code=401, detail="Please sign in again.") from exc
    return {"devices": await store.list_user_devices(claims.sub)}


@router.delete("/devices/{device_id}")
async def forget_tv_device(
    device_id: str,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Unbind a television from the signed-in account.

    The owner's half of "a TV keeps its room forever": if a room is durable,
    there has to be a way to end it. Forgetting the device drops its bound
    record (and with it the refresh hash, so the TV cannot refresh its way back
    in) and releases its claim on the room, so a re-paired television starts
    clean with a new code.
    """
    try:
        claims = validate_jwt(authorization)
    except MaintenanceModeError as exc:
        raise HTTPException(status_code=403, detail="Your account isn't enabled yet.") from exc
    except AuthError as exc:
        raise HTTPException(status_code=401, detail="Please sign in again.") from exc

    ok = await store.forget_device(device_id=device_id.strip(), sub=claims.sub)
    if not ok:
        # 404 rather than 403 on someone else's device: confirming that an id
        # exists but belongs to another account is a fact worth not leaking.
        raise HTTPException(status_code=404, detail="That TV isn't linked to your account.")
    return {"ok": True}


@router.post("/presence")
async def tv_presence(
    req: PresenceRequest,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """The TV pings this ~every 60s while foregrounded so the phone can show 'synced'
    (and auto-sync on power-on) even when their two control sockets aren't live at the
    same instant. Authed with the TV bearer; the device must be BOUND to the caller so
    presence can't be spoofed cross-account."""
    try:
        claims = validate_jwt(authorization)
    except MaintenanceModeError as exc:
        raise HTTPException(status_code=403, detail="Your account isn't enabled yet.") from exc
    except AuthError as exc:
        raise HTTPException(status_code=401, detail="Please pair this TV again.") from exc
    device_id = req.device_id.strip()
    dev = await store.get_device(device_id)
    if not dev or str(dev.get("boundSub") or "") != claims.sub:
        raise HTTPException(status_code=403, detail="This TV isn't linked to your account.")
    await store.mark_online(device_id=device_id, sub=claims.sub)
    # ⚠️ SÓ LOG, nada persistido: são dados de diagnóstico de uma abertura, não
    # estado. Truncado por item para que um app adulterado não consiga escrever
    # linhas arbitrariamente grandes no CloudWatch.
    if req.boot_marks:
        log.info(
            "tv_boot_marks",
            device_id=device_id[:12],
            marks=[m[:64] for m in req.boot_marks[:24]],
        )
    return {"ok": True, "ttl": store.PRESENCE_TTL_SECONDS}


@router.post("/pair/poll")
async def pair_poll(req: PairPollRequest) -> dict:
    """TV polls with its device_code. Returns {status:"pending"} until the phone
    approves, then mints + returns the TV bearer (+ refresh token). Unauth —
    knowledge of the long device_code is the proof."""
    claimed = await store.claim_pairing(device_code=req.device_code.strip())
    if not claimed:
        return {"status": "pending", "interval": _POLL_INTERVAL_SECONDS}
    sub = claimed["sub"]
    email = claimed.get("email")
    if not sub:
        return {"status": "pending", "interval": _POLL_INTERVAL_SECONDS}
    access, ttl = _mint_access(sub, email)
    device_id = secrets.token_urlsafe(16)
    refresh = secrets.token_urlsafe(32)
    await store.put_device(
        device_id=device_id, sub=sub, email=email,
        refresh_hash=_hash(refresh), label=(req.label.strip() or "Smart TV"),
    )
    log.info("tv_pair_claimed", sub=sub, device_id=device_id)
    return {
        "status": "ok",
        "access_token": access,
        "refresh_token": refresh,
        "device_id": device_id,
        "expires_in": ttl,
        "user_sub": sub,
    }


@router.post("/token/refresh")
async def token_refresh(req: RefreshRequest) -> dict:
    """TV renews its access token with the opaque refresh token (rotated each
    time). Unauth — the refresh_token + device_id are the proof."""
    dev = await store.get_device(req.device_id.strip())
    if not dev or _hash(req.refresh_token.strip()) != str(dev.get("refreshHash") or ""):
        raise HTTPException(status_code=401, detail="Please pair this TV again.")
    sub = str(dev.get("boundSub") or "")
    email = dev.get("boundEmail")
    if not sub:
        raise HTTPException(status_code=401, detail="Please pair this TV again.")
    access, ttl = _mint_access(sub, email)
    new_refresh = secrets.token_urlsafe(32)
    await store.rotate_device_refresh(device_id=req.device_id.strip(), refresh_hash=_hash(new_refresh))
    # Backfill / refresh the per-account device pointer so this TV shows up in the
    # phone's "control my TV" list even if it was paired before pointers existed.
    await store.touch_user_device(sub=sub, device_id=req.device_id.strip(), label=str(dev.get("label") or "Smart TV"))
    return {
        "access_token": access,
        "refresh_token": new_refresh,
        "expires_in": ttl,
        "user_sub": sub,
    }


@router.get("/profile")
async def tv_profile(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Return the paired account's preferred language so the TV can match the
    locale the user already chose in Adi. Authed with the TV bearer (or any
    Cognito JWT). `locale` is null when the account has no preference set."""
    try:
        claims = validate_jwt(authorization)
    except MaintenanceModeError as exc:
        raise HTTPException(status_code=403, detail="Your account isn't enabled yet.") from exc
    except AuthError as exc:
        raise HTTPException(status_code=401, detail="Please pair this TV again.") from exc
    locale = await store.get_account_locale(claims.email or "")
    return {"locale": locale}
