"""E3 — end-to-end variant stamping via the live-AI router.

Asserts that:
  * An assigned variant's prompt modifier alters the system_prompt
    that gets sent to Bedrock.
  * The variant_id lands on E1's ai_call_complete event
    (prompt_variant_id field).
  * When no variant matches, prompt_variant_id is absent (scrubbed
    by E1's default-value cleanup) and the system_prompt is the
    untouched one.
  * Sticky behaviour at the integration layer — the same
    X-Session-ID always lands on the same variant.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.live_ai import router as router_module
from hearqa_ai.live_ai.schemas import TemplateType
from hearqa_ai.live_ai.variants import (
    Experiment,
    VariantSpec,
    clear_registry_for_testing,
    register_experiment,
)


def setup_function() -> None:
    clear_registry_for_testing()


def _parse_sse(stream_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw in stream_text.split("\n\n"):
        line = raw.strip()
        if not line:
            continue
        assert line.startswith("data: "), f"bad SSE line: {line!r}"
        events.append(json.loads(line[len("data: ") :]))
    return events


def _ai_call_complete_payload(mock_log: Any) -> dict[str, Any]:
    calls = [
        c
        for c in mock_log.info.call_args_list
        if c.args and c.args[0] == "ai_call_complete"
    ]
    assert len(calls) == 1, f"expected 1 ai_call_complete, got {len(calls)}"
    return dict(calls[0].kwargs)


def _bypass_precheck_and_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakePrecheck:
        remaining_ai_calls_today = 100
        session_status = "ACTIVE"

    async def _ok_precheck(*_a: Any, **_kw: Any) -> Any:
        return _FakePrecheck()

    monkeypatch.setattr(router_module, "cached_ai_precheck", _ok_precheck)


def _stub_bedrock_stream(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stub stream_claude_response. Captures the system_prompt the
    router sends to Bedrock so tests can assert variant
    modifications applied."""
    captured: list[str] = []

    async def gen(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        system_prompt = kwargs.get("system_prompt", "")
        captured.append(system_prompt)
        yield {"kind": "text", "text": "ok"}
        yield {
            "kind": "stop",
            "input_tokens": 10,
            "output_tokens": 5,
            "stop_reason": "end_turn",
            "assistant_content_blocks": [{"type": "text", "text": "ok"}],
        }

    monkeypatch.setattr(router_module, "stream_claude_response", gen)
    return captured


# ---- Variant stamps prompt_variant_id on E1 ----------------------------


def test_variant_lands_on_e1_prompt_variant_id(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Register an experiment that always fires; assert the variant
    modifier ran AND the variant_id appears on the canonical
    ai_call_complete event."""
    _bypass_precheck_and_auth(monkeypatch)
    captured_prompts = _stub_bedrock_stream(monkeypatch)

    register_experiment(
        Experiment(
            namespace="e3_smoke",
            variants=(
                VariantSpec(
                    variant_id="e3_smoke.variant_a",
                    allocation_pct=99,  # ~all sessions land on the variant
                    condition=lambda r: r.template == TemplateType.INTERVIEW,
                    apply_to_prompt=lambda s: f"VARIANT-A-PREFIX\n{s}",
                ),
            ),
        )
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "test",
                "locale": "en-US",
                "template": "interview",
                "in_topic": False,
                "conversation_history": [],
            },
            headers={
                "Authorization": "Bearer fake-jwt",
                "X-Session-ID": "sess-variant-a-1",
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    # The variant modifier ran — its prefix is in the system_prompt
    # the router sent to Bedrock.
    assert captured_prompts
    assert captured_prompts[0].startswith("VARIANT-A-PREFIX\n")

    # E1 stamped the variant_id.
    assert payload["prompt_variant_id"] == "e3_smoke.variant_a"


# ---- No variant → no stamp + untouched prompt --------------------------


def test_no_matching_variant_leaves_prompt_untouched(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Registered experiment's condition filters out CONVERSATION
    template; a CONVERSATION request should route to control with
    no variant stamp."""
    _bypass_precheck_and_auth(monkeypatch)
    captured_prompts = _stub_bedrock_stream(monkeypatch)

    register_experiment(
        Experiment(
            namespace="e3_smoke",
            variants=(
                VariantSpec(
                    variant_id="e3_smoke.variant_a",
                    allocation_pct=99,
                    condition=lambda r: r.template == TemplateType.CERTIFICATION,
                    apply_to_prompt=lambda s: f"VARIANT-A-PREFIX\n{s}",
                ),
            ),
        )
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "test",
                "locale": "en-US",
                "template": "conversation",
                "in_topic": False,
                "conversation_history": [],
            },
            headers={
                "Authorization": "Bearer fake-jwt",
                "X-Session-ID": "sess-variant-a-1",
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    # Prompt was NOT modified.
    assert captured_prompts
    assert not captured_prompts[0].startswith("VARIANT-A-PREFIX\n")

    # E1 default-value scrubber drops prompt_variant_id when null.
    assert "prompt_variant_id" not in payload


# ---- No session_id → no variant ----------------------------------------


def test_no_session_id_routes_to_control(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without X-Session-ID we have no sticky anchor; control is the
    safe default."""
    _bypass_precheck_and_auth(monkeypatch)
    captured_prompts = _stub_bedrock_stream(monkeypatch)

    register_experiment(
        Experiment(
            namespace="e3_smoke",
            variants=(
                VariantSpec(
                    variant_id="e3_smoke.variant_a",
                    allocation_pct=99,
                    condition=lambda r: True,
                    apply_to_prompt=lambda s: f"VARIANT-A-PREFIX\n{s}",
                ),
            ),
        )
    )

    with patch("hearqa_ai.shared.telemetry.log") as mock_log:
        with client.stream(
            "POST",
            "/v1/live-ai/stream",
            json={
                "question": "test",
                "locale": "en-US",
                "template": "interview",
                "in_topic": False,
                "conversation_history": [],
            },
        ) as resp:
            resp.read()
            assert resp.status_code == 200

        payload = _ai_call_complete_payload(mock_log)

    assert not captured_prompts[0].startswith("VARIANT-A-PREFIX\n")
    assert "prompt_variant_id" not in payload


# ---- Sticky integration: same session_id → same variant ---------------


def test_same_session_id_lands_on_same_variant_across_requests(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5 requests with the same X-Session-ID land on the same
    variant assignment. This is the load-bearing UX guarantee for
    A/B comparisons — a user can't see Variant-A on one question
    and Variant-B on the next within the same session."""
    _bypass_precheck_and_auth(monkeypatch)
    captured_prompts = _stub_bedrock_stream(monkeypatch)

    register_experiment(
        Experiment(
            namespace="sticky_test",
            variants=(
                VariantSpec(
                    variant_id="sticky_test.A",
                    allocation_pct=50,
                    condition=lambda r: True,
                    apply_to_prompt=lambda s: f"STICKY-A\n{s}",
                ),
            ),
        )
    )

    payloads: list[dict[str, Any]] = []
    for _ in range(5):
        with patch("hearqa_ai.shared.telemetry.log") as mock_log:
            with client.stream(
                "POST",
                "/v1/live-ai/stream",
                json={
                    "question": "test",
                    "locale": "en-US",
                    "template": "interview",
                    "in_topic": False,
                    "conversation_history": [],
                },
                headers={
                    "Authorization": "Bearer fake-jwt",
                    "X-Session-ID": "sess-sticky-xyz",
                },
            ) as resp:
                resp.read()
                assert resp.status_code == 200

            payloads.append(_ai_call_complete_payload(mock_log))

    # All 5 requests land on the same variant_id (either all
    # "sticky_test.A" or all absent — but consistently so).
    variant_ids = [p.get("prompt_variant_id") for p in payloads]
    assert len(set(variant_ids)) == 1, f"non-sticky: got {variant_ids}"

    # And the captured prompts are consistent — either all modified
    # or all unmodified, matching the variant assignment.
    if variant_ids[0] == "sticky_test.A":
        assert all(p.startswith("STICKY-A\n") for p in captured_prompts)
    else:
        assert not any(p.startswith("STICKY-A\n") for p in captured_prompts)
