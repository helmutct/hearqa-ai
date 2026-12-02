"""Smoke tests for the Phase 1 scaffold endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "hearqa-ai"


def test_warmup_returns_202(client: TestClient) -> None:
    response = client.post("/v1/warmup")
    assert response.status_code == 202
    assert response.json() == {"warm": True}


def test_warmup_is_idempotent(client: TestClient) -> None:
    # Calling warmup repeatedly is safe — no duplicate work after the first.
    for _ in range(3):
        response = client.post("/v1/warmup")
        assert response.status_code == 202


def test_unknown_route_returns_404(client: TestClient) -> None:
    response = client.get("/v1/this-does-not-exist")
    assert response.status_code == 404
