"""POST /v1/session-summary — Python owns the full session-summary lifecycle.

A2 redo (2026-05-30): the first cut of this endpoint had Java doing the
DDB read + PII redaction + structured-data forwarding, with Python
running only the Bedrock call. That kept Python as a "stateless AI
service" but coupled its evolution to Java's API surface — every new
Python feature would have needed a new Java endpoint.

This redo moves the entire lifecycle here:

  1. Read UserSession from DDB (template / subject / duration)
  2. If not force, return the cached SessionSummary
  3. Read all SessionMessages for the session
  4. PII-redact transcript / Q&A / photo OCR snippets
  5. Build the prompt via the shared live-AI persona prefix +
     locale tone hints (B1 single source of truth invariant)
  6. Run the Bedrock agent (PydanticAI tool_use → structured output)
  7. Enforce the 500-summary-per-user soft cap (delete oldest if over)
  8. Write the new SessionSummary with a partial UpdateExpression that
     touches ONLY the content fields — leaves the share-page lifecycle
     fields (ShareableHash / PngS3Key / PublicShareEnabled / ViewCount)
     untouched so Java's share path can keep writing them safely.
  9. Return the wire-compatible response envelope the frontend already
     consumes (status / sessionId / template / summary / generatedAt /
     ...).

Caller contract: Java's FrontendController.generateSessionSummary
remains the user-facing endpoint and validates Cognito auth. It
forwards ``user_id`` to this endpoint in the request body — there is
no Cognito JWT validation here because this is a trusted server-to-
server call from inside the API Gateway WAF. The CloudFront
``X-Origin-Verify`` shared secret (C3) is the perimeter check.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, APIRouter, Request, status

from hearqa_ai.shared.service_auth import require_service_token

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import pii
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.telemetry import AICallTelemetry
from hearqa_ai.summary.agent import generate_summary
from hearqa_ai.summary.repository import (
    enforce_user_cap,
    get_cached_summary,
    get_session,
    get_session_messages,
    upsert_summary,
)
from hearqa_ai.summary.schemas import (
    AgentSummaryInput,
    PhotoSnippet,
    QaPair,
    SessionSummaryRequest,
    SessionSummaryResponse,
    TemplateType,
    TranscriptLine,
)

log = get_logger(__name__)

# SERVICE-TO-SERVICE ONLY.
#
# These routes spend Bedrock/Titan inference and have NO per-user budget behind
# them (`cached_budget_precheck` is per-user and needs auth, so it cannot
# apply). They were written as internal calls and carried no auth dependency at
# all, on the assumption that `X-Origin-Verify` was the perimeter — but that is
# a CloudFront ORIGIN custom header, added by the CDN to every request from
# anyone, so it proves the request came via our CDN and says nothing about who
# sent it. Anyone could POST here and spend inference.
#
# The dependency is declared on the ROUTER, not per route: a route added to
# this file later inherits the guard instead of silently shipping open.
router = APIRouter(prefix="/v1", tags=["summary"], dependencies=[Depends(require_service_token)])


# SessionMessage type constants — verbatim copy of Java's
# hearqa.api.domain.SessionMessage TYPE_* fields. Source of truth is
# Java (the writer); we read whatever Java writes. Drift here would
# silently skip a message type in the prompt.
_TYPE_TRANSCRIPT = "transcript"
_TYPE_QUESTION = "question"
_TYPE_AI_RESPONSE = "ai_response"
_TYPE_PHOTO = "photo"
_TYPE_DOC_REF = "doc_ref"

# UserSession status constant — DRAFT means never started. A summary
# generation request for a draft returns no_content immediately rather
# than spending Bedrock cycles on an empty session.
_STATUS_DRAFT = "DRAFT"


def _opt_str(v: Any) -> str | None:
    """Narrow `Any` to `str | None` — DDB attribute maps come back
    typed as ``dict[str, Any]`` and we want pyright to enforce the
    string-shape contract at the boundary, not inside the response
    constructors."""
    return v if isinstance(v, str) else None


def _opt_int(v: Any) -> int | None:
    """Narrow `Any` to `int | None`. DDB numeric attributes come back
    as Decimal (and int when small); both convert via `int()` cleanly."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(v)  # Decimal / str / etc.
    except (TypeError, ValueError):
        return None


def _empty_envelope(
    *,
    status_value: str,
    req: SessionSummaryRequest,
    session_template: str | None,
    duration_minutes: int | None,
    message: str,
    error_message: str | None = None,
) -> SessionSummaryResponse:
    """Build the structured non-LLM response envelope. Used for the
    empty-state (no_content) and generation-failed paths."""
    return SessionSummaryResponse(
        status=status_value,  # type: ignore[arg-type]
        sessionId=req.session_id,
        template=session_template or (req.template.value if req.template else "conversation"),
        subject=req.subject,
        language=req.language or "en-US",
        sessionDurationMinutes=duration_minutes,
        message=message,
        errorMessage=error_message,
    )


