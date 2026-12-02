"""O `/v1/auth/*` — o login do portal (hearqa_ai/auth_bff/router.py).

Era Cognito, mockado. Hoje o login é local (um usuário, hash scrypt, JWT
HS256), então não há nada a mockar: estes testes exercitam o caminho REAL.

O que se prende aqui é o nosso contrato, que o cliente em
`hearqa-website/src/lib/auth/cognito.ts` consome:

  - os atributos do cookie (httpOnly / Secure / SameSite / Domain);
  - o que vai no corpo JSON versus o que vai SÓ no cookie;
  - o mapeamento de erro (senha errada = 401, instalação incompleta = 503).
"""

from __future__ import annotations

import pytest

from hearqa_ai.auth_bff.hash import gerar

_EMAIL = "user@example.com"
_SENHA = "hunter2-hunter2"


@pytest.fixture(autouse=True)
def _conta_configurada(monkeypatch):
    """A única conta, como viria do ambiente."""
    from hearqa_ai.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "auth_email", _EMAIL, raising=False)
    monkeypatch.setattr(settings, "auth_password_hash", gerar(_SENHA), raising=False)
    monkeypatch.setattr(settings, "auth_signing_key", "chave-de-teste-nao-secreta", raising=False)
    monkeypatch.setattr(settings, "auth_token_ttl_seconds", 3600, raising=False)
    monkeypatch.setattr(settings, "service_environment", "dev", raising=False)
    return settings


@pytest.fixture
def https_client():
    """Cliente sobre HTTPS.

    ⚠️ PRECISA SER HTTPS. O cookie de refresh é `Secure`, então o browser (e o
    TestClient, que usa a mesma biblioteca de cookies) NÃO o envia sobre
    `http://`. Com o cliente comum, `/refresh` responde "No session" e parece
    bug do router — é a proteção funcionando. Testar o refresh sobre http
    testaria o contrário do que se quer.
    """
    from fastapi.testclient import TestClient

    from hearqa_ai.main import app

    with TestClient(app, base_url="https://testserver") as c:
        yield c


def _login(client):
    return client.post(
        "/v1/auth/login",
        json={"email": _EMAIL, "password": _SENHA},
        headers={"Host": "tv.hearqa.com"},
    )


def test_login_sets_httponly_cookie_and_returns_tokens(client):
    resp = _login(client)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"id_token", "access_token", "expires_in"}
    assert body["expires_in"] == 3600

    cookies = "; ".join(resp.headers.get_list("set-cookie"))

    # ⚠️ O REFRESH NÃO PODE APARECER NO CORPO. É a razão de este router
    # existir: um XSS lê o corpo da resposta, não um cookie httpOnly.
    refresh = next(
        p.split("=", 1)[1]
        for p in cookies.split("; ")
        if p.startswith("hearqa_bff_refresh=")
    )
    assert refresh not in resp.text

    set_cookie = resp.headers.get("set-cookie", "")
    assert "httponly" in set_cookie.lower()
    assert "secure" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()

    # O cookie companheiro é visível ao JS e carrega o literal "1".
    assert "hearqa_session_hint=1" in cookies


def test_login_wrong_password_returns_401_and_no_cookie(client):
    resp = client.post(
        "/v1/auth/login",
        json={"email": _EMAIL, "password": "errada"},
    )
    assert resp.status_code == 401
    assert "hearqa_bff_refresh" not in resp.headers.get("set-cookie", "")


def test_login_wrong_email_returns_401(client):
    resp = client.post(
        "/v1/auth/login",
        json={"email": "outro@example.com", "password": _SENHA},
    )
    assert resp.status_code == 401


def test_login_sem_configuracao_e_503_nao_401(client, _conta_configurada, monkeypatch):
    """⚠️ A DISTINÇÃO IMPORTA. Sem `AUTH_*` definido o problema é a
    instalação, não a credencial de quem tentou. Dizer "senha errada" manda a
    pessoa procurar por horas no lugar errado — e um 401 aqui também seria
    indistinguível de uma senha de fato errada."""
    monkeypatch.setattr(_conta_configurada, "auth_signing_key", "", raising=False)

    resp = client.post("/v1/auth/login", json={"email": _EMAIL, "password": _SENHA})
    assert resp.status_code == 503
    assert "not configured" in resp.json()["detail"].lower()


def test_refresh_without_cookie_is_401(client):
    assert client.post("/v1/auth/refresh").status_code == 401


def test_refresh_uses_cookie_and_returns_fresh_tokens(https_client):
    assert _login(https_client).status_code == 200

    resp = https_client.post("/v1/auth/refresh")
    assert resp.status_code == 200
    assert set(resp.json()) == {"id_token", "access_token", "expires_in"}


