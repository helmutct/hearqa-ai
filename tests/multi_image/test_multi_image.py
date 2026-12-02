"""/v1/multi-image/* migration tests.

Covers:
  * Preprocess: empty input → 422; valid input → cleaned text;
    Bedrock failure → fallback concatenation with success=False.
  * Analyze: small batch (≤5) routes to single-call; large batch
    (>5) routes to batched parallel path; batch_count reported.
  * Template framing fans into the system prompt correctly.
  * Request schema accepts both snake_case + camelCase aliases.
  * Per-image size cap enforced.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.multi_image.agent import (
    BATCH_SIZE,
    SMALL_BATCH_THRESHOLD,
)
from hearqa_ai.multi_image.schemas import (
    MAX_IMAGE_BASE64_LEN,
    MultiImageAnalyzeRequest,
    PreprocessMultiTextRequest,
)
from hearqa_ai.multi_image.template_framing import framing_for

# ---- Schema: camelCase aliases work ------------------------------------


def test_preprocess_request_accepts_camelcase_alias() -> None:
    req = PreprocessMultiTextRequest.model_validate({"rawTexts": ["a", "b"]})
    assert req.raw_texts == ["a", "b"]


def test_preprocess_request_accepts_snakecase() -> None:
    req = PreprocessMultiTextRequest.model_validate({"raw_texts": ["a", "b"]})
    assert req.raw_texts == ["a", "b"]


def test_analyze_request_accepts_camelcase_combinedtext_and_userquestion() -> None:
    req = MultiImageAnalyzeRequest.model_validate(
        {
            "images": ["aGVsbG8="],
            "combinedText": "ocr cleaned",
            "userQuestion": "what is this?",
            "template": "interview",
        }
    )
    assert req.combined_text == "ocr cleaned"
    assert req.user_question == "what is this?"
    assert req.template == "interview"


def test_analyze_request_caps_image_count() -> None:
    from pydantic import ValidationError as PydanticValidationError

    with pytest.raises(PydanticValidationError):
        MultiImageAnalyzeRequest.model_validate(
            {"images": ["x"] * 21}
        )


# ---- Template framing single source of truth --------------------------


def test_framing_carries_context_not_answer_format() -> None:
    """The framing says what SITUATION the user is in; the answer's shape comes
    from ``tier2/prompts/shapes/``, which every surface composes.

    This test used to assert the coding-challenge format lived here too. It
    did — as one of three copies that had drifted apart, and the copy in this
    file forbade the numbered stage list that the current rule requires. A
    filmed or photographed coding challenge received both instructions at once.
    Keeping the format out of the framing is what makes that impossible."""
    framing = framing_for("interview")
    assert "job interview" in framing            # context: kept
    assert "CODING CHALLENGE" not in framing     # format: moved out
    assert "Step 1, Step 2" not in framing       # the contradictory ban


def test_the_answer_format_still_reaches_the_image_path() -> None:
    """Moving the rules out must not mean losing them here — the shared block
    is composed into the analyze prompt instead."""
    from hearqa_ai.multi_image.agent import _build_analyze_system_prompt
    from hearqa_ai.tier2.prompts.shapes import RESPONSE_SHAPES

    built = _build_analyze_system_prompt(
        template="interview", subject="", language="en-US"
    )
    assert RESPONSE_SHAPES in built


def test_framing_for_exam_and_certification_share_shape() -> None:
    """Both are 'read the images as study material; answer
    precisely'. Test pins they share the same framing text."""
    assert framing_for("exam") == framing_for("certification")


def test_framing_for_none_returns_default() -> None:
    framing = framing_for(None)
    assert "different parts of the same context" in framing


