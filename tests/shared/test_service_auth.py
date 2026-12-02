"""Nine money-spending endpoints must not be callable by anyone.

WHAT WAS WRONG
==============
`/v1/embed`, `/v1/extract-text`, `/v1/multi-image/*`, `/v1/dialogue/generate`,
`/v1/session-summary`, `/v1/intent-classify`, `/v1/topic-classify` and
`/v1/rag/*` spend Bedrock/Titan inference and had NO auth dependency at all.
Their stated perimeter was the `X-Origin-Verify` secret, which cannot do that
job: it is a CloudFront ORIGIN custom header, attached by the CDN to every
request from anyone, so it proves "came via our CDN", not "is our backend".

NOTE ON WHY THESE TESTS EXIST AT ALL
====================================
Adding the guard did not make a single existing test fail — all 2,139 stayed
green — because `service_token` is unset under test and the guard fails open
there by design (matching `origin_verify.py`). A guard that is inert in the
test suite is a guard nothing is checking, so these tests set the secret and
exercise both sides.
"""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from hearqa_ai.shared.service_auth import (
    assert_service_auth_configured,
    require_service_token,
)


@pytest.fixture
def app() -> FastAPI:
    """A minimal app carrying the same dependency the real routers carry."""
    api = FastAPI()

    @api.post("/spend", dependencies=[Depends(require_service_token)])
    async def _spend() -> dict[str, bool]:
        return {"ok": True}

    return api


def _set_token(monkeypatch: pytest.MonkeyPatch, token: str, env: str = "prod") -> None:
    from hearqa_ai import config

    settings = config.get_settings()
    monkeypatch.setattr(settings, "service_token", token, raising=False)
    monkeypatch.setattr(settings, "service_environment", env, raising=False)


def test_a_caller_without_the_token_is_refused(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE REGRESSION: this used to be a 200 and a Bedrock bill."""
    _set_token(monkeypatch, "s3cret")
    assert TestClient(app).post("/spend").status_code == 403


def test_a_wrong_token_is_refused(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_token(monkeypatch, "s3cret")
    res = TestClient(app).post("/spend", headers={"X-Service-Token": "guess"})
    assert res.status_code == 403


def test_our_own_backend_is_admitted(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard must not break the Java API, which is the only real caller."""
    _set_token(monkeypatch, "s3cret")
    res = TestClient(app).post("/spend", headers={"X-Service-Token": "s3cret"})
    assert res.status_code == 200


def test_the_rejection_does_not_say_WHY(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A response distinguishing 'missing' from 'wrong' confirms the header
    name to someone probing for it. Both must look identical."""
    _set_token(monkeypatch, "s3cret")
    client = TestClient(app)
    missing = client.post("/spend")
    wrong = client.post("/spend", headers={"X-Service-Token": "guess"})
    assert missing.status_code == wrong.status_code
    assert missing.json() == wrong.json()


def test_an_unset_secret_fails_open_OUTSIDE_prod(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local dev and the test suite must run without faking infrastructure —
    the same contract `origin_verify.py` documents."""
    _set_token(monkeypatch, "", env="local")
    assert TestClient(app).post("/spend").status_code == 200


def test_an_unset_secret_FAILS_CLOSED_in_prod(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fail-open convenience must never reach production: a guard that
    silently disables itself is exactly how these endpoints came to be open."""
    _set_token(monkeypatch, "", env="prod")
    assert TestClient(app).post("/spend").status_code == 503


def test_startup_refuses_to_boot_in_prod_without_the_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Better a failed deploy than a live deploy serving these routes open."""
    _set_token(monkeypatch, "", env="prod")
    with pytest.raises(RuntimeError, match="SERVICE_TOKEN"):
        assert_service_auth_configured()

    _set_token(monkeypatch, "s3cret", env="prod")
    assert_service_auth_configured()  # configured: must not raise


def test_every_money_spending_router_declares_the_guard() -> None:
    """The real assertion, and the one that survives refactoring.

    The tests above prove the dependency WORKS; this proves it is actually
    ATTACHED to all of them — the gap that let nine endpoints ship open.
    Reads the live app, so a route added later without the guard fails here.
    """
    from hearqa_ai.main import app as live_app

    unguarded: list[str] = []
    must_be_guarded = (
        "/v1/embed",
        "/v1/extract-text",
        "/v1/multi-image",
        "/v1/dialogue",
        "/v1/session-summary",
        "/v1/intent-classify",
        "/v1/topic-classify",
        "/v1/rag",
    )
    for route in live_app.routes:
        path = getattr(route, "path", "")
        if not path.startswith(must_be_guarded):
            continue
        deps = getattr(route, "dependencies", [])
        if not any(d.dependency is require_service_token for d in deps):
            unguarded.append(path)

    assert not unguarded, f"money-spending routes with no service guard: {unguarded}"
