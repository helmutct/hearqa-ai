"""Validação do token de sessão + o portão de manutenção.

O serviço roda atrás de uma URL que não tem autorizador na frente, então ele
mesmo valida todo `Authorization: Bearer <jwt>`.

São TRÊS emissores de token, todos assinados aqui (HS256), nenhum externo:

  - `hearqa-portal` — a sessão do portal (`auth_bff/router.py`). Era Cognito
    (RS256 contra o JWKS do pool); a conta da AWS foi cancelada em 2026-11-01
    e o login virou local, de um usuário.
  - `hearqa-tv` — o bearer de uma TV pareada. Uma Smart TV não tem teclado
    para um fluxo OAuth, então o telefone aprova um código e a TV age COMO
    aquele usuário.
  - `hearqa-party` — o convidado de um karaokê, que não tem conta nenhuma:
    escaneia um QR e recebe um token escopado àquela festa.

Este módulo também:

1. Aplica o portão de manutenção — com ele ligado, só a conta configurada
   em `AUTH_EMAIL` passa.

2. Liga `(user_sub, user_email, session_id)` no `structlog.contextvars` pelo
   tempo da requisição, para que toda linha de log dela carregue a identidade.

Os erros levantados aqui sobem para o handler de exceções, que os converte no
envelope JSON com `errorCode` + `retryable`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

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
    """As claims já validadas de um bearer.

    O nome é histórico — os tokens não vêm mais do Cognito, vêm dos três
    emissores locais descritos no topo do módulo — e fica porque 16+ módulos
    importam este tipo; renomear é um commit à parte.

    `sub` é a identidade por trás da partição de dados do usuário (chats,
    biblioteca, memória, preferências). `raw_sub` é o que veio no token,
    guardado para diagnóstico.
    """

    sub: str
    email: str | None
    groups: tuple[str, ...]
    token_use: str
    client_id: str | None
    raw: dict[str, Any]
    raw_sub: str | None = None


# ---------- JWT validation ----------------------------------------------------


def _maintenance_allowed(email: str | None) -> bool:
    """O portão de manutenção: com ele ligado, só a conta configurada entra.

    Era uma linha `AccessAllowed` por e-mail no DynamoDB, concedida por um
    endpoint de admin do backend Java — nada disso existe mais. Hoje a
    pergunta é a mesma de `has_permission`: é a conta de `AUTH_EMAIL`?
    """
    settings = get_settings()
    if not settings.maintenance_gate_enabled:
        return True
    if not email:
        return False
    configurado = (settings.auth_email or "").strip().lower()
    return bool(configurado) and email.strip().lower() == configurado


# Canonical resource-permission keys.
#
# Os valores eram um contrato com `hearqa.api.model.Permission` do backend Java,
# persistidos como string numa linha do DynamoDB. O Java saiu em 2026-12 e com
# ele a persistência: hoje nada grava uma lista de permissões — `has_permission`
# compara e-mail com `AUTH_EMAIL`, e `/v1/users/access-status` devolve uma lista
# fixa. Então o literal só precisa bater com o cliente que o lê
# (`hearqa-website/src/features/auth/usePermissions.ts`).
#
# ⚠️ `LIVE_TV` se chamava `IPTV` e valia `"iptv"`. O IPTV saiu em 2026-12, mas a
# permissão NÃO ficou órfã: ela guarda `/v1/home/news` e `/v1/home/live`, que
# hoje servem canais 24/7 GRATUITOS do YouTube (`home/providers/live_channels`),
# e os kinds `live_tv`/`sports` em `_KIND_PERMISSION`. O nome mudou para o que
# ela gate de fato; o valor `"live_tv"` casa com o `MediaKind` do mesmo nome.
class Permission:
    LIVE_TV = "live_tv"
    MUSIC = "music"
    VIDEO = "video"
    ADVANCED = "advanced"


def has_permission(email: str | None, permission: str) -> bool:
    """O usuário tem esta permissão de recurso (ver `Permission`)?

    Era um gate por plano: cada e-mail tinha uma lista `Permissions` numa
    linha do DynamoDB, e quem não pagasse pelo recurso não o via. Isso era
    cobrança, e saiu em 2026-12 com o resto.

    Hoje há UMA conta, a de `AUTH_EMAIL`, e ela tem tudo. A função fica —
    `home/router.py` decide por ela quais trilhas oferecer, e a assinatura é
    o lugar certo para um gate futuro (uma preferência de "esconder TV ao
    vivo", por exemplo). O que ela NÃO volta a ser é um gate por pagamento.
    """
    if not email:
        return False
    configurado = (get_settings().auth_email or "").strip().lower()
    if not configurado:
        return False
    return email.strip().lower() == configurado


def require_permission(permission: str):
    """FastAPI dependency factory that gates a route (or an entire router)
    on a resource permission. Usage:

        @router.get(
            "/live",
            dependencies=[Depends(require_permission(Permission.LIVE_TV))],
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

#: Token de sessão do portal, mintado por `auth_bff/router.py`.
_PORTAL_ISSUER = "hearqa-portal"
_PORTAL_AUDIENCE = "portal"


def _validate_tv_token(token: str, settings) -> CognitoClaims:
    """Validate a HearQA-minted TV bearer (see ``config.tv_signing_key``).

    A Smart TV can't run a hosted-UI OAuth flow, so the user's phone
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
    # Havia aqui uma resolução de identidade canônica: uma TV pareada sob um
    # `sub` secundário (mesmo e-mail, outro método de login no Cognito) leria a
    # partição errada, então o e-mail era trocado pelo `PrimaryCognitoUserId`
    # numa consulta ao DynamoDB. Com uma conta só não há identidade secundária
    # e não há DynamoDB: o `sub` do token é o sub.
    sub = raw_sub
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

    # Token de sessão do portal — HS256, assinado por nós (ver
    # `auth_bff/router.py`). Era Cognito: RS256 validado contra o JWKS do
    # pool. A conta da AWS foi cancelada em 2026-11-01.
    settings_key = (settings.auth_signing_key or "").strip()
    if not settings_key:
        # Sem chave não há como verificar assinatura nenhuma. Recusar é a
        # direção segura: o contrário seria aceitar qualquer token.
        raise AuthError("Sign-in is not configured")

    try:
        claims = jwt.decode(
            token,
            settings_key,
            # FIXADO, NÃO LIDO DO TOKEN.
            #
            # Deixar o token escolher o algoritmo com que é validado é a
            # confusão de algoritmo clássica, que a RFC 8725 §3.1 manda não
            # fazer: quem verifica decide, nunca quem assina. Com uma chave
            # simétrica isto não é opcional — aceitar `none` aqui aceitaria
            # qualquer token.
            algorithms=["HS256"],
            audience=_PORTAL_AUDIENCE,
            issuer=_PORTAL_ISSUER,
            options={"verify_at_hash": False},
        )
    except ExpiredSignatureError as e:
        raise AuthError("JWT expired") from e
    except JWTClaimsError as e:
        raise AuthError(f"JWT claims invalid: {e}") from e
    except JWTError as e:
        raise AuthError(f"JWT validation failed: {e}") from e

    token_use = claims.get("token_use", "")
    # Um token de REFRESH não autentica uma requisição: ele é longo e existe
    # só dentro do cookie httpOnly, para trocar por um curto em /v1/auth/refresh.
    if token_use == "refresh":
        raise AuthError("Refresh token cannot authenticate a request")

    raw_sub = claims.get("sub", "")
    sub = raw_sub
    email = claims.get("email") or known_email
    groups: tuple[str, ...] = ()

    # Bind into structlog contextvars for the duration of the request.
    structlog.contextvars.bind_contextvars(
        user_sub=sub,
        user_raw_sub=raw_sub,
        user_email=email or "<no-email>",
        cognito_client_id=_PORTAL_ISSUER,
    )

    if not _maintenance_allowed(email):
        log.warning("maintenance_gate_blocked", email=email)
        raise MaintenanceModeError()

    return CognitoClaims(
        sub=sub,
        email=email,
        groups=groups,
        token_use=token_use,
        client_id=_PORTAL_ISSUER,
        raw=claims,
        raw_sub=raw_sub,
    )
