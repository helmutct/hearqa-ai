"""FastAPI router for `/v1/auth/*` — the browser-facing BFF (Backend-for-
Frontend) auth flow shared by hearqa-website (hearqa.com) and hearqa-tv
(tv.hearqa.com).

Both frontends delegate ALL Cognito token handling to this router instead of
talking to Cognito directly from browser JS. Rationale (2026-07-17):

  - The prior design had the browser hold the Cognito REFRESH token itself,
    in a JS-readable `Domain=.hearqa.com` cookie (needed for cross-subdomain
    SSO between the two apps). That's the same XSS exposure as localStorage
    — acceptable, but not best practice for a long-lived credential.
  - This router does the Cognito calls server-side. Only a short-lived
    access/id token is returned in the JSON response body (kept in the
    frontend's JS memory, never persisted to any storage). The REFRESH
    token lives ONLY in an httpOnly, Secure, SameSite=Lax cookie scoped to
    `Domain=.hearqa.com` — invisible to JS, so an XSS bug can no longer
    steal a 30-day credential, only whatever short-lived access token is
    momentarily in memory.
  - Because `ai.hearqa.com` is ALSO covered by `Domain=.hearqa.com`, the
    SAME cookie rides along automatically when either frontend calls this
    API — that's what makes cross-app SSO still work with zero client-side
    cookie code. Both frontends call `POST /v1/auth/refresh` once at boot
    to silently restore a session (or find out there isn't one).
  - Zero new AWS infrastructure: this reuses the existing `ai_lambda`
    Function URL, which already has CORS + credentials enabled for
    hearqa.com / tv.hearqa.com / localhost (`cors_allowed_origins` in
    hearqa-terraform/ai-service/variables.tf).

CSRF note: `/refresh` and `/logout` are the only endpoints that treat the
cookie as a bearer credential. No CSRF token is needed because (a) the
Function URL's CORS allow-list only names our own origins, so a forged
cross-origin request's response can't be READ by an attacker page, and (b)
`SameSite=Lax` already restricts the cookie to same-site requests — this
is same-site (shared registrable domain), cross-subdomain, which Lax
intentionally still allows. The worst a blind forged POST could do is
silently mint the legitimate, already-signed-in user a new access token,
which isn't a useful attack.
"""

from __future__ import annotations

import httpx
from botocore.exceptions import ClientError
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.cognito_client import get_cognito_idp_client

router = APIRouter(prefix="/v1/auth", tags=["auth"])
log = get_logger(__name__)

_REFRESH_COOKIE_NAME = "hearqa_bff_refresh"
# 31d — one day past Cognito's own 30d refresh-token validity so the cookie
# never outlives the token it holds, but also never expires a day early.
_REFRESH_COOKIE_MAX_AGE = 31 * 24 * 60 * 60

# A second, NON-httpOnly, non-sensitive companion cookie — just the literal
# string "1", never a credential. Its only job is letting frontend JS answer
# "might this browser have a session?" synchronously (e.g. to decide whether
# a marketing-landing visitor should be silently bounced into the app, or
# whether it's worth paying for a `/refresh` round trip at all) WITHOUT ever
# holding anything an XSS bug could turn into a stolen session. Always kept
# in lockstep with the real cookie: set together, cleared together.
_SESSION_HINT_COOKIE_NAME = "hearqa_session_hint"


