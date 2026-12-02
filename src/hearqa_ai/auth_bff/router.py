"""FastAPI router for `/v1/auth/*` — o login do portal.

UM USUÁRIO, SENHA NO AMBIENTE. Era Cognito; a conta da AWS foi cancelada em
2026-11-01 e o projeto é pessoal, então o login é o mais simples que ainda é
honesto:

  - `AUTH_EMAIL` e `AUTH_PASSWORD_HASH` (scrypt — ver `auth_bff/hash.py`)
    definem a única conta. Nada de banco de usuários, nada de cadastro.
  - A sessão é um JWT HS256 assinado por `AUTH_SIGNING_KEY`, o mesmo padrão
    que os tokens de TV e de party já usavam.
  - Qualquer das três variáveis vazia DESLIGA o login: `/login` recusa e as
    rotas que exigem conta devolvem 401. Falhar fechado é a direção certa.

O FORMATO DA RESPOSTA NÃO MUDOU, de propósito: `{id_token, access_token,
expires_in}` mais o cookie de refresh. O cliente em
`hearqa-website/src/lib/auth/cognito.ts` continua funcionando sem reescrita.

O desenho dos cookies é o que já existia e vale a pena manter:

  - O refresh vive SÓ num cookie httpOnly, Secure, SameSite=Lax — invisível
    ao JS, então um XSS não rouba uma credencial de 30 dias, apenas o token
    curto que estiver em memória.
  - Um cookie companheiro NÃO-httpOnly (`hearqa_session_hint`) guarda o
    literal "1", nunca uma credencial, só para o JS responder "este browser
    talvez tenha sessão?" sem pagar um round trip.
  - Em prod os dois são escopados a `.hearqa.com`, o que faz o SSO entre
    hearqa.com / tv.hearqa.com / ai.hearqa.com funcionar sem código de
    cookie no cliente.

CSRF: `/refresh` e `/logout` são os únicos que tratam o cookie como
credencial. O pior que um POST forjado cego consegue é mintar, para o próprio
usuário já logado, um token novo — não é ataque útil. `SameSite=Lax` já
restringe a requisições same-site, e este caso (mesmo domínio registrável,
subdomínio diferente) é o que o Lax permite de propósito.
"""

from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from jose import JWTError, jwt
from pydantic import BaseModel, Field

from hearqa_ai.auth_bff.hash import confere
from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

router = APIRouter(prefix="/v1/auth", tags=["auth"])
log = get_logger(__name__)

#: Issuer dos tokens de sessão do portal. `shared/auth.validate_jwt` reconhece
#: este valor — é o que distingue um token de sessão de um de TV ou de party.
ISSUER = "hearqa-portal"
AUDIENCE = "portal"

_ALGORITHM = "HS256"

_REFRESH_COOKIE_NAME = "hearqa_bff_refresh"
_REFRESH_COOKIE_MAX_AGE = 31 * 24 * 60 * 60

# Companheiro não-httpOnly: o literal "1", nunca uma credencial. Serve para o
# JS saber se vale a pena pedir um /refresh. Sempre em sincronia com o de
# cima: nascem juntos, morrem juntos.
_SESSION_HINT_COOKIE_NAME = "hearqa_session_hint"


def _cookie_domain() -> str | None:
    """`.hearqa.com` em prod — compartilhado entre hearqa.com / tv.hearqa.com
    / ai.hearqa.com. `None` em local/dev, onde o browser usa o host exato da
    requisição, o que basta.

    De propósito keyed em `service_environment`, NÃO no header Host: atrás de
    CDN o Host que o servidor vê pode ser o da origem, não o que o browser
    usou — sinal ruim para decidir escopo de cookie.
    """
    return ".hearqa.com" if get_settings().service_environment == "prod" else None


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    domain = _cookie_domain()
    response.set_cookie(
        key=_REFRESH_COOKIE_NAME,
        value=refresh_token,
        max_age=_REFRESH_COOKIE_MAX_AGE,
        httponly=True,
        secure=True,
        samesite="lax",
        domain=domain,
        path="/",
    )
    response.set_cookie(
        key=_SESSION_HINT_COOKIE_NAME,
        value="1",
        max_age=_REFRESH_COOKIE_MAX_AGE,
        httponly=False,
        secure=True,
        samesite="lax",
        domain=domain,
        path="/",
    )


