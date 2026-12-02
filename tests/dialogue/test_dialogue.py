"""/v1/dialogue/generate migration tests.

Covers:
  * Schema constraints (speaker enum, line_count range).
  * Agent returns structured output with the requested count.
  * Endpoint emits the wire envelope and stamps E1 dimensions.
  * Bedrock failure → 503 with AI_001 envelope.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.dialogue.agent import _build_agent, generate_dialogue
from hearqa_ai.dialogue.schemas import (
    DialogueGenerateRequest,
    DialogueGenerateResponse,
    DialogueLine,
)


def setup_function() -> None:
    _build_agent.cache_clear()


# ---- Schema constraints --------------------------------------------------


def test_dialogue_line_speaker_must_be_a_or_b() -> None:
    """The speaker enum is the contract that prevents drift to
    'Narrator' / empty strings / random labels."""
    DialogueLine(speaker="A", text="hi")
    DialogueLine(speaker="B", text="hello")
    with pytest.raises(ValueError):
        DialogueLine(speaker="C", text="x")  # type: ignore[arg-type]


def test_dialogue_line_text_must_be_non_empty() -> None:
    with pytest.raises(ValueError):
        DialogueLine(speaker="A", text="")


def test_request_line_count_minimum() -> None:
    with pytest.raises(ValueError):
        DialogueGenerateRequest(prompt="p", line_count=1)


def test_request_line_count_maximum() -> None:
    with pytest.raises(ValueError):
        DialogueGenerateRequest(prompt="p", line_count=41)


def test_response_lines_array_must_be_in_range() -> None:
    """Schema enforces 2 ≤ len(lines) ≤ 40. A model that returns 1
    line on a 10-line request fails at the boundary instead of
    silently being parsed."""
    with pytest.raises(ValueError):
        DialogueGenerateResponse(lines=[DialogueLine(speaker="A", text="x")])


# ---- Agent end-to-end --------------------------------------------------


@pytest.mark.asyncio
async def test_generate_dialogue_returns_structured_output() -> None:
    canned = DialogueGenerateResponse(
        lines=[
            DialogueLine(speaker="A", text="hello"),
            DialogueLine(speaker="B", text="hi there"),
            DialogueLine(speaker="A", text="how are you"),
        ]
    )

    class _FakeResult:
        def __init__(self, out: DialogueGenerateResponse) -> None:
            self.output = out

    async def _ok(_prompt: str, **_kw: Any) -> Any:
        return _FakeResult(canned)

    with patch(
        "hearqa_ai.dialogue.agent._build_agent",
    ) as mock_factory:
        fake_agent = AsyncMock()
        fake_agent.run = _ok
        mock_factory.return_value = fake_agent

        result = await generate_dialogue(
            prompt="ordering coffee",
            language="en-US",
            line_count=3,
        )

    assert isinstance(result, DialogueGenerateResponse)
    assert len(result.lines) == 3
    assert result.lines[0].speaker == "A"


@pytest.mark.asyncio
async def test_generate_dialogue_bedrock_failure_surfaces_exception() -> None:
    async def _boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("bedrock down")

    with patch(
        "hearqa_ai.dialogue.agent._build_agent",
    ) as mock_factory:
        fake_agent = AsyncMock()
        fake_agent.run = _boom
        mock_factory.return_value = fake_agent

        with pytest.raises(RuntimeError):
            await generate_dialogue(
                prompt="p", language="en-US", line_count=2,
            )


# ---- Endpoint integration ----------------------------------------------


def test_endpoint_returns_dialogue_lines(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned = DialogueGenerateResponse(
        lines=[
            DialogueLine(speaker="A", text="bonjour"),
            DialogueLine(speaker="B", text="salut"),
        ]
    )

    async def _ok(**_kw: Any) -> DialogueGenerateResponse:
        return canned

    monkeypatch.setattr(
        "hearqa_ai.dialogue.router.generate_dialogue",
        _ok,
    )

    resp = client.post(
        "/v1/dialogue/generate",
        json={"prompt": "café", "language": "fr-FR", "line_count": 2},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["lines"]) == 2
    assert body["lines"][0]["speaker"] == "A"


def test_endpoint_invalid_request_returns_422(
    client: TestClient,
) -> None:
    """Pydantic boundary: line_count > 40 must surface as 422
    BEFORE reaching the Bedrock call."""
    resp = client.post(
        "/v1/dialogue/generate",
        json={"prompt": "x", "language": "en-US", "line_count": 999},
    )
    assert resp.status_code == 422


def test_endpoint_upstream_failure_returns_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _broken(**_kw: Any) -> DialogueGenerateResponse:
        raise RuntimeError("bedrock down")

    monkeypatch.setattr(
        "hearqa_ai.dialogue.router.generate_dialogue",
        _broken,
    )

    resp = client.post(
        "/v1/dialogue/generate",
        json={"prompt": "x", "language": "en-US", "line_count": 2},
    )
    assert resp.status_code == 503
    body = resp.json()
    assert body["errorCode"] == "AI_001"


def test_endpoint_e1_telemetry_records_dimensions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    canned = DialogueGenerateResponse(
        lines=[
            DialogueLine(speaker="A", text="x"),
            DialogueLine(speaker="B", text="y"),
            DialogueLine(speaker="A", text="z"),
        ]
    )

    async def _ok(**_kw: Any) -> DialogueGenerateResponse:
        return canned

    monkeypatch.setattr(
        "hearqa_ai.dialogue.router.generate_dialogue",
        _ok,
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        resp = client.post(
            "/v1/dialogue/generate",
            json={"prompt": "p", "language": "pt-BR", "line_count": 3},
        )
        assert resp.status_code == 200

        calls = [
            c
            for c in mock_log.info.call_args_list
            if c.args and c.args[0] == "ai_call_complete"
        ]
        assert len(calls) == 1
        payload = dict(calls[0].kwargs)

    assert payload["endpoint"] == "/v1/dialogue/generate"
    assert payload["locale"] == "pt-BR"
    custom = payload["custom"]
    assert custom["requested_line_count"] == 3
    assert custom["actual_line_count"] == 3