def _cookie_domain() -> str | None:
    """`.hearqa.com` in prod — shared across hearqa.com / tv.hearqa.com /
    ai.hearqa.com. `None` in local/dev (no public suffix to scope to; the
    browser then defaults to the exact request host, which is fine for
    single-origin local dev).

    Deliberately keyed off `service_environment`, NOT the request's Host
    header: behind CloudFront + the Lambda Web Adapter, the Host header
    Lambda actually sees can be the origin's own hostname rather than the
    public `ai.hearqa.com` the browser used, depending on the CloudFront
    origin request policy — an unreliable signal for something as
    security-sensitive as cookie scope. This Lambda only ever serves one
    public domain family in prod, so a static env-based check is both
    simpler and correct.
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
    # Match the same attributes used in `set_cookie` above (httponly/secure/
    # samesite) — browsers key a cookie's identity on name+domain+path, but
    # some (notably older Safari) are stricter about deleting a cookie whose
    # deletion request doesn't echo the original security attributes.
    response.delete_cookie(key=_REFRESH_COOKIE_NAME, domain=domain, path="/", httponly=True, secure=True, samesite="lax")
    response.delete_cookie(key=_SESSION_HINT_COOKIE_NAME, domain=domain, path="/", secure=True, samesite="lax")


class TokenResult(BaseModel):
    id_token: str
    access_token: str
    expires_in: int


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=256)
    password: str = Field(..., min_length=1, max_length=256)


class OAuthCallbackRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=2048)
    code_verifier: str = Field(..., min_length=1, max_length=256)
    redirect_uri: str = Field(..., min_length=1, max_length=512)


def _tokens_from_auth_result(auth_result: dict) -> tuple[TokenResult, str | None]:
    id_token = auth_result.get("IdToken")
    access_token = auth_result.get("AccessToken")
    if not id_token or not access_token:
        raise HTTPException(status_code=502, detail="Cognito returned no tokens")
    expires_in = int(auth_result.get("ExpiresIn") or 3600)
    return TokenResult(id_token=id_token, access_token=access_token, expires_in=expires_in), auth_result.get(
        "RefreshToken"
    )


@router.post("/login", response_model=TokenResult)
async def login(req: LoginRequest, request: Request, response: Response) -> TokenResult:
    """Email/password sign-in. Calls Cognito's USER_PASSWORD_AUTH server-side
    — the password is relayed once over TLS to Cognito and never stored,
    logged, or echoed back."""
    settings = get_settings()
    try:
        result = get_cognito_idp_client().initiate_auth(
            ClientId=settings.cognito_portal_client_id,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": req.email.strip(), "PASSWORD": req.password},
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("NotAuthorizedException", "UserNotFoundException"):
            raise HTTPException(status_code=401, detail="Incorrect email or password.") from exc
        if code == "UserNotConfirmedException":
            raise HTTPException(status_code=403, detail="Please confirm your email first.") from exc
        log.warning("bff_login_failed", cognito_error=code)
        raise HTTPException(status_code=502, detail="Sign-in is temporarily unavailable.") from exc
    tokens, refresh_token = _tokens_from_auth_result(result.get("AuthenticationResult") or {})
    if refresh_token:
        _set_refresh_cookie(response, refresh_token)
    return tokens


@router.post("/oauth/callback", response_model=TokenResult)
async def oauth_callback(req: OAuthCallbackRequest, request: Request, response: Response) -> TokenResult:
    """Exchanges a Cognito Hosted-UI authorization code (Google federated
    sign-in) for tokens. The PKCE `code_verifier` was generated by the
    frontend at flow-start; relaying the single-use, short-lived code through
    this endpoint (instead of the browser calling Cognito's /oauth2/token
    directly) doesn't weaken PKCE's guarantees — it just moves where the
    resulting refresh token is stored."""
    settings = get_settings()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"https://{settings.cognito_domain}/oauth2/token",
            data={
                "grant_type": "authorization_code",
                "client_id": settings.cognito_portal_client_id,
                "code": req.code,
                "redirect_uri": req.redirect_uri,
                "code_verifier": req.code_verifier,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    if resp.status_code != 200:
        log.warning("bff_oauth_callback_failed", status=resp.status_code, body=resp.text[:300])
        raise HTTPException(status_code=401, detail="Sign-in failed. Please try again.")
    body = resp.json()
    tokens = TokenResult(
        id_token=body["id_token"],
        access_token=body["access_token"],
        expires_in=int(body.get("expires_in") or 3600),
    )
    refresh_token = body.get("refresh_token")
    if refresh_token:
        _set_refresh_cookie(response, refresh_token)
    return tokens


@router.post("/refresh", response_model=TokenResult)
async def refresh(request: Request, response: Response) -> TokenResult | JSONResponse:
    """Silently mint a fresh access/id token from the httpOnly refresh
    cookie. Called once at boot (and reactively on a 401) by both frontends
    — this is the ONLY place either app ever regains a session; nothing is
    read from localStorage or a JS-visible cookie anymore."""
    settings = get_settings()
    refresh_token = request.cookies.get(_REFRESH_COOKIE_NAME)
    if not refresh_token:
        raise HTTPException(status_code=401, detail="No session")
    try:
        result = get_cognito_idp_client().initiate_auth(
            ClientId=settings.cognito_portal_client_id,
            AuthFlow="REFRESH_TOKEN_AUTH",
            AuthParameters={"REFRESH_TOKEN": refresh_token},
        )
    except ClientError:
        # NOTE: mutating the injected `response` param wouldn't survive a
        # `raise HTTPException` — FastAPI builds a brand-new response for
        # exceptions, discarding any headers/cookies set on the original.
        # Returning a JSONResponse directly is the only way to both signal
        # 401 AND clear the now-invalid cookie in the same reply.
        error_response = JSONResponse(
            status_code=401, content={"detail": "Session expired, please sign in again."}
        )
        _clear_refresh_cookie(error_response)
        return error_response  # type: ignore[return-value]
    tokens, _ = _tokens_from_auth_result(result.get("AuthenticationResult") or {})
    # REFRESH_TOKEN_AUTH doesn't rotate the refresh token — Cognito keeps
    # issuing against the same one for its full 30d validity — so there's
    # nothing to re-set on the cookie here.
    return tokens


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict:
    """Clears the session cookie. No auth required — logging out a browser
    that was never logged in is just a no-op."""
    _clear_refresh_cookie(response)
    return {"ok": True}