def _cached_envelope(
    cached: dict[str, object],
    *,
    req: SessionSummaryRequest,
) -> SessionSummaryResponse:
    """Hydrate the cached SessionSummary row into the wire envelope."""
    return SessionSummaryResponse(
        status="cached",
        sessionId=req.session_id,
        template=_opt_str(cached.get("template")) or "conversation",
        subject=_opt_str(cached.get("subject")),
        language=_opt_str(cached.get("language")) or "en-US",
        summary=_opt_str(cached.get("summary")),
        generatedAt=_opt_int(cached.get("generatedAt")),
        sessionDurationMinutes=_opt_int(cached.get("sessionDurationMinutes")),
    )


def _coerce_session_duration(session: dict[str, object] | None) -> int | None:
    """The Java domain computes session_duration_minutes from startTime +
    endTime (or now). We don't have a clean port of that logic here, so
    we fall back to whatever Java may have persisted — UserSession is
    NOT a row where any field 'lastDurationMinutes' lives — so this
    returns None and the caller surfaces None to the response. The
    frontend renders 'Didn't start' / blank when duration is null."""
    # Future: if session_duration_minutes ends up persisted on the
    # row by Java, prefer it. Today it's computed at read-time on the
    # Java side via getSessionDurationMinutesOrNull().
    if session is None:
        return None
    return _opt_int(session.get("sessionDurationMinutes"))


def _has_session_started(session: dict[str, object] | None) -> bool:
    """Mirror of UserSession.hasStarted(): returns True iff startTime
    is set AND status != DRAFT. A DRAFT row + missing startTime is the
    "never started" sentinel — no summary worth generating."""
    if session is None:
        return False
    if session.get("status") == _STATUS_DRAFT:
        return False
    return session.get("startTime") is not None


def _collect_agent_input(
    *,
    req: SessionSummaryRequest,
    session: dict[str, object] | None,
    messages: list[dict[str, object]],
) -> AgentSummaryInput:
    """Group DDB SessionMessage rows by type, PII-redact, and shape
    into the structured agent input. Java's logic ported verbatim
    (FrontendController.buildSummaryRequest)."""
    transcripts: list[TranscriptLine] = []
    qa_pairs: list[QaPair] = []
    photos: list[PhotoSnippet] = []
    doc_count = 0

    for m in messages:
        msg_type = m.get("type")
        if msg_type == _TYPE_TRANSCRIPT:
            content_raw = m.get("content")
            content = pii.redact(content_raw if isinstance(content_raw, str) else "")
            speaker = m.get("speaker")
            transcripts.append(
                TranscriptLine(
                    speaker=speaker if isinstance(speaker, str) else "Speaker",
                    content=content,
                    speaker_is_user=bool(m.get("speakerIsUser")),
                )
            )
        elif msg_type == _TYPE_QUESTION:
            content_raw = m.get("content")
            content = pii.redact(content_raw if isinstance(content_raw, str) else "")
            qa_pairs.append(QaPair(kind="question", content=content))
        elif msg_type == _TYPE_AI_RESPONSE:
            content_raw = m.get("content")
            content = pii.redact(content_raw if isinstance(content_raw, str) else "")
            qa_pairs.append(QaPair(kind="response", content=content))
        elif msg_type == _TYPE_PHOTO:
            ocr_raw = m.get("ocrText") or m.get("content") or ""
            ocr = pii.redact(ocr_raw if isinstance(ocr_raw, str) else "")
            photos.append(PhotoSnippet(ocr_text=ocr))
        elif msg_type == _TYPE_DOC_REF:
            doc_count += 1

    # Template resolution order: session row → request override →
    # default. Same precedence Java used in generateSummaryInternal.
    template_value: str | None = None
    if session is not None and isinstance(session.get("template"), str):
        template_value = session["template"]  # type: ignore[assignment]
    elif req.template is not None:
        template_value = req.template.value
    if not template_value or template_value not in {t.value for t in TemplateType}:
        template_value = TemplateType.CONVERSATION.value

    # Subject resolution order: session row → request override.
    subject_value: str | None = None
    if session is not None and isinstance(session.get("subject"), str):
        subject_value = session["subject"]  # type: ignore[assignment]
    elif req.subject:
        subject_value = req.subject

    return AgentSummaryInput(
        template=TemplateType(template_value),
        subject=subject_value,
        language=req.language or "en-US",
        transcripts=transcripts,
        qa_pairs=qa_pairs,
        photos=photos,
        doc_count=doc_count,
        session_duration_minutes=_coerce_session_duration(session),
    )


def _request_count(session: dict[str, object] | None) -> int:
    if session is None:
        return 0
    rc = session.get("requestCount")
    return int(rc) if isinstance(rc, int) else 0


