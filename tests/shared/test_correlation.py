"""Correlation-middleware tests.

Asserts that:
  * Every request gets a correlation_id on ``request.state``.
  * An inbound ``x-correlation-id`` header is honoured.
  * Absent header → server-generated UUID16.
  * The chosen ID is echoed in the response header.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from hearqa_ai.shared.correlation import (
    get_correlation_id,
    install_correlation_middleware,
)


def _make_app() -> FastAPI:
    app = FastAPI()
    install_correlation_middleware(app)

    @app.get("/echo")
    async def echo(request: Request) -> dict[str, str]:
        return {"correlation_id": get_correlation_id(request)}

    return app


def test_absent_header_generates_uuid16() -> None:
    client = TestClient(_make_app())
    resp = client.get("/echo")
    assert resp.status_code == 200
    cid = resp.json()["correlation_id"]
    assert len(cid) == 16
    int(cid, 16)  # hex-only
    # Echoed in the response header.
    assert resp.headers["x-correlation-id"] == cid


def test_inbound_header_is_honoured() -> None:
    client = TestClient(_make_app())
    resp = client.get(
        "/echo",
        headers={"x-correlation-id": "upstream-trace-id-abcd"},
    )
    assert resp.status_code == 200
    assert resp.json()["correlation_id"] == "upstream-trace-id-abcd"
    assert resp.headers["x-correlation-id"] == "upstream-trace-id-abcd"


def test_whitespace_header_falls_back_to_generated() -> None:
    """Whitespace-only header should be treated as missing, not as a
    'valid empty correlation id' — dashboards joining on it would
    silently aggregate unrelated calls."""
    client = TestClient(_make_app())
    resp = client.get(
        "/echo",
        headers={"x-correlation-id": "   "},
    )
    assert resp.status_code == 200
    cid = resp.json()["correlation_id"]
    assert cid.strip() != ""
    assert len(cid) == 16


class TestChegaNoLog:
    """⚠️ O ponto do middleware não é o header — é o LOG.

    MEDIDO em produção antes disto: 38 `radio_batch_built` para 8
    `home_radio_request` na mesma janela do mesmo usuário. Os eventos não se
    pareavam, e agrupar por `user_sub` + tempo mistura dois toques seguidos —
    foi o que fez o caso `frevo` custar uma hora de dedução.
    """

    def test_toda_linha_de_dentro_carrega_o_correlation_id(self) -> None:
        # Prova o encanamento inteiro: middleware -> contextvars ->
        # merge_contextvars -> a linha que um modulo FUNDO emite.
        import structlog
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from hearqa_ai.shared.correlation import install_correlation_middleware

        capturado: list[dict] = []

        def _guarda(_logger, _nome, evento: dict) -> str:
            capturado.append(dict(evento))
            # Devolve string: o logger final espera uma mensagem, nao o dict.
            return ""

        antes = structlog.get_config()["processors"]
        structlog.configure(processors=[
            structlog.contextvars.merge_contextvars, _guarda,
        ])
        try:
            app = FastAPI()
            install_correlation_middleware(app)

            @app.get("/x")
            def _rota() -> dict:
                # Um modulo qualquer, fundo na pilha, sem saber do middleware.
                structlog.get_logger(__name__).info("evento_de_dentro")
                return {"ok": True}

            r = TestClient(app).get("/x")
            cid = r.headers["x-correlation-id"]
        finally:
            structlog.configure(processors=antes)

        assert capturado, "o processador nao viu evento nenhum"
        dentro = [e for e in capturado if e.get("event") == "evento_de_dentro"]
        assert dentro, "o evento de dentro nao foi capturado"
        assert dentro[0].get("correlation_id") == cid, (
            "a linha de log de dentro da requisicao tem de carregar o MESMO "
            "correlation_id que voltou no header — sem isso nada agrupa"
        )

    def test_duas_requisicoes_nao_compartilham_o_id(self) -> None:
        # ⚠️ Uma ligacao sem desfazer vaza para a proxima requisicao que reusar
        # a task, e aí dois toques distintos pareceriam o mesmo.
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from hearqa_ai.shared.correlation import install_correlation_middleware

        app = FastAPI()
        install_correlation_middleware(app)

        @app.get("/x")
        def _rota() -> dict:
            return {"ok": True}

        c = TestClient(app)
        a = c.get("/x").headers["x-correlation-id"]
        b = c.get("/x").headers["x-correlation-id"]
        assert a != b
