"""D5 summariser agent tests.

PydanticAI's TestModel substitutes the Bedrock call so we can
assert the agent contract end-to-end without a real model.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from hearqa_ai.live_ai.schemas import ContextualMessage
from hearqa_ai.memory.summariser import (
    RollingSummaryOutput,
    _build_agent,
    _build_user_prompt,
    summarise,
)
from hearqa_ai.shared.errors import UpstreamUnavailable


def setup_function() -> None:
    """Clear the lru_cache between tests so each test gets a fresh
    agent."""
    _build_agent.cache_clear()


def _msg(role: str, content: str, ts: int) -> ContextualMessage:
    return ContextualMessage(
        role=role,  # type: ignore[arg-type]
        content=content,
        timestamp_ms=ts,
        importance=5,
    )


# ---- Prompt assembly ------------------------------------------------------


def test_user_prompt_includes_prior_summary_when_present() -> None:
    out = _build_user_prompt(
        prior_summary="user is studying for the AWS exam.",
        new_turns=[_msg("user", "Q?", 1000), _msg("assistant", "A.", 2000)],
        target_tokens=300,
    )
    assert "user is studying for the AWS exam." in out
    assert "PRIOR SUMMARY" in out
    assert "Q?" in out
    assert "A." in out
    assert "approximately 300 tokens" in out


def test_user_prompt_handles_no_prior_summary() -> None:
    out = _build_user_prompt(
        prior_summary=None,
        new_turns=[_msg("user", "first ever turn", 1000)],
        target_tokens=200,
    )
    assert "No prior summary" in out
    assert "first ever turn" in out


def test_user_prompt_truncates_long_turn_content() -> None:
    """Per-turn cap prevents one long transcript line from inflating
    the prompt budget. Beyond the cap the content is sliced."""
    huge = "x" * 5000
    out = _build_user_prompt(
        prior_summary=None,
        new_turns=[_msg("user", huge, 1000)],
        target_tokens=300,
    )
    # Per-turn cap is 1000 chars; the long string must be present
    # only in the truncated form (i.e. the full 5000-char block
    # does NOT appear verbatim).
    assert huge not in out


# ---- summarise() — agent end-to-end ---------------------------------------


@pytest.mark.asyncio
async def test_empty_turns_returns_prior_unchanged() -> None:
    """Nothing to absorb — pass the prior through. The caller can
    bump the version + write back if it wants, but no Haiku call."""
    summary, anchors, fingerprint, tokens = await summarise(
        prior_summary="existing summary text",
        new_turns=[],
        target_tokens=300,
    )
    assert summary == "existing summary text"
    assert anchors == []
    # PR 19 — fingerprint comes from the LLM call; no call here means
    # empty. The service.py caller carries the existing row's
    # fingerprint forward separately.
    assert fingerprint == []
    assert tokens > 0  # token_count is non-zero on non-empty text


@pytest.mark.asyncio
async def test_haiku_failure_surfaces_as_upstream_unavailable() -> None:
    """A Bedrock outage during summarise() must surface as the
    structured upstream error so the caller (service.py task) can
    log + swallow without 5xx-ing the live-AI fire."""
    async def _boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("bedrock down")

    with patch(
        "hearqa_ai.memory.summariser._build_agent",
    ) as mock_factory:
        fake_agent = AsyncMock()
        fake_agent.run = _boom
        mock_factory.return_value = fake_agent
        with pytest.raises(UpstreamUnavailable):
            await summarise(
                prior_summary=None,
                new_turns=[_msg("user", "hi", 1000)],
                target_tokens=200,
            )


@pytest.mark.asyncio
async def test_successful_call_returns_summary_and_token_count() -> None:
    """Happy path: PydanticAI returns the structured output, the
    function projects to a (text, anchors, fingerprint, tokens) tuple."""
    canned = RollingSummaryOutput(
        summary="condensed earlier conversation about Kubernetes deployment.",
        topic_continuity_anchors=["Kubernetes", "Acme Corp deployment"],
        speaker_fingerprint=[
            "user gives long preamble before getting to the question",
            "interviewer asks short technical questions",
        ],
    )

    class _FakeResult:
        def __init__(self, out: RollingSummaryOutput) -> None:
            self.output = out

    async def _ok(_prompt: str, **_kw: Any) -> Any:
        return _FakeResult(canned)

    with patch(
        "hearqa_ai.memory.summariser._build_agent",
    ) as mock_factory:
        fake_agent = AsyncMock()
        fake_agent.run = _ok
        mock_factory.return_value = fake_agent

        summary, anchors, fingerprint, tokens = await summarise(
            prior_summary=None,
            new_turns=[_msg("user", "tell me about k8s", 1000)],
            target_tokens=300,
        )

    assert summary.startswith("condensed earlier conversation")
    assert "Kubernetes" in anchors
    assert "user gives long preamble before getting to the question" in fingerprint
    assert len(fingerprint) == 2
    assert tokens > 0