@router.post(
    "/session-summary",
    status_code=status.HTTP_200_OK,
    response_model=SessionSummaryResponse,
)
async def session_summary_endpoint(
    req: SessionSummaryRequest,
    request: Request,
) -> SessionSummaryResponse:
    """Generate (or fetch cached) summary for one session."""
    async with AICallTelemetry(
        endpoint="/v1/session-summary",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.user_id = req.user_id
        t.session_id = req.session_id
        t.locale = req.language
        if req.template is not None:
            t.template = req.template.value
        t.custom["force"] = req.force

        # 1. Optional cached read (force=False).
        if not req.force:
            try:
                cached = await get_cached_summary(req.user_id, req.session_id)
            except Exception:
                log.exception("summary_cached_read_failed", user_id=req.user_id, session_id=req.session_id)
                cached = None
            if cached is not None:
                t.custom["status"] = "cached"
                return _cached_envelope(cached, req=req)

        # 2. Read session context.
        try:
            session = await get_session(req.user_id, req.session_id)
        except Exception:
            log.exception("summary_session_read_failed", user_id=req.user_id, session_id=req.session_id)
            session = None

        # 3. Read all SessionMessage rows for the session.
        try:
            messages = await get_session_messages(req.user_id, req.session_id)
        except Exception:
            log.exception("summary_messages_read_failed", user_id=req.user_id, session_id=req.session_id)
            messages = []

        has_messages = len(messages) > 0
        has_ai_history = _request_count(session) > 0
        started = _has_session_started(session)

        if (not has_messages and not has_ai_history) or not started:
            t.custom["status"] = "no_content"
            return _empty_envelope(
                status_value="no_content",
                req=req,
                session_template=_opt_str(session.get("template")) if session else None,
                duration_minutes=_coerce_session_duration(session),
                message="This session has no captured content to summarize yet.",
            )

        # 4. Build the structured agent input + run the model.
        agent_input = _collect_agent_input(req=req, session=session, messages=messages)
        t.template = agent_input.template.value
        t.locale = agent_input.language
        t.history_size = len(messages)
        t.custom["transcript_lines"] = len(agent_input.transcripts)
        t.custom["qa_pairs"] = len(agent_input.qa_pairs)
        t.custom["photo_snippets"] = len(agent_input.photos)
        t.custom["doc_count"] = agent_input.doc_count
        t.custom["duration_minutes"] = agent_input.session_duration_minutes
        t.model_id = get_settings().bedrock_primary_model_id

        try:
            agent_output = await generate_summary(agent_input)
        except Exception as exc:
            t.error_code = "SUMMARY_GENERATION_FAILED"
            t.custom["status"] = "generation_failed"
            log.warning(
                "summary_generation_failed",
                user_id=req.user_id,
                session_id=req.session_id,
                error_type=type(exc).__name__,
            )
            return _empty_envelope(
                status_value="generation_failed",
                req=req,
                session_template=agent_input.template.value,
                duration_minutes=agent_input.session_duration_minutes,
                message="AI summary generation failed. Please try again.",
                error_message=str(exc) or "unknown error",
            )

        # 5. Serialise to JSON for storage. The frontend reads this JSON
        #    string and parses the four-section structure.
        summary_json = json.dumps(
            {
                "keyPoints": agent_output.key_points,
                "actionItems": agent_output.action_items,
                "questionsAndAnswers": agent_output.questions_and_answers,
                "highlights": agent_output.highlights,
            },
            ensure_ascii=False,
        )

        # 6. Cap enforcement + partial-write upsert.
        try:
            await enforce_user_cap(req.user_id)
        except Exception:
            log.warning(
                "summary_cap_enforce_failed",
                user_id=req.user_id,
                session_id=req.session_id,
            )
        try:
            await upsert_summary(
                user_id=req.user_id,
                session_id=req.session_id,
                template=agent_input.template.value,
                subject=agent_input.subject,
                language=agent_input.language,
                summary_json=summary_json,
                session_duration_minutes=agent_input.session_duration_minutes,
            )
        except Exception as exc:
            t.custom["status"] = "ok_persist_failed"
            log.warning(
                "summary_persist_failed",
                user_id=req.user_id,
                session_id=req.session_id,
                error_type=type(exc).__name__,
            )
            # Non-fatal: return the summary even when the persist fails.
            return SessionSummaryResponse(
                status="ok",
                sessionId=req.session_id,
                template=agent_input.template.value,
                subject=agent_input.subject,
                language=agent_input.language,
                summary=summary_json,
                generatedAt=None,
                sessionDurationMinutes=agent_input.session_duration_minutes,
                messagesUsed=len(messages),
                errorMessage=f"summary persist failed: {exc}",
            )

        t.custom["status"] = "ok"
        log.info(
            "summary_persisted",
            user_id=req.user_id,
            session_id=req.session_id,
            messages_used=len(messages),
            template=agent_input.template.value,
        )

        return SessionSummaryResponse(
            status="ok",
            sessionId=req.session_id,
            template=agent_input.template.value,
            subject=agent_input.subject,
            language=agent_input.language,
            summary=summary_json,
            generatedAt=None,  # the persisted row carries the canonical timestamp; frontend ignores absence
            sessionDurationMinutes=agent_input.session_duration_minutes,
            messagesUsed=len(messages),
        )
