"""Tests for hearqa_ai.summary — A2 redo.

DDB + Bedrock are mocked at the repository / agent boundaries so the
suite stays hermetic. The non-Bedrock pieces (prompt assembly, type
grouping, PII redaction, cache hit) are exercised against real code.

Asserts:
  - Cached read short-circuits without calling DDB queries / Bedrock
  - Empty / never-started session returns no_content envelope
  - SessionMessage rows group correctly by type (transcript / question
    / ai_response / photo / doc_ref) → AgentSummaryInput
  - PII redaction fires on transcript / Q&A / photo OCR content
  - Persona prefix on the prompt is shared with the live-AI builder
  - Agent failure returns generation_failed envelope (never 5xx)
  - Persist failure returns ok envelope with errorMessage attached
  - 500-per-user cap is enforced before write
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from hearqa_ai.live_ai.prompt_builder import _TEMPLATE_PREFIXES
from hearqa_ai.live_ai.schemas import TemplateType as LiveAiTemplateType
from hearqa_ai.shared.pii import EMAIL_TOKEN, PHONE_TOKEN
from hearqa_ai.summary.agent import _build_agent, generate_summary
from hearqa_ai.summary.prompt import (
    MAX_PHOTOS_IN_SUMMARY,
    PHOTO_OCR_MAX_CHARS,
    QUESTION_MAX_CHARS,
    RESPONSE_MAX_CHARS,
    build_summary_prompt,
)
from hearqa_ai.summary.schemas import (
    AgentSummaryInput,
    AgentSummaryOutput,
    PhotoSnippet,
    QaPair,
    TemplateType,
    TranscriptLine,
)


def setup_function() -> None:
    """Reset the agent factory cache so per-test TestModel overrides
    do not bleed."""
    _build_agent.cache_clear()


# ---- Prompt assembly (still exercised post-redo) ---------------------------


def test_persona_prefix_matches_live_ai_for_same_template() -> None:
    """B1 invariant: persona prefix lives ONLY in the live-AI builder."""
    inp = AgentSummaryInput(template=TemplateType.INTERVIEW)
    prompt = build_summary_prompt(inp)
    expected_prefix = _TEMPLATE_PREFIXES[LiveAiTemplateType.INTERVIEW]
    assert prompt.startswith(expected_prefix)


def test_summary_focus_block_per_template() -> None:
    needles = {
        TemplateType.INTERVIEW: "candidate's answers",
        TemplateType.EXAM: "correct answers",
        TemplateType.CERTIFICATION: "standards cited",
        TemplateType.PRESENTATION: "audience",
        TemplateType.CONVERSATION: "decisions reached",
        TemplateType.PRACTICE: "practice session",
    }
    for template, needle in needles.items():
        prompt = build_summary_prompt(AgentSummaryInput(template=template))
        assert "SUMMARY FOCUS:" in prompt
        assert needle in prompt


def test_transcript_renders_speaker_and_self_marker() -> None:
    inp = AgentSummaryInput(
        template=TemplateType.CONVERSATION,
        transcripts=[
            TranscriptLine(speaker="Alice", content="Hello there.", speaker_is_user=False),
            TranscriptLine(speaker="Bob", content="Hi back.", speaker_is_user=True),
        ],
    )
    prompt = build_summary_prompt(inp)
    assert "[Alice]: Hello there." in prompt
    assert "[Bob (you)]: Hi back." in prompt


def test_qa_renumbers_questions_and_responses() -> None:
    inp = AgentSummaryInput(
        template=TemplateType.INTERVIEW,
        qa_pairs=[
            QaPair(kind="question", content="What is X?"),
            QaPair(kind="response", content="X is Y."),
            QaPair(kind="question", content="What about Z?"),
            QaPair(kind="response", content="Z is W."),
        ],
    )
    prompt = build_summary_prompt(inp)
    assert "Q1: What is X?" in prompt
    assert "A1: X is Y." in prompt
    assert "Q2: What about Z?" in prompt
    assert "A2: Z is W." in prompt


def test_photos_cap_and_placeholder() -> None:
    photos = [PhotoSnippet(ocr_text=f"photo{i}") for i in range(MAX_PHOTOS_IN_SUMMARY + 5)]
    inp = AgentSummaryInput(template=TemplateType.EXAM, photos=photos)
    prompt = build_summary_prompt(inp)
    assert f"PHOTOS CAPTURED ({len(photos)}):" in prompt
    assert "and 5 more photos" in prompt

    blank = AgentSummaryInput(
        template=TemplateType.EXAM, photos=[PhotoSnippet(ocr_text="")],
    )
    assert "[no OCR available]" in build_summary_prompt(blank)


def test_truncation_caps() -> None:
    huge_q = "a" * (QUESTION_MAX_CHARS + 100)
    huge_a = "b" * (RESPONSE_MAX_CHARS + 100)
    huge_ocr = "z" * (PHOTO_OCR_MAX_CHARS + 100)
    inp = AgentSummaryInput(
        template=TemplateType.INTERVIEW,
        qa_pairs=[
            QaPair(kind="question", content=huge_q),
            QaPair(kind="response", content=huge_a),
        ],
        photos=[PhotoSnippet(ocr_text=huge_ocr)],
    )
    prompt = build_summary_prompt(inp)
    assert huge_q not in prompt
    assert huge_a not in prompt
    assert huge_ocr not in prompt


# ---- Agent + PydanticAI structured output (unchanged) --------------------


@pytest.mark.asyncio
async def test_agent_returns_typed_response_via_pydantic_ai() -> None:
    from pydantic_ai.models.test import TestModel
    expected = AgentSummaryOutput(
        key_points=["Discussed pricing"],
        action_items=["Send proposal"],
        questions_and_answers=["Q: budget? — A: 50k"],
        highlights=["Strong rapport"],
    )
    fake_agent = _build_agent().override(
        model=TestModel(custom_output_args=expected.model_dump()),
    )
    with fake_agent:
        result = await generate_summary(AgentSummaryInput(template=TemplateType.CONVERSATION))
    assert isinstance(result, AgentSummaryOutput)
    assert result.key_points == ["Discussed pricing"]


# ---- HTTP endpoint with full DDB orchestration mocked --------------------


_SESSION_ACTIVE = {
    "template": "conversation",
    "subject": "Acme pricing call",
    "status": "ACTIVE",
    "startTime": "2026-05-30T10:00:00",
    "requestCount": 3,
    "sessionDurationMinutes": 30,
}


def _msg(type_: str, content: str, **extra: object) -> dict[str, object]:
    base: dict[str, object] = {"type": type_, "content": content, "createdAt": 1730000000}
    base.update(extra)
    return base


def test_cached_hit_short_circuits_dynamodb_and_bedrock(client: TestClient) -> None:
    """force=False + a cached row returns immediately without calling
    get_session / get_session_messages / agent."""
    cached_row = {
        "template": "interview",
        "subject": "PM Interview",
        "language": "en-US",
        "summary": '{"keyPoints":["x"],"actionItems":[],"questionsAndAnswers":[],"highlights":[]}',
        "generatedAt": 1730000001,
        "sessionDurationMinutes": 25,
    }
    with patch(
        "hearqa_ai.summary.router.get_cached_summary",
        new=AsyncMock(return_value=cached_row),
    ), patch(
        "hearqa_ai.summary.router.get_session",
        new=AsyncMock(),
    ) as mock_session, patch(
        "hearqa_ai.summary.router.get_session_messages",
        new=AsyncMock(),
    ) as mock_messages, patch(
        "hearqa_ai.summary.router.generate_summary",
        new=AsyncMock(),
    ) as mock_agent:
        response = client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": False},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cached"
    assert body["template"] == "interview"
    assert body["summary"] == cached_row["summary"]
    # Critical: no downstream calls when we have a cache hit.
    mock_session.assert_not_awaited()
    mock_messages.assert_not_awaited()
    mock_agent.assert_not_awaited()


def test_force_true_bypasses_cache(client: TestClient) -> None:
    """When force=True we skip the cached read entirely so even a
    populated cache forces regeneration."""
    canned_output = AgentSummaryOutput(
        key_points=["new"],
        action_items=[],
        questions_and_answers=[],
        highlights=[],
    )
    with patch(
        "hearqa_ai.summary.router.get_cached_summary",
        new=AsyncMock(),
    ) as mock_cached, patch(
        "hearqa_ai.summary.router.get_session",
        new=AsyncMock(return_value=_SESSION_ACTIVE),
    ), patch(
        "hearqa_ai.summary.router.get_session_messages",
        new=AsyncMock(return_value=[_msg("question", "?"), _msg("ai_response", "!")]),
    ), patch(
        "hearqa_ai.summary.router.generate_summary",
        new=AsyncMock(return_value=canned_output),
    ), patch(
        "hearqa_ai.summary.router.enforce_user_cap",
        new=AsyncMock(),
    ), patch(
        "hearqa_ai.summary.router.upsert_summary",
        new=AsyncMock(),
    ):
        response = client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": True},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    # The cached read is the canary — force=True means we never check.
    mock_cached.assert_not_awaited()


def test_no_content_when_session_never_started(client: TestClient) -> None:
    """A DRAFT row with no startTime returns the no_content envelope
    rather than calling Bedrock."""
    draft = {
        "template": "conversation",
        "status": "DRAFT",
        "startTime": None,
        "requestCount": 0,
    }
    with patch(
        "hearqa_ai.summary.router.get_cached_summary",
        new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.summary.router.get_session",
        new=AsyncMock(return_value=draft),
    ), patch(
        "hearqa_ai.summary.router.get_session_messages",
        new=AsyncMock(return_value=[]),
    ), patch(
        "hearqa_ai.summary.router.generate_summary",
        new=AsyncMock(),
    ) as mock_agent:
        response = client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": False},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "no_content"
    assert "no captured content" in body["message"]
    mock_agent.assert_not_awaited()


def test_pii_redaction_applied_before_agent(client: TestClient) -> None:
    """Transcript / Q&A / photo OCR carrying email + phone are PII-
    redacted in the AgentSummaryInput the agent sees."""
    seen_input: dict[str, AgentSummaryInput] = {}

    async def _capture_input(req: AgentSummaryInput) -> AgentSummaryOutput:
        seen_input["req"] = req
        return AgentSummaryOutput()

    messages = [
        _msg("transcript", "Reach me at alice@example.com or +1 (415) 555-1234.", speaker="Alice"),
        _msg("question", "Email me at bob@test.io after."),
        _msg("ai_response", "Sure — calling 555-867-5309."),
        _msg("photo", "", ocrText="receipt: charge to card.com from m@x.io"),
    ]
    with patch(
        "hearqa_ai.summary.router.get_cached_summary",
        new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.summary.router.get_session",
        new=AsyncMock(return_value=_SESSION_ACTIVE),
    ), patch(
        "hearqa_ai.summary.router.get_session_messages",
        new=AsyncMock(return_value=messages),
    ), patch(
        "hearqa_ai.summary.router.generate_summary",
        new=_capture_input,
    ), patch(
        "hearqa_ai.summary.router.enforce_user_cap", new=AsyncMock(),
    ), patch(
        "hearqa_ai.summary.router.upsert_summary", new=AsyncMock(),
    ):
        response = client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": False},
        )

    assert response.status_code == 200
    inp = seen_input["req"]
    transcript_blob = " ".join(t.content for t in inp.transcripts)
    qa_blob = " ".join(q.content for q in inp.qa_pairs)
    photo_blob = " ".join(p.ocr_text for p in inp.photos)
    # Redaction tokens present.
    assert EMAIL_TOKEN in transcript_blob
    assert PHONE_TOKEN in transcript_blob
    assert EMAIL_TOKEN in qa_blob
    assert EMAIL_TOKEN in photo_blob
    # Raw values absent.
    assert "alice@example.com" not in transcript_blob
    assert "bob@test.io" not in qa_blob
    assert "m@x.io" not in photo_blob


def test_message_grouping_by_type(client: TestClient) -> None:
    """SessionMessage rows split into the right AgentSummaryInput buckets."""
    seen_input: dict[str, AgentSummaryInput] = {}

    async def _capture_input(req: AgentSummaryInput) -> AgentSummaryOutput:
        seen_input["req"] = req
        return AgentSummaryOutput()

    messages = [
        _msg("transcript", "line 1", speaker="A"),
        _msg("transcript", "line 2", speaker="B"),
        _msg("question", "q1"),
        _msg("ai_response", "a1"),
        _msg("photo", "p1", ocrText="p1 text"),
        _msg("doc_ref", "d1"),
        _msg("doc_ref", "d2"),
    ]
    with patch(
        "hearqa_ai.summary.router.get_cached_summary", new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.summary.router.get_session", new=AsyncMock(return_value=_SESSION_ACTIVE),
    ), patch(
        "hearqa_ai.summary.router.get_session_messages", new=AsyncMock(return_value=messages),
    ), patch(
        "hearqa_ai.summary.router.generate_summary", new=_capture_input,
    ), patch(
        "hearqa_ai.summary.router.enforce_user_cap", new=AsyncMock(),
    ), patch(
        "hearqa_ai.summary.router.upsert_summary", new=AsyncMock(),
    ):
        client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": False},
        )

    inp = seen_input["req"]
    assert len(inp.transcripts) == 2
    assert len(inp.qa_pairs) == 2
    assert inp.qa_pairs[0].kind == "question"
    assert inp.qa_pairs[1].kind == "response"
    assert len(inp.photos) == 1
    assert inp.doc_count == 2


def test_agent_failure_returns_generation_failed_envelope(client: TestClient) -> None:
    """Bedrock failure must not surface as 5xx; the endpoint returns a
    clean envelope with errorMessage attached."""

    async def _boom(req: AgentSummaryInput) -> AgentSummaryOutput:
        raise RuntimeError("bedrock blew up")

    with patch(
        "hearqa_ai.summary.router.get_cached_summary", new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.summary.router.get_session", new=AsyncMock(return_value=_SESSION_ACTIVE),
    ), patch(
        "hearqa_ai.summary.router.get_session_messages",
        new=AsyncMock(return_value=[_msg("question", "q1")]),
    ), patch(
        "hearqa_ai.summary.router.generate_summary", new=_boom,
    ), patch(
        "hearqa_ai.summary.router.enforce_user_cap", new=AsyncMock(),
    ), patch(
        "hearqa_ai.summary.router.upsert_summary", new=AsyncMock(),
    ):
        response = client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": False},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "generation_failed"
    assert "bedrock blew up" in body["errorMessage"]


def test_persist_failure_surfaces_summary_with_warning(client: TestClient) -> None:
    """A DDB write failure should NOT discard the generated summary —
    the user already paid the Bedrock cost; surface it with an
    errorMessage and let the next /v1/session-summary call retry."""
    canned_output = AgentSummaryOutput(key_points=["x"])

    async def _persist_boom(**_: object) -> None:
        raise RuntimeError("ddb throttled")

    with patch(
        "hearqa_ai.summary.router.get_cached_summary", new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.summary.router.get_session", new=AsyncMock(return_value=_SESSION_ACTIVE),
    ), patch(
        "hearqa_ai.summary.router.get_session_messages",
        new=AsyncMock(return_value=[_msg("question", "q")]),
    ), patch(
        "hearqa_ai.summary.router.generate_summary",
        new=AsyncMock(return_value=canned_output),
    ), patch(
        "hearqa_ai.summary.router.enforce_user_cap", new=AsyncMock(),
    ), patch(
        "hearqa_ai.summary.router.upsert_summary", new=_persist_boom,
    ):
        response = client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": True},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["summary"] is not None
    assert "ddb throttled" in (body["errorMessage"] or "")


def test_cap_enforced_before_write(client: TestClient) -> None:
    """enforce_user_cap fires BEFORE upsert_summary so the new write
    counts toward the 500-row budget."""
    call_order: list[str] = []

    async def _cap(_user_id: str) -> None:
        call_order.append("enforce_cap")

    async def _upsert(**_: object) -> None:
        call_order.append("upsert")

    with patch(
        "hearqa_ai.summary.router.get_cached_summary", new=AsyncMock(return_value=None),
    ), patch(
        "hearqa_ai.summary.router.get_session", new=AsyncMock(return_value=_SESSION_ACTIVE),
    ), patch(
        "hearqa_ai.summary.router.get_session_messages",
        new=AsyncMock(return_value=[_msg("question", "q")]),
    ), patch(
        "hearqa_ai.summary.router.generate_summary",
        new=AsyncMock(return_value=AgentSummaryOutput()),
    ), patch(
        "hearqa_ai.summary.router.enforce_user_cap", new=_cap,
    ), patch(
        "hearqa_ai.summary.router.upsert_summary", new=_upsert,
    ):
        client.post(
            "/v1/session-summary",
            json={"user_id": "u1", "session_id": "s1", "force": True},
        )

    assert call_order == ["enforce_cap", "upsert"]


# ---- Request schema validation -------------------------------------------


def test_router_rejects_missing_user_id(client: TestClient) -> None:
    response = client.post(
        "/v1/session-summary", json={"session_id": "s1"},
    )
    assert response.status_code == 422


def test_router_rejects_missing_session_id(client: TestClient) -> None:
    response = client.post(
        "/v1/session-summary", json={"user_id": "u1"},
    )
    assert response.status_code == 422


def test_router_rejects_invalid_template(client: TestClient) -> None:
    response = client.post(
        "/v1/session-summary",
        json={"user_id": "u1", "session_id": "s1", "template": "not_a_template"},
    )
    assert response.status_code == 422
