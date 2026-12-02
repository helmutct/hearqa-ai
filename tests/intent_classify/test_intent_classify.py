"""/v1/intent-classify tests."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.intent_classify.agent import _build_agent, classify_intent
from hearqa_ai.intent_classify.schemas import (
    IntentClassifyResponse,
)


def setup_function() -> None:
    _build_agent.cache_clear()


def test_response_schema_validates_urgency_tier_enum() -> None:
    with pytest.raises(ValueError):
        IntentClassifyResponse(
            urgency_tier=5,  # type: ignore[arg-type]
            topic_match="interview",
            tool_recommendation_signal=False,
        )


def test_response_schema_validates_topic_match_enum() -> None:
    with pytest.raises(ValueError):
        IntentClassifyResponse(
            urgency_tier=1,
            topic_match="random",  # type: ignore[arg-type]
            tool_recommendation_signal=False,
        )


@pytest.mark.asyncio
async def test_classify_intent_returns_structured() -> None:
    canned = IntentClassifyResponse(
        urgency_tier=1,
        topic_match="interview",
        tool_recommendation_signal=True,
        suggested_response="Try HearQA for live interview help.",
    )

    class _FakeResult:
        def __init__(self, out: IntentClassifyResponse) -> None:
            self.output = out

    async def _ok(_prompt: str, **_kw: Any) -> Any:
        return _FakeResult(canned)

    with patch(
        "hearqa_ai.intent_classify.agent._build_agent",
    ) as mock_factory:
        fake_agent = AsyncMock()
        fake_agent.run = _ok
        mock_factory.return_value = fake_agent

        result = await classify_intent(
            title="urgent help",
            snippet="i have an interview tomorrow",
            source="reddit",
        )

    assert result.urgency_tier == 1
    assert result.topic_match == "interview"
    assert result.tool_recommendation_signal is True


def test_endpoint_returns_classification(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned = IntentClassifyResponse(
        urgency_tier=2,
        topic_match="cert",
        tool_recommendation_signal=False,
        suggested_response="",
    )

    async def _ok(**_kw: Any) -> IntentClassifyResponse:
        return canned

    monkeypatch.setattr(
        "hearqa_ai.intent_classify.router.classify_intent",
        _ok,
    )

    resp = client.post(
        "/v1/intent-classify",
        json={"title": "AWS prep", "snippet": "Studying for Solutions Architect.", "source": "reddit"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["urgency_tier"] == 2
    assert body["topic_match"] == "cert"


def test_endpoint_upstream_failure_returns_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _broken(**_kw: Any) -> IntentClassifyResponse:
        raise RuntimeError("bedrock down")

    monkeypatch.setattr(
        "hearqa_ai.intent_classify.router.classify_intent",
        _broken,
    )

    resp = client.post(
        "/v1/intent-classify",
        json={"title": "x", "snippet": "y", "source": "z"},
    )
    assert resp.status_code == 503


def test_endpoint_e1_telemetry_records_decisions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned = IntentClassifyResponse(
        urgency_tier=3,
        topic_match="sales",
        tool_recommendation_signal=False,
    )

    async def _ok(**_kw: Any) -> IntentClassifyResponse:
        return canned

    monkeypatch.setattr(
        "hearqa_ai.intent_classify.router.classify_intent",
        _ok,
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        client.post(
            "/v1/intent-classify",
            json={"title": "x", "snippet": "y", "source": "hn"},
        )
        calls = [
            c
            for c in mock_log.info.call_args_list
            if c.args and c.args[0] == "ai_call_complete"
        ]
        assert len(calls) == 1
        payload = dict(calls[0].kwargs)

    custom = payload["custom"]
    assert custom["urgency_tier"] == 3
    assert custom["topic_match"] == "sales"
    assert custom["source"] == "hn"
