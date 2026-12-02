"""CORS — o navegador fala com este serviço DIRETO.

⚠️ MEDIDO NO NAVEGADOR, não no curl. O login funcionava perfeitamente em
`curl` e falhava no portal com "Network error": não havia CORS nenhum no
serviço, porque até 2026-12 o CloudFront/API Gateway na frente do Lambda punha
os cabeçalhos. Com a AWS cancelada, o motor virou a origem que o browser chama,
e o preflight `OPTIONS` batia no roteador devolvendo **405**.

É o tipo de defeito que teste de servidor não pega — só o browser aplica CORS —
então estes testes afirmam os cabeçalhos diretamente.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.main import app

_ORIGEM = "http://localhost:3000"


@pytest.fixture
def cli():
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def test_o_preflight_responde_200_e_nao_405(cli):
    """O sintoma exato: `OPTIONS` sem CORS cai no roteador como método não
    permitido, e o browser bloqueia a requisição que viria depois."""
    r = cli.options(
        "/v1/auth/login",
        headers={
            "Origin": _ORIGEM,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert r.status_code == 200, "o preflight voltou a cair no roteador (405)"
    assert r.headers.get("access-control-allow-origin") == _ORIGEM


def test_a_credencial_e_permitida(cli):
    """O refresh é um cookie httpOnly: sem `allow-credentials` o browser
    descarta o cookie e a sessão nunca se restaura."""
    r = cli.options(
        "/v1/auth/refresh",
        headers={"Origin": _ORIGEM, "Access-Control-Request-Method": "POST"},
    )
    assert r.headers.get("access-control-allow-credentials") == "true"


def test_o_header_de_autorizacao_passa(cli):
    """Toda rota protegida manda `Authorization`. Se ele não estiver na lista
    de permitidos, o preflight passa e a requisição real é bloqueada — um modo
    de falha pior, porque parece intermitente."""
    r = cli.options(
        "/v1/users/profile",
        headers={
            "Origin": _ORIGEM,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    permitidos = (r.headers.get("access-control-allow-headers") or "").lower()
    assert "authorization" in permitidos


def test_uma_origem_desconhecida_nao_e_ecoada(cli):
    """⚠️ NÃO É `*`, E NÃO PODE SER. As rotas usam cookie, e a especificação
    proíbe curinga com credencial — o browser recusaria. Uma origem fora da
    lista não pode receber o cabeçalho de volta."""
    r = cli.options(
        "/v1/auth/login",
        headers={
            "Origin": "https://sitio-de-outra-pessoa.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    eco = r.headers.get("access-control-allow-origin")
    assert eco != "https://sitio-de-outra-pessoa.example"
    assert eco != "*"
