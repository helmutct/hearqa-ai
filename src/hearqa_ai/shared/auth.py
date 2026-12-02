"""Cognito JWT validation + maintenance-gate enforcement.

When the Python AI Lambda runs behind a Lambda Function URL (with
`invoke_mode = RESPONSE_STREAM` so SSE flushes per token instead of
buffering through API Gateway REST), the Function URL has NO API
Gateway Cognito authorizer in front of it. The Lambda itself has to
validate every incoming `Authorization: Bearer <jwt>` header.

This module:

1. Fetches the Cognito User Pool's JWKS document at cold start, caches
   it for the warm container's lifetime, then validates incoming RS256
   JWTs against the right signing key per `kid`.

2. Enforces the **pre-launch maintenance gate** in Python — the same
   email-allowlist check `ApiGatewayAuthenticationFilter` runs on the
   Java side. The Function URL bypasses the Java gate entirely, so
   without this Python-side mirror a non-allowlisted user with a valid
   JWT could still hit Bedrock. Defense-in-depth.

3. Binds the resolved `(user_sub, user_email, session_id)` triple into
   `structlog.contextvars` for the duration of the request so every
   subsequent log line in that request carries the user identity.
   Enables per-user log filtering in CloudWatch + audit trails.

Errors raised here propagate into the streaming handler's exception
handler, which converts them into structured JSON error responses with
the same `errorCode` + `retryable` envelope hearqa-api uses.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any

import boto3
import httpx
import structlog
from jose import jwt
from jose.exceptions import ExpiredSignatureError, JWTClaimsError, JWTError

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import HearqaAiError

log = get_logger(__name__)


class AuthError(HearqaAiError):
    """JWT validation / maintenance-gate / missing-header failure."""

    error_code = "AUTH_001"
    http_status = 401
    user_message = "Authentication required"


class MaintenanceModeError(HearqaAiError):
    """User is authenticated but not on the pre-launch maintenance allowlist."""

    error_code = "MAINTENANCE_MODE"
    http_status = 403
    user_message = (
        "HearQA is in a private pre-launch period. Your account is not on the "
        "allowlist yet."
    )


@dataclass(frozen=True)
class CognitoClaims:
    """Validated, structurally-checked Cognito JWT claims.

    `sub` is the EFFECTIVE canonical identity: when the Cognito pre-token-
    generation Lambda wrote a `canonical_sub` claim (it does for any user with
    multiple Cognito identities sharing one email — email/password + Google),
    that value is reported as `sub`. The raw token sub is kept as `raw_sub` for
    diagnostics. This mirrors Java's JwtClaimsExtractor so every per-user
    partition (IPTV / chats / memory / TV pairing) keys by one identity per
    human, regardless of sign-in method.
    """

    sub: str
    email: str | None
    groups: tuple[str, ...]
    token_use: str
    client_id: str | None
    raw: dict[str, Any]
    raw_sub: str | None = None


# ---------- JWKS cache --------------------------------------------------------


class _JwksCache:
    """Process-wide JWKS cache with thread-safe lazy load + periodic refresh.

    Lambda warm containers reuse the cache across invocations. The keys
    rotate roughly never in Cognito (only when AWS rolls the pool's
    signing keys, which is a manual action). We still refresh hourly as
    a safety net against a `kid` we don't recognise.
    """

    _REFRESH_INTERVAL_SEC = 60 * 60  # 1 hour

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: dict[str, dict[str, Any]] = {}
        self._fetched_at: float = 0.0

    def _jwks_url(self) -> str:
        settings = get_settings()
        if not settings.cognito_user_pool_id:
            raise AuthError(
                "Cognito user pool not configured — set COGNITO_USER_POOL_ID"
            )
        return (
            f"https://cognito-idp.{settings.aws_region}.amazonaws.com/"
            f"{settings.cognito_user_pool_id}/.well-known/jwks.json"
        )

    def _refresh(self) -> None:
        url = self._jwks_url()
        log.info("jwks_refresh_start", url=url)
        with httpx.Client(timeout=5.0) as client:
            response = client.get(url)
            response.raise_for_status()
            data = response.json()
        keys = {k["kid"]: k for k in data.get("keys", [])}
        with self._lock:
            self._keys = keys
            self._fetched_at = time.time()
        log.info("jwks_refresh_done", key_count=len(keys))

    def get_key(self, kid: str) -> dict[str, Any]:
        with self._lock:
            cached = self._keys.get(kid)
            stale = time.time() - self._fetched_at > self._REFRESH_INTERVAL_SEC

        if cached is not None and not stale:
            return cached

        # Either the kid is unknown or the cache is stale — refresh.
        self._refresh()

        with self._lock:
            key = self._keys.get(kid)
        if key is None:
            raise AuthError(f"Unknown signing key id: {kid}")
        return key


_jwks_cache = _JwksCache()


# ---------- JWT validation ----------------------------------------------------


def _maintenance_allowed(email: str | None) -> bool:
    """DB-backed pre-launch access gate — mirrors the Java
    `UserAccessService.isAccessAllowed` check (both read
    `User.AccessAllowed` off the same DynamoDB item).

    Replaces the old hardcoded email-token allowlist: an operator now grants
    access via `PUT /admin/users/{email}/access` on the Java API instead of
    editing code + redeploying both services. Cached 60s per email (module-
    level dict) so this doesn't add a DynamoDB read to every request.
    """
    settings = get_settings()
    if not settings.maintenance_gate_enabled:
        return True
    if not email:
        return False
    return _get_access_flags(email, settings).access_allowed


@dataclass
class _AccessFlags:
    access_allowed: bool
    permissions: tuple[str, ...]


_access_ddb = None
_access_cache: dict[str, tuple[_AccessFlags, float]] = {}
_ACCESS_TTL = 60.0


def _get_access_flags(email: str, settings) -> _AccessFlags:
    if not email:
        return _AccessFlags(access_allowed=False, permissions=())
    clean_email = email.strip().lower()
    now = time.time()
    hit = _access_cache.get(clean_email)
    if hit and hit[1] > now:
        return hit[0]
    flags = _AccessFlags(access_allowed=False, permissions=())
    try:
        global _access_ddb
        if _access_ddb is None:
            _access_ddb = boto3.client("dynamodb", region_name=settings.aws_region)
        table = os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")
        resp = _access_ddb.get_item(
            TableName=table,
            Key={"PK": {"S": f"USER#{clean_email}"}, "SK": {"S": f"USER#{clean_email}"}},
            # "Permissions" is a DynamoDB reserved keyword — must be aliased
            # via ExpressionAttributeNames or GetItem raises ValidationException
            # on every call (silently fail-closed, blocking ALL users).
            ProjectionExpression="AccessAllowed, #perms",
            ExpressionAttributeNames={"#perms": "Permissions"},
        )
        item = resp.get("Item", {})
        allowed = item.get("AccessAllowed", {}).get("BOOL", False)
        perms = tuple(p.get("S", "") for p in item.get("Permissions", {}).get("L", []))
        flags = _AccessFlags(access_allowed=bool(allowed), permissions=perms)
    except Exception as exc:
        log.warning("access_flags_lookup_failed", email=clean_email, error=str(exc))
    _access_cache[clean_email] = (flags, now + _ACCESS_TTL)
    return flags


# Canonical resource-permission keys — keep these string values identical to
# hearqa.api.model.Permission on the Java side (persisted as plain strings in
# the same DynamoDB item, so both languages must agree on the literals).
class Permission:
    IPTV = "iptv"
    MUSIC = "music"
    VIDEO = "video"
    ADVANCED = "advanced"


def has_permission(email: str | None, permission: str) -> bool:
    """Whether `email` has been granted the given resource permission
    (see `Permission`). Unrelated to the maintenance gate — this is for
    post-launch feature gating (IPTV / music / video / Advanced) that
    outlives the pre-launch allowlist."""
    if not email:
        return False
    settings = get_settings()
    return permission in _get_access_flags(email, settings).permissions


def require_permission(permission: str):
    """FastAPI dependency factory that gates a route (or an entire router)
    on a resource permission. Usage:

        router = APIRouter(
            prefix="/v1/iptv",
            dependencies=[Depends(require_permission(Permission.IPTV))],
        )

    Runs its own JWT validation (same as `get_user_sub`) since it needs the
    email claim, not just the sub — a second `validate_jwt` call per request
    is a cheap tradeoff (JWKS is cached) for keeping every existing
    `Depends(get_user_sub)` signature untouched.
    """
    from fastapi import Header, HTTPException

    async def _dependency(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
        try:
            claims = validate_jwt(authorization)
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        if not has_permission(claims.email, permission):
            log.warning("permission_denied", email=claims.email, permission=permission)
            raise HTTPException(
                status_code=403,
                detail=f"This account does not have the '{permission}' permission",
            )

    return _dependency


# HearQA-minted TV bearer tokens (device-flow pairing) carry our own issuer +
# audience and are signed with `settings.tv_signing_key` (HS256), NOT Cognito.
_TV_ISSUER = "hearqa-tv"
_TV_AUDIENCE = "tv"


# --- TV token canonical-identity resolution -----------------------------------
# A TV bearer is minted once at pair time carrying whatever sub the phone's JWT
# had. If that was a SECONDARY Cognito identity (same email, different sub — see
# python-canonical-sub-fix), the TV would read an empty/old partition. We resolve
# the canonical PrimaryCognitoUserId from the email on every TV request (cached
# 5 min) so the TV always acts as the canonical user — no re-pair needed.
_canon_ddb = None
_canon_cache: dict[str, tuple[str | None, float]] = {}
_CANON_TTL = 300.0


def _canonical_sub_for_email(email: str | None, settings) -> str | None:
    if not email or "@" not in email:
        return None
    now = time.time()
    hit = _canon_cache.get(email)
    if hit and hit[1] > now:
        return hit[0]
    val: str | None = None
    try:
        global _canon_ddb
        if _canon_ddb is None:
            _canon_ddb = boto3.client("dynamodb", region_name=settings.aws_region)
        table = os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")
        resp = _canon_ddb.get_item(
            TableName=table,
            Key={"PK": {"S": f"USER#{email}"}, "SK": {"S": f"USER#{email}"}},
            ProjectionExpression="PrimaryCognitoUserId",
        )
        val = resp.get("Item", {}).get("PrimaryCognitoUserId", {}).get("S")
    except Exception as exc:
        log.warning("tv_canonical_lookup_failed", error=str(exc))
    _canon_cache[email] = (val, now + _CANON_TTL)
    return val


def _validate_tv_token(token: str, settings) -> CognitoClaims:
    """Validate a HearQA-minted TV bearer (see ``config.tv_signing_key``).

    A Smart TV can't run the Cognito hosted-UI OAuth flow, so the user's phone
    approves a short device code and the backend mints this bearer carrying the
    approving user's sub+email. The TV then acts AS that user — same maintenance
    gate, same account-synced sources — without ever holding a Cognito token."""
    signing_key = (settings.tv_signing_key or "").strip()
    if not signing_key:
        raise AuthError("TV sign-in is not configured")
    try:
        claims = jwt.decode(
            token,
            signing_key,
            algorithms=["HS256"],
            audience=_TV_AUDIENCE,
            issuer=_TV_ISSUER,
            options={"verify_at_hash": False},
        )
    except ExpiredSignatureError as e:
        raise AuthError("TV token expired") from e
    except JWTError as e:
        raise AuthError(f"TV token invalid: {e}") from e
    raw_sub = str(claims.get("sub") or "")
    email = claims.get("email")
    if not raw_sub:
        raise AuthError("TV token missing subject")
    # Resolve the canonical identity so a TV paired under a secondary sub still
    # reads the user's data (keyed by PrimaryCognitoUserId). Falls back to the
    # token's own sub when there's no mapping.
    canonical = _canonical_sub_for_email(email, settings)
    sub = canonical if (canonical and canonical.strip()) else raw_sub
    structlog.contextvars.bind_contextvars(
        user_sub=sub, user_raw_sub=raw_sub, user_email=email or "<no-email>", cognito_client_id=_TV_ISSUER,
    )
    if not _maintenance_allowed(email):
        log.warning("maintenance_gate_blocked_tv", email=email)
        raise MaintenanceModeError()
    return CognitoClaims(
        sub=sub, email=email, groups=(), token_use="tv",
        client_id=_TV_ISSUER, raw=claims, raw_sub=raw_sub,
    )


def validate_jwt(
    authorization_header: str | None,
    *,
    extra_audiences: tuple[str, ...] = (),
    known_email: str | None = None,
) -> CognitoClaims:
    """Validate a `Authorization: Bearer <jwt>` header and return the claims.

    ``extra_audiences``: additional accepted `aud`/`client_id` values BEYOND the user
    portal — passed ONLY by admin-gated callers (require_admin) so admin-panel tokens
    reach operator endpoints. User endpoints never pass it (strict portal audience).

    ``known_email``: the signed-in address when the CALLER already knows it and
    the token does not carry one. An ACCESS token has no `email` claim, and the
    maintenance gate below refuses a missing email outright — so a linked user
    whose account IS on the allowlist was blocked for a reason that had nothing
    to do with permission. Measured live on 2026-08-18 through Alexa account
    linking: `AccessAllowed: true` in DynamoDB, and the gate still refused the
    turn. Only the Alexa endpoint passes this, having just resolved the address
    from Cognito's `/oauth2/userInfo`; it never OVERRIDES an email the token
    carries.

    Raises:
        AuthError: missing header, malformed JWT, expired token, wrong
            audience/issuer, unknown signing key.
        MaintenanceModeError: claims valid but email not on allowlist.

    Side effect: binds `user_sub`, `user_email`, `cognito_client_id`
    into structlog contextvars so subsequent log lines in this request
    carry the identity.
    """
    if not authorization_header or not authorization_header.lower().startswith("bearer "):
        raise AuthError("Missing or malformed Authorization header")

    token = authorization_header.split(" ", 1)[1].strip()
    if not token:
        raise AuthError("Empty bearer token")

    settings = get_settings()

    # HearQA-minted TV bearer (device-flow pairing) — signed with OUR Secrets-
    # Manager key, not Cognito JWKS. Detected by issuer and handled BEFORE the
    # Cognito path (which is `aud`-locked to the portal client and would 401 it).
    try:
        _unverified = jwt.get_unverified_claims(token)
    except JWTError:
        _unverified = {}
    if _unverified.get("iss") == _TV_ISSUER:
        return _validate_tv_token(token, settings)

    issuer = (
        f"https://cognito-idp.{settings.aws_region}.amazonaws.com/"
        f"{settings.cognito_user_pool_id}"
    )

    try:
        unverified_header = jwt.get_unverified_header(token)
    except JWTError as e:
        raise AuthError(f"Malformed JWT header: {e}") from e

    kid = unverified_header.get("kid")
    if not kid:
        raise AuthError("JWT missing `kid` header")

    key = _jwks_cache.get_key(kid)

    try:
        # Cognito tokens come in two flavors:
        #   - `id_token`: has `aud` = client_id, used by browsers.
        #   - `access_token`: has `client_id` (NOT `aud`), used for API auth.
        # The portal sends the ID token (default); we validate `aud` only
        # when it's present. The signature + issuer + expiry checks are
        # always enforced.
        #
        # `verify_at_hash` MUST be off. Google-federated Cognito ID tokens
        # include an `at_hash` claim (hash of the access token, per the
        # OIDC spec binding ID + access tokens together). python-jose's
        # decode() refuses the token unless you also pass the access
        # token to compare against. The portal only sends the ID token —
        # the access token never leaves Cognito's hosted UI — so the hash
        # check is structurally impossible from our side, AND meaningless
        # for our use case (we authenticate with ID-token alone, no
        # access-token-bearer separation to bind). Email/password
        # USER_PASSWORD_AUTH tokens lack at_hash so they slip through
        # silently; Google OAuth tokens contain it and fail without this
        # option. See incident 2026-06-10.
        options = {"verify_aud": False, "verify_at_hash": False}
        claims = jwt.decode(
            token,
            key,
            # PINNED, NOT READ FROM THE TOKEN.
            #
            # This used to pass `unverified_header.get("alg", "RS256")` — i.e.
            # it let the token being validated choose the algorithm used to
            # validate it. That is the classic JWT algorithm-confusion setup
            # and is exactly what RFC 8725 §3.1 tells implementers not to do:
            # the verifier must decide the algorithm, never the attacker.
            #
            # It was not exploitable here, incidentally rather than by design:
            # the key comes from a JWKS lookup, so an `alg: none` or an
            # HS256-signed-with-the-public-key forgery would fail on the key
            # rather than on the algorithm. Relying on that is relying on a
            # second mechanism to cover the first one being wrong.
            #
            # Cognito signs ID tokens with RS256 and nothing else, so pinning
            # costs nothing and removes the whole class.
            algorithms=["RS256"],
            issuer=issuer,
            options=options,
        )
    except ExpiredSignatureError as e:
        raise AuthError("JWT expired") from e
    except JWTClaimsError as e:
        raise AuthError(f"JWT claims invalid: {e}") from e
    except JWTError as e:
        raise AuthError(f"JWT validation failed: {e}") from e

    # Manual audience / client_id check.
    token_use = claims.get("token_use", "")
    aud = claims.get("aud")
    client_id_claim = claims.get("client_id")
    expected_client_id = settings.cognito_portal_client_id

    if expected_client_id:
        allowed = {expected_client_id, *(a for a in extra_audiences if a)}
        if token_use == "id" and aud not in allowed:
            raise AuthError(
                f"JWT audience mismatch: expected {expected_client_id}, got {aud}"
            )
        if token_use == "access" and client_id_claim not in allowed:
            raise AuthError(
                f"JWT client_id mismatch: expected {expected_client_id}, got {client_id_claim}"
            )

    raw_sub = claims.get("sub", "")
    # Prefer the canonical identity. The Cognito pre-token-generation Lambda
    # (hearqa-terraform/auth/cognito_pre_token_generation) adds `canonical_sub`
    # = PrimaryCognitoUserId for any user whose current sub is a SECONDARY
    # identity (same email, different sign-in method). Keying per-user data by
    # canonical_sub keeps IPTV sources / chats / memory / TV pairing unified
    # across email-password vs Google sign-in. Mirrors Java's JwtClaimsExtractor.
    canonical_sub = claims.get("canonical_sub")
    sub = canonical_sub if isinstance(canonical_sub, str) and canonical_sub.strip() else raw_sub
    # The token's own claim wins; `known_email` only fills a gap the token
    # cannot fill (an access token has no email claim at all).
    email = claims.get("email") or known_email
    groups_raw = claims.get("cognito:groups") or []
    groups: tuple[str, ...] = tuple(groups_raw) if isinstance(groups_raw, list) else ()

    # Bind into structlog contextvars for the duration of the request.
    structlog.contextvars.bind_contextvars(
        user_sub=sub,
        user_raw_sub=raw_sub,
        user_email=email or "<no-email>",
        cognito_client_id=aud or client_id_claim or "<unknown>",
    )

    # Maintenance gate. Defense-in-depth — Java also enforces this on
    # `/api/sessions/{id}/ai-precheck`. Both must pass.
    if not _maintenance_allowed(email):
        log.warning("maintenance_gate_blocked", email=email)
        raise MaintenanceModeError()

    return CognitoClaims(
        sub=sub,
        email=email,
        groups=groups,
        token_use=token_use,
        client_id=aud or client_id_claim,
        raw=claims,
        raw_sub=raw_sub,
    )