def test_framing_for_each_template_is_non_empty_and_distinct() -> None:
    """Defensive: each template returns a non-empty framing string,
    and the set of distinct framings has cardinality > 1 (no
    accidental collapse to one)."""
    seen: set[str] = set()
    for template in (
        "interview",
        "conversation",
        "presentation",
        "exam",
        "practice",
        None,
    ):
        framing = framing_for(template)  # type: ignore[arg-type]
        assert framing
        seen.add(framing)
    assert len(seen) > 1


# ---- Preprocess endpoint integration ----------------------------------


def test_preprocess_endpoint_returns_cleaned_text(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mock the Bedrock invoke to return a known cleaned string;
    assert the endpoint returns it in the wire envelope."""

    async def _fake_invoke(**_kw: Any) -> str:
        return "CLEANED OUTPUT"

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke",
        _fake_invoke,
    )

    resp = client.post(
        "/v1/multi-image/preprocess",
        json={"rawTexts": ["photo 1 text", "photo 2 text"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["cleanedText"] == "CLEANED OUTPUT"
    assert body["originalTextCount"] == 2
    assert body["originalLength"] == len("photo 1 text") + len("photo 2 text")


def test_preprocess_endpoint_drops_empty_strings(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[list[str]] = []

    async def _fake_invoke(**kw: Any) -> str:
        # capture the user-block text to verify only non-empty
        # entries reached the model.
        body = kw["body"].decode("utf-8")
        captured.append([body])
        return "x"

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke",
        _fake_invoke,
    )

    resp = client.post(
        "/v1/multi-image/preprocess",
        json={"rawTexts": ["valid", "", "   ", "also valid"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["originalTextCount"] == 2  # empty + whitespace dropped


def test_preprocess_endpoint_bedrock_failure_falls_back_to_concat(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When Bedrock fails the endpoint MUST NOT 5xx - it falls back
    to simple concatenation with success=False so the frontend's
    downstream analyze call still has something to work with."""

    async def _broken(**_kw: Any) -> str:
        raise RuntimeError("bedrock down")

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke", _broken,
    )

    resp = client.post(
        "/v1/multi-image/preprocess",
        json={"rawTexts": ["a", "b"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is False
    assert body["cleanedText"] == "a\n\nb"


def test_preprocess_endpoint_all_empty_returns_422(client: TestClient) -> None:
    """No valid texts after filtering → validation error, NOT a
    5xx and NOT a successful no-op."""
    resp = client.post(
        "/v1/multi-image/preprocess",
        json={"rawTexts": ["", "   "]},
    )
    assert resp.status_code in (400, 422)


# ---- Analyze endpoint integration -------------------------------------


def test_analyze_endpoint_small_batch_uses_single_call(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Small batch (≤ SMALL_BATCH_THRESHOLD) goes through the
    single-call path. batch_count == 1 in the response."""
    invoke_calls: list[bytes] = []

    async def _fake_invoke(**kw: Any) -> str:
        invoke_calls.append(kw["body"])
        return "SMALL BATCH ANSWER"

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke",
        _fake_invoke,
    )

    resp = client.post(
        "/v1/multi-image/analyze",
        json={
            "images": ["aGVsbG8="] * SMALL_BATCH_THRESHOLD,
            "combinedText": "cleaned text",
            "userQuestion": "what?",
            "template": "exam",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["generation"] == "SMALL BATCH ANSWER"
    assert body["batchCount"] == 1
    assert body["imageCount"] == SMALL_BATCH_THRESHOLD
    assert len(invoke_calls) == 1


def test_analyze_endpoint_large_batch_uses_batched_path(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Large batch (> SMALL_BATCH_THRESHOLD) goes through the
    batched-parallel path. batch_count = ceil(N / BATCH_SIZE) + 1
    synthesis call. Total Bedrock calls = batch_count + 1."""
    invoke_calls: list[bytes] = []

    async def _fake_invoke(**kw: Any) -> str:
        invoke_calls.append(kw["body"])
        return f"PARTIAL {len(invoke_calls)}"

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke",
        _fake_invoke,
    )

    n = SMALL_BATCH_THRESHOLD + BATCH_SIZE + 1  # > threshold; multiple chunks
    expected_batches = (n + BATCH_SIZE - 1) // BATCH_SIZE
    resp = client.post(
        "/v1/multi-image/analyze",
        json={
            "images": ["aGVsbG8="] * n,
            "combinedText": "cleaned",
            "template": "exam",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["batchCount"] == expected_batches
    assert body["imageCount"] == n
    # Total Bedrock calls = expected_batches (one per batch) + 1
    # synthesis call.
    assert len(invoke_calls) == expected_batches + 1


def test_analyze_endpoint_template_framing_lands_in_system_prompt(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pin that the template framing reaches Bedrock — without
    it, multi-image analyze degrades to generic 'describe the image'
    answers regardless of interview vs exam vs conversation."""
    captured_bodies: list[bytes] = []

    async def _fake_invoke(**kw: Any) -> str:
        captured_bodies.append(kw["body"])
        return "answered"

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke",
        _fake_invoke,
    )

    resp = client.post(
        "/v1/multi-image/analyze",
        json={
            "images": ["aGVsbG8="] * 2,
            "template": "interview",
        },
    )
    assert resp.status_code == 200
    body = captured_bodies[0].decode("utf-8")
    # The framing (context) and the shared answer shapes must BOTH reach the
    # wire. The anchor used to be the coding-challenge clause that lived in the
    # framing; that clause moved to shapes/, so the wire test now
    # pins the two things it should have pinned all along.
    assert "job interview" in body                # template framing
    assert "MORE THAN ONE STAGE" in body          # shared answer shapes


def test_analyze_endpoint_rejects_oversize_image(
    client: TestClient,
) -> None:
    """An image exceeding MAX_IMAGE_BASE64_LEN must surface as a
    validation error, NOT silently pass through to Bedrock and
    waste a multimodal call."""
    huge = "x" * (MAX_IMAGE_BASE64_LEN + 1)
    resp = client.post(
        "/v1/multi-image/analyze",
        json={"images": [huge]},
    )
    assert resp.status_code in (400, 422)


def test_analyze_endpoint_bedrock_failure_surfaces_as_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unlike preprocess (which has a degraded fallback), analyze
    surfaces a Bedrock outage as the standard 503 envelope - there's
    no meaningful fallback for 'analyze these images.'"""
    from hearqa_ai.shared.errors import UpstreamUnavailable

    async def _broken(**_kw: Any) -> str:
        raise UpstreamUnavailable("bedrock down")

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke", _broken,
    )

    resp = client.post(
        "/v1/multi-image/analyze",
        json={"images": ["aGVsbG8="]},
    )
    assert resp.status_code == 503
    body = resp.json()
    assert body["errorCode"] == "AI_001"


# ---- E1 telemetry surfaces per-call dimensions ------------------------


def test_analyze_endpoint_e1_telemetry_records_template_and_image_count(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch as _patch

    async def _fake_invoke(**_kw: Any) -> str:
        return "ok"

    monkeypatch.setattr(
        "hearqa_ai.multi_image.agent._invoke", _fake_invoke,
    )

    with _patch("hearqa_ai.shared.telemetry.log") as mock_log:
        resp = client.post(
            "/v1/multi-image/analyze",
            json={
                "images": ["aGVsbG8="] * 3,
                "template": "exam",
                "language": "pt-BR",
            },
        )
        assert resp.status_code == 200

        # Find the ai_call_complete event.
        calls = [
            c
            for c in mock_log.info.call_args_list
            if c.args and c.args[0] == "ai_call_complete"
        ]
        assert len(calls) == 1
        payload = dict(calls[0].kwargs)

    assert payload["template"] == "exam"
    assert payload["locale"] == "pt-BR"
    custom = payload["custom"]
    assert custom["image_count"] == 3
    assert custom["batch_count"] == 1