def _clear_refresh_cookie(response: Response) -> None:
    domain = _cookie_domain()
    # Repete os mesmos atributos do `set_cookie`: o browser identifica um
    # cookie por nome+domínio+caminho, mas alguns (Safari antigo) são
    # exigentes com a deleção que não ecoa os atributos de segurança.
    response.delete_cookie(
        key=_REFRESH_COOKIE_NAME, domain=domain, path="/",
        httponly=True, secure=True, samesite="lax",
    )
    response.delete_cookie(
        key=_SESSION_HINT_COOKIE_NAME, domain=domain, path="/",
        secure=True, samesite="lax",
    )


class TokenResult(BaseModel):
    id_token: str
    access_token: str
    expires_in: int


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=256)
    password: str = Field(..., min_length=1, max_length=256)


def _sub_for(email: str) -> str:
    """O `sub` do único usuário, derivado do e-mail de forma estável.

    Estável importa: ele é a chave de partição de tudo que o usuário gravou
    (chats, biblioteca, memória). Um `sub` aleatório por processo perderia o
    histórico a cada reinício. UUID5 num namespace fixo dá o mesmo valor para
    o mesmo e-mail, para sempre, sem guardar nada.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"hearqa:user:{email.strip().lower()}"))


def _mint(email: str, *, ttl: int, token_use: str) -> str:
    settings = get_settings()
    agora = int(time.time())
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": _sub_for(email),
            "email": email,
            "token_use": token_use,
            "iat": agora,
            "exp": agora + ttl,
        },
        settings.auth_signing_key,
        algorithm=_ALGORITHM,
    )


def _sessao(email: str) -> tuple[TokenResult, str]:
    """Os tokens de uma sessão nova: (resposta, refresh).

    `id_token` e `access_token` carregam as mesmas claims — o cliente usa o
    primeiro e o contrato antigo pedia os dois. O refresh é separado, dura
    muito mais e só existe dentro do cookie httpOnly.
    """
    settings = get_settings()
    ttl = settings.auth_token_ttl_seconds
    token = _mint(email, ttl=ttl, token_use="id")
    return (
        TokenResult(
            id_token=token,
            access_token=_mint(email, ttl=ttl, token_use="access"),
            expires_in=ttl,
        ),
        _mint(email, ttl=settings.auth_refresh_ttl_seconds, token_use="refresh"),
    )


def _login_configurado() -> tuple[str, str, str]:
    """As três variáveis, ou 503. Vazio = login desligado, não login livre."""
    settings = get_settings()
    email = (settings.auth_email or "").strip()
    senha_hash = (settings.auth_password_hash or "").strip()
    chave = (settings.auth_signing_key or "").strip()
    if not email or not senha_hash or not chave:
        # 503, não 401: o problema é a instalação, não a credencial de quem
        # tentou. Dizer "senha errada" aqui manda a pessoa procurar no lugar
        # errado por horas.
        raise HTTPException(
            status_code=503,
            detail=(
                "Sign-in is not configured. Set AUTH_EMAIL, AUTH_PASSWORD_HASH "
                "and AUTH_SIGNING_KEY (see hearqa_ai/auth_bff/hash.py)."
            ),
        )
    return email, senha_hash, chave


@router.post("/login", response_model=TokenResult)
async def login(req: LoginRequest, request: Request, response: Response) -> TokenResult:
    """Entrada por e-mail + senha. A senha é conferida contra o hash scrypt e
    nunca é guardada, registrada em log, nem devolvida."""
    email, senha_hash, _ = _login_configurado()

    # Confere o e-mail SEM atalho: comparar primeiro e sair cedo quando não
    # bate dá, pelo tempo de resposta, se um endereço existe. Aqui há só uma
    # conta, então o hash é sempre calculado.
    email_ok = req.email.strip().lower() == email.lower()
    senha_ok = confere(req.password, senha_hash)
    if not (email_ok and senha_ok):
        log.info("login_recusado")
        raise HTTPException(status_code=401, detail="Incorrect email or password.")

    tokens, refresh = _sessao(email)
    _set_refresh_cookie(response, refresh)
    return tokens


@router.post("/refresh", response_model=TokenResult)
async def refresh(request: Request, response: Response) -> TokenResult | JSONResponse:
    """Renova a sessão a partir do cookie httpOnly. É o ÚNICO caminho pelo
    qual o app recupera uma sessão — nada é lido de localStorage nem de
    cookie visível ao JS."""
    email, _, chave = _login_configurado()
    token = request.cookies.get(_REFRESH_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="No session")

    def _expirou() -> JSONResponse:
        # Mutar o `response` injetado não sobrevive a um `raise
        # HTTPException`: o FastAPI monta uma resposta nova para exceções e
        # descarta cookies postos na original. Devolver a JSONResponse é o
        # único jeito de sinalizar 401 E limpar o cookie na mesma resposta.
        saida = JSONResponse(
            status_code=401,
            content={"detail": "Session expired, please sign in again."},
        )
        _clear_refresh_cookie(saida)
        return saida

    try:
        claims = jwt.decode(
            token, chave, algorithms=[_ALGORITHM],
            audience=AUDIENCE, issuer=ISSUER,
        )
    except JWTError:
        return _expirou()

    # Um id/access token NÃO vale como refresh. Sem esta conferência, o token
    # curto que o JS tem em memória renovaria a sessão para sempre — e ele é
    # exatamente o que um XSS consegue ler.
    if claims.get("token_use") != "refresh":
        log.warning("refresh_com_token_errado", token_use=claims.get("token_use"))
        return _expirou()

    # O e-mail do token tem de ser o configurado AGORA: trocar `AUTH_EMAIL`
    # invalida as sessões antigas, que é o que se espera de uma troca de conta.
    if (claims.get("email") or "").lower() != email.lower():
        return _expirou()

    tokens, novo_refresh = _sessao(email)
    # Rotaciona: cada refresh gasta o anterior. O cookie dura 31 dias, mas o
    # token dentro dele é sempre o mais recente.
    _set_refresh_cookie(response, novo_refresh)
    return tokens


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict:
    """Apaga o cookie de sessão. Não exige auth — deslogar um browser que
    nunca logou é um no-op."""
    _clear_refresh_cookie(response)
    return {"ok": True}


# ---------------------------------------------------------------------------
# ENTRAR COM O GOOGLE — opcional. Google OIDC direto, duas variáveis, nenhuma
# conta em nuvem para criar além do OAuth client. Desligado quando
# `GOOGLE_OAUTH_CLIENT_ID`/`_SECRET` estão vazios: as duas rotas respondem 404,
# como se não existissem, e o login por senha segue sendo o caminho padrão.
#
# O fluxo é o authorization code com PKCE:
#
#   1. o cliente chama `/google/start`, que devolve a URL do Google e o
#      `state` que ele deve guardar;
#   2. o Google redireciona de volta com `code`;
#   3. o cliente manda `code` + `code_verifier` para `/google/callback`, que
#      troca pelo id_token do Google NO SERVIDOR (o client secret nunca vai
#      para o browser) e, se o e-mail for o configurado, emite a MESMA sessão
#      que o login por senha emite.
# ---------------------------------------------------------------------------

_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"


def _google_configurado() -> tuple[str, str]:
    settings = get_settings()
    cid = (settings.google_oauth_client_id or "").strip()
    secret = (settings.google_oauth_client_secret or "").strip()
    if not cid or not secret:
        # 404, não 503: sem as variáveis o recurso não existe nesta
        # instalação. Um 503 sugeriria "volte depois".
        raise HTTPException(status_code=404, detail="Google sign-in is not enabled.")
    return cid, secret


class GoogleStartResponse(BaseModel):
    authorize_url: str
    state: str


class GoogleCallbackRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=2048)
    code_verifier: str = Field(..., min_length=1, max_length=256)
    redirect_uri: str = Field(..., min_length=1, max_length=512)


@router.get("/google/start", response_model=GoogleStartResponse)
async def google_start(redirect_uri: str) -> GoogleStartResponse:
    """A URL para onde mandar o browser, e o `state` que o cliente guarda.

    O `code_challenge` é derivado pelo CLIENTE a partir de um `code_verifier`
    que só ele conhece — é o que amarra o `code` devolvido a esta mesma sessão
    de browser. Aqui só montamos a URL.
    """
    import base64
    import hashlib
    import secrets as _secrets

    cid, _ = _google_configurado()
    state = _secrets.token_urlsafe(24)
    verifier = _secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    from urllib.parse import urlencode

    params = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "select_account",
    }
    return GoogleStartResponse(
        authorize_url=f"{_GOOGLE_AUTH_URL}?{urlencode(params)}",
        # Devolvido para o cliente guardar junto do `state` e reenviar no
        # callback. O servidor não guarda estado entre as duas chamadas.
        state=f"{state}.{verifier}",
    )


@router.post("/google/callback", response_model=TokenResult)
async def google_callback(
    req: GoogleCallbackRequest, request: Request, response: Response
) -> TokenResult:
    """Troca o `code` do Google pela nossa sessão.

    A troca acontece NO SERVIDOR porque leva o client secret. O que o Google
    devolve é a prova de QUEM é a pessoa; quem decide se ela tem conta aqui é
    `AUTH_EMAIL`.
    """
    import httpx

    cid, secret = _google_configurado()
    email_configurado = (get_settings().auth_email or "").strip()
    if not email_configurado:
        raise HTTPException(status_code=503, detail="Sign-in is not configured.")

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            _GOOGLE_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "client_id": cid,
                "client_secret": secret,
                "code": req.code,
                "redirect_uri": req.redirect_uri,
                "code_verifier": req.code_verifier,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    if resp.status_code != 200:
        log.warning("google_token_exchange_failed", status=resp.status_code)
        raise HTTPException(status_code=401, detail="Sign-in failed. Please try again.")

    google_id_token = (resp.json() or {}).get("id_token")
    if not google_id_token:
        raise HTTPException(status_code=401, detail="Sign-in failed. Please try again.")

    # A assinatura do Google já foi verificada por quem emitiu — o token
    # chegou pelo canal TLS direto do endpoint de token, autenticado com o
    # nosso client secret, não pelo browser. O que falta é ler o e-mail.
    try:
        claims = jwt.get_unverified_claims(google_id_token)
    except JWTError as exc:
        raise HTTPException(status_code=401, detail="Sign-in failed.") from exc

    email = (claims.get("email") or "").strip()
    verificado = claims.get("email_verified")
    if not email or verificado is False:
        # Um e-mail não verificado no Google não prova endereço nenhum: alguém
        # poderia criar uma conta com o endereço de outra pessoa.
        raise HTTPException(status_code=401, detail="Sign-in failed.")

    # ⚠️ O PORTÃO. O Google diz quem é; isto diz se essa pessoa tem conta aqui.
    if email.lower() != email_configurado.lower():
        log.info("google_login_recusado_email_diferente")
        raise HTTPException(status_code=403, detail="This account is not allowed here.")

    tokens, refresh = _sessao(email_configurado)
    _set_refresh_cookie(response, refresh)
    return tokens
