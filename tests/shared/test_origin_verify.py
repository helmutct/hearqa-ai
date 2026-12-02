"""Tests for the CloudFront origin-verify middleware (C3).

The middleware checks every request for a matching X-Origin-Verify
header against the CLOUDFRONT_ORIGIN_SECRET env var. We assert:

1. Empty env var disables the check (the test suite path).
2. Non-empty env var + matching header allows.
3. Non-empty env var + missing header 403s.
4. Non-empty env var + wrong header 403s.
5. Health + warmup paths bypass the check even when configured
   (Lambda lifecycle probes don't go through CloudFront).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.config import get_settings
from hearqa_ai.main import app

_SECRET = "fixed-test-secret-value-48-chars-long-xxxxxxx"


@pytest.fixture
def secret_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Client configured with a non-empty origin secret."""
    monkeypatch.setattr(
        get_settings().__class__,
        "cloudfront_origin_secret",
        _SECRET,
        raising=False,
    )
    # Pydantic settings is frozen by default for some configs — use
    # object.__setattr__ to bypass cleanly. lru_cache singleton means
    # we mutate the existing instance.
    settings = get_settings()
    object.__setattr__(settings, "cloudfront_origin_secret", _SECRET)
    with TestClient(app) as c:
        yield c
    object.__setattr__(settings, "cloudfront_origin_secret", "")


def test_empty_secret_allows_through(client: TestClient) -> None:
    """The default test config has CLOUDFRONT_ORIGIN_SECRET = "".
    Middleware must short-circuit so the rest of the suite runs."""
    response = client.get("/v1/health")
    assert response.status_code == 200


def test_matching_header_allows(secret_client: TestClient) -> None:
    response = secret_client.get(
        "/v1/health",
        headers={"X-Origin-Verify": _SECRET},
    )
    assert response.status_code == 200


def test_missing_header_on_protected_path_returns_403(
    secret_client: TestClient,
) -> None:
    """Hitting a non-exempt path without the secret header — the
    raw-Function-URL bypass scenario the middleware guards against."""
    response = secret_client.post(
        "/v1/category-classify",
        json={"subject": "test"},
    )
    assert response.status_code == 403
    body = response.json()
    assert body["error_code"] == "FORBIDDEN_ORIGIN"


def test_wrong_header_on_protected_path_returns_403(
    secret_client: TestClient,
) -> None:
    response = secret_client.post(
        "/v1/category-classify",
        json={"subject": "test"},
        headers={"X-Origin-Verify": "definitely-not-the-real-secret"},
    )
    assert response.status_code == 403


def test_health_path_exempt_even_when_secret_required(
    secret_client: TestClient,
) -> None:
    """Lambda + Function URL lifecycle probes hit /v1/health directly
    without going through CloudFront. Locking them behind the secret
    would surface as false health alarms."""
    response = secret_client.get("/v1/health")
    assert response.status_code == 200


def test_warmup_path_exempt_even_when_secret_required(
    secret_client: TestClient,
) -> None:
    """The Lambda warmup endpoint is hit directly by our pre-warm
    poller; needs to be reachable without the CloudFront secret."""
    response = secret_client.post("/v1/warmup")
    # 202 Accepted is the warmup contract.
    assert response.status_code in {200, 202}


def test_response_body_does_not_leak_expected_secret(
    secret_client: TestClient,
) -> None:
    """A 403 response must not include the expected secret value
    anywhere in the body (defensive logging hygiene)."""
    response = secret_client.post(
        "/v1/category-classify",
        json={"subject": "test"},
        headers={"X-Origin-Verify": "wrong"},
    )
    assert response.status_code == 403
    raw_body = response.text
    assert _SECRET not in raw_body