def test_refresh_com_token_invalido_limpa_o_cookie(https_client):
    https_client.cookies.set("hearqa_bff_refresh", "nao-e-um-jwt")

    resp = https_client.post("/v1/auth/refresh")
    assert resp.status_code == 401
    # Precisa LIMPAR, não só recusar: senão o browser repete o mesmo cookie
    # morto a cada boot. (Um `raise HTTPException` descartaria o cookie posto
    # no response injetado — por isso o router devolve uma JSONResponse.)
    assert "hearqa_bff_refresh=" in resp.headers.get("set-cookie", "")


def test_o_cookie_de_refresh_nao_viaja_sem_https(client):
    """O par do teste acima: sobre http o cookie `Secure` não é enviado, então
    a sessão não se restaura. É a garantia de que o refresh nunca cruza a rede
    em claro."""
    assert _login(client).status_code == 200
    assert client.post("/v1/auth/refresh").status_code == 401


def test_um_id_token_nao_serve_de_refresh(https_client):
    """⚠️ A ESCALADA QUE ISTO FECHA. O `id_token` fica na memória do JS, que é
    exatamente o que um XSS alcança; o refresh vive só no cookie httpOnly. Se
    o `/refresh` aceitasse um id_token, o token curto roubado renovaria a
    sessão para sempre e o cookie httpOnly não protegeria nada."""
    id_token = _login(https_client).json()["id_token"]
    https_client.cookies.set("hearqa_bff_refresh", id_token)

    resp = https_client.post("/v1/auth/refresh")
    assert resp.status_code == 401


def test_logout_clears_cookie(client):
    resp = client.post("/v1/auth/logout")
    assert resp.status_code == 200
    cookies = "; ".join(resp.headers.get_list("set-cookie"))
    assert "hearqa_bff_refresh=" in cookies
    assert "hearqa_session_hint=" in cookies


def test_o_sub_e_estavel_entre_logins(client):
    """O `sub` é a chave de partição de tudo que o usuário gravou (chats,
    biblioteca, memória). Se mudasse a cada login, o histórico desapareceria."""
    from jose import jwt

    primeiro = _login(client).json()["id_token"]
    segundo = _login(client).json()["id_token"]

    a = jwt.get_unverified_claims(primeiro)
    b = jwt.get_unverified_claims(segundo)
    assert a["sub"] == b["sub"]
    assert a["sub"]  # e não é vazio


def test_o_token_do_portal_autentica_uma_rota(client):
    """O fio inteiro: o token que o `/login` emite tem de passar pelo
    `validate_jwt`, que é o que toda rota usa. Um login que emite um token
    que o validador recusa é um login que não serve para nada."""
    from hearqa_ai.shared.auth import validate_jwt

    id_token = _login(client).json()["id_token"]
    claims = validate_jwt(f"Bearer {id_token}")

    assert claims.email == _EMAIL
    assert claims.token_use == "id"


def test_o_refresh_nao_autentica_uma_rota(https_client):
    """O outro lado do teste acima, no validador: o token longo não vale como
    credencial de requisição."""
    from hearqa_ai.shared.auth import AuthError, validate_jwt

    _login(https_client)
    refresh = https_client.cookies.get("hearqa_bff_refresh")

    with pytest.raises(AuthError):
        validate_jwt(f"Bearer {refresh}")


