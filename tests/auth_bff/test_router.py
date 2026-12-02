"""Tests for the `/v1/auth/*` BFF router (hearqa_ai/auth_bff/router.py).

Cognito itself is mocked — these tests only verify OUR contract: cookie
attributes (httpOnly / Secure / SameSite / Domain), which token fields end
up in the JSON body vs the cookie, and error mapping.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest
from botocore.exceptions import ClientError

from hearqa_ai.auth_bff import router as auth_bff_router


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "boom"}}, "InitiateAuth")


@pytest.fixture(autouse=True)
def _fake_settings(monkeypatch):
    settings = MagicMock()
    settings.cognito_portal_client_id = "test-client-id"
    settings.cognito_domain = "auth.hearqa.com"
    settings.aws_region = "us-east-1"
    monkeypatch.setattr(auth_bff_router, "get_settings", lambda: settings)
    return settings


def test_login_sets_httponly_cookie_and_returns_tokens(client, monkeypatch):
    fake_idp = MagicMock()
    fake_idp.initiate_auth.return_value = {
        "AuthenticationResult": {
            "IdToken": "id-tok",
            "AccessToken": "access-tok",
            "RefreshToken": "refresh-tok",
            "ExpiresIn": 14400,
        }
    }
    monkeypatch.setattr(auth_bff_router, "get_cognito_idp_client", lambda: fake_idp)

    resp = client.post(
        "/v1/auth/login",
        json={"email": "user@example.com", "password": "hunter2"},
        headers={"Host": "tv.hearqa.com"},
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body == {"id_token": "id-tok", "access_token": "access-tok", "expires_in": 14400}
    # Refresh token must NOT appear anywhere in the JSON body.
    assert "refresh-tok" not in resp.text

    set_cookie = resp.headers.get("set-cookie", "")
    assert "hearqa_bff_refresh=refresh-tok" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "secure" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()

    # The companion hint cookie is non-httpOnly and carries no credential.
    all_cookies = "; ".join(resp.headers.get_list("set-cookie"))
    assert "hearqa_session_hint=1" in all_cookies

    fake_idp.initiate_auth.assert_called_once_with(
        ClientId="test-client-id",
        AuthFlow="USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": "user@example.com", "PASSWORD": "hunter2"},
    )


def test_login_wrong_password_returns_401_and_no_cookie(client, monkeypatch):
    fake_idp = MagicMock()
    fake_idp.initiate_auth.side_effect = _client_error("NotAuthorizedException")
    monkeypatch.setattr(auth_bff_router, "get_cognito_idp_client", lambda: fake_idp)

    resp = client.post("/v1/auth/login", json={"email": "user@example.com", "password": "wrong"})

    assert resp.status_code == 401
    assert "set-cookie" not in resp.headers


def test_refresh_without_cookie_is_401(client):
    resp = client.post("/v1/auth/refresh")
    assert resp.status_code == 401


def test_refresh_uses_cookie_and_returns_fresh_tokens(client, monkeypatch):
    fake_idp = MagicMock()
    fake_idp.initiate_auth.return_value = {
        "AuthenticationResult": {
            "IdToken": "new-id",
            "AccessToken": "new-access",
            "ExpiresIn": 14400,
        }
    }
    monkeypatch.setattr(auth_bff_router, "get_cognito_idp_client", lambda: fake_idp)

    client.cookies.set("hearqa_bff_refresh", "existing-refresh")
    resp = client.post("/v1/auth/refresh")

    assert resp.status_code == 200
    assert resp.json()["access_token"] == "new-access"
    fake_idp.initiate_auth.assert_called_once_with(
        ClientId="test-client-id",
        AuthFlow="REFRESH_TOKEN_AUTH",
        AuthParameters={"REFRESH_TOKEN": "existing-refresh"},
    )


def test_refresh_with_expired_refresh_token_clears_cookie(client, monkeypatch):
    fake_idp = MagicMock()
    fake_idp.initiate_auth.side_effect = _client_error("NotAuthorizedException")
    monkeypatch.setattr(auth_bff_router, "get_cognito_idp_client", lambda: fake_idp)

    client.cookies.set("hearqa_bff_refresh", "stale-refresh")
    resp = client.post("/v1/auth/refresh")

    assert resp.status_code == 401
    set_cookie = resp.headers.get("set-cookie", "")
    # A cleared cookie is re-set with an empty value / past expiry.
    assert "hearqa_bff_refresh=" in set_cookie


def test_logout_clears_cookie(client):
    client.cookies.set("hearqa_bff_refresh", "some-refresh")
    resp = client.post("/v1/auth/logout")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert "hearqa_bff_refresh=" in resp.headers.get("set-cookie", "")


def test_oauth_callback_exchanges_code_and_sets_cookie(client, monkeypatch):
    async def fake_post(self, url, data=None, headers=None):
        assert url == "https://auth.hearqa.com/oauth2/token"
        assert data["grant_type"] == "authorization_code"
        assert data["code"] == "auth-code"
        assert data["code_verifier"] == "verifier123"
        return httpx.Response(
            200,
            json={
                "id_token": "oauth-id",
                "access_token": "oauth-access",
                "refresh_token": "oauth-refresh",
                "expires_in": 14400,
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    resp = client.post(
        "/v1/auth/oauth/callback",
        json={
            "code": "auth-code",
            "code_verifier": "verifier123",
            "redirect_uri": "https://tv.hearqa.com/",
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["id_token"] == "oauth-id"
    assert "oauth-refresh" not in resp.text
    assert "hearqa_bff_refresh=oauth-refresh" in resp.headers.get("set-cookie", "")


def test_oauth_callback_upstream_failure_returns_401(client, monkeypatch):
    async def fake_post(self, url, data=None, headers=None):
        return httpx.Response(400, json={"error": "invalid_grant"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    resp = client.post(
        "/v1/auth/oauth/callback",
        json={"code": "bad-code", "code_verifier": "v", "redirect_uri": "https://tv.hearqa.com/"},
    )
    assert resp.status_code == 401