class TestEntrarComOGoogleEOpcional:
    """O Google é um adicional para quem clonar e quiser: duas variáveis no
    ambiente, nenhuma conta em nuvem além do OAuth client. Desligado por
    padrão."""

    def test_sem_credencial_as_rotas_nao_existem(self, client, monkeypatch):
        """404, não 503: sem as variáveis o recurso não existe nesta
        instalação. Um 503 sugeriria "volte mais tarde".

        ⚠️ A AUSÊNCIA É DECLARADA, não herdada da máquina. Este teste passava
        só porque o `.env` de quem roda não tinha as credenciais do Google —
        no dia em que alguém as configurou (foi o que aconteceu em 2026-12, ao
        resgatá-las do terraform antes de apagá-lo), ele ficou vermelho sem
        que nada do produto mudasse.

        É o mesmo defeito de `testes-que-so-passam-nesta-maquina`, de cabeça
        para baixo: lá a presença de uma chave fazia o teste mentir; aqui era
        a ausência. Um teste não pode depender do que existe no `.env` de
        ninguém — a condição que ele afirma tem de ser montada por ele.
        """
        from hearqa_ai.config import get_settings

        s = get_settings()
        monkeypatch.setattr(s, "google_oauth_client_id", "", raising=False)
        monkeypatch.setattr(s, "google_oauth_client_secret", "", raising=False)

        assert client.get(
            "/v1/auth/google/start", params={"redirect_uri": "https://x/cb"}
        ).status_code == 404
        assert client.post(
            "/v1/auth/google/callback",
            json={"code": "c", "code_verifier": "v", "redirect_uri": "https://x/cb"},
        ).status_code == 404

    def test_com_credencial_monta_a_url_do_google(self, client, _conta_configurada, monkeypatch):
        monkeypatch.setattr(_conta_configurada, "google_oauth_client_id", "cid", raising=False)
        monkeypatch.setattr(_conta_configurada, "google_oauth_client_secret", "sec", raising=False)

        resp = client.get(
            "/v1/auth/google/start", params={"redirect_uri": "https://x/cb"}
        )
        assert resp.status_code == 200
        url = resp.json()["authorize_url"]
        assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        # PKCE não é opcional: é o que amarra o `code` devolvido a esta mesma
        # sessão de browser.
        assert "code_challenge_method=S256" in url
        assert "code_challenge=" in url
        # O escopo é o mínimo: quem é a pessoa, e nada além.
        assert "scope=openid+email" in url
        assert "client_secret" not in url  # o segredo NUNCA vai para o browser

    def test_o_segredo_nunca_chega_ao_browser(self, client, _conta_configurada, monkeypatch):
        monkeypatch.setattr(_conta_configurada, "google_oauth_client_id", "cid", raising=False)
        monkeypatch.setattr(
            _conta_configurada, "google_oauth_client_secret", "segredo-do-cliente",
            raising=False,
        )
        resp = client.get(
            "/v1/auth/google/start", params={"redirect_uri": "https://x/cb"}
        )
        assert "segredo-do-cliente" not in resp.text

    def test_um_email_do_google_diferente_e_RECUSADO(self, client, _conta_configurada, monkeypatch):
        """⚠️ O PORTÃO QUE IMPORTA. O Google diz QUEM a pessoa é; quem decide
        se ela tem conta aqui é `AUTH_EMAIL`. Sem esta conferência, qualquer
        dono de conta Google entraria no portal de outra pessoa — o login
        viraria "qualquer um com um Google".
        """
        import httpx
        from jose import jwt as _jwt

        monkeypatch.setattr(_conta_configurada, "google_oauth_client_id", "cid", raising=False)
        monkeypatch.setattr(_conta_configurada, "google_oauth_client_secret", "sec", raising=False)

        # O Google responde com um token de OUTRA pessoa.
        intruso = _jwt.encode(
            {"email": "intruso@example.com", "email_verified": True},
            "o-google-assina-com-a-chave-dele",
            algorithm="HS256",
        )

        async def _troca(self, *_a, **_kw):
            return httpx.Response(200, json={"id_token": intruso})

        monkeypatch.setattr(httpx.AsyncClient, "post", _troca)

        resp = client.post(
            "/v1/auth/google/callback",
            json={"code": "c", "code_verifier": "v", "redirect_uri": "https://x/cb"},
        )
        assert resp.status_code == 403
        assert "hearqa_bff_refresh" not in resp.headers.get("set-cookie", "")

    def test_um_email_nao_verificado_e_RECUSADO(self, client, _conta_configurada, monkeypatch):
        """Um e-mail não verificado no Google não prova endereço nenhum:
        alguém poderia criar uma conta com o endereço de outra pessoa."""
        import httpx
        from jose import jwt as _jwt

        monkeypatch.setattr(_conta_configurada, "google_oauth_client_id", "cid", raising=False)
        monkeypatch.setattr(_conta_configurada, "google_oauth_client_secret", "sec", raising=False)

        nao_verificado = _jwt.encode(
            {"email": _EMAIL, "email_verified": False}, "k", algorithm="HS256"
        )
        async def _troca(self, *_a, **_kw):
            return httpx.Response(200, json={"id_token": nao_verificado})

        monkeypatch.setattr(httpx.AsyncClient, "post", _troca)

        resp = client.post(
            "/v1/auth/google/callback",
            json={"code": "c", "code_verifier": "v", "redirect_uri": "https://x/cb"},
        )
        assert resp.status_code == 401

    def test_o_email_configurado_entra_e_recebe_a_MESMA_sessao(
        self, client, _conta_configurada, monkeypatch
    ):
        """Entrar pelo Google tem de dar a mesma sessão que entrar por senha —
        inclusive o mesmo `sub`, senão o histórico do usuário se divide em dois
        conforme o método de login."""
        import httpx
        from jose import jwt as _jwt

        monkeypatch.setattr(_conta_configurada, "google_oauth_client_id", "cid", raising=False)
        monkeypatch.setattr(_conta_configurada, "google_oauth_client_secret", "sec", raising=False)

        bom = _jwt.encode({"email": _EMAIL, "email_verified": True}, "k", algorithm="HS256")
        async def _troca(self, *_a, **_kw):
            return httpx.Response(200, json={"id_token": bom})

        monkeypatch.setattr(httpx.AsyncClient, "post", _troca)

        por_senha = _jwt.get_unverified_claims(_login(client).json()["id_token"])

        resp = client.post(
            "/v1/auth/google/callback",
            json={"code": "c", "code_verifier": "v", "redirect_uri": "https://x/cb"},
        )
        assert resp.status_code == 200
        por_google = _jwt.get_unverified_claims(resp.json()["id_token"])
        assert por_google["sub"] == por_senha["sub"]
