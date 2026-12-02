"""Summary-prompt assembly.

Builds the user-side prompt the summary agent answers. Layout:

  1. Template persona prefix (shared with live-AI — single source of truth)
  2. Header line + subject
  3. Summary focus paragraph (per-template, declarative)
  4. Language directive + per-locale tone hints (shared with live-AI)
  5. Transcript section (capped at TRANSCRIPT_MAX_CHARS, chronological)
  6. Q&A section (chronological, renumbered Q1/A1/Q2/A2/...)
  7. Photos section (OCR text per photo, MAX_PHOTOS_IN_SUMMARY cap)
  8. Doc-references section (count only)
  9. Output instruction — emit via the structured response tool

The model never sees the JSON-shape spec — PydanticAI handles structured
output enforcement via tool_use. The Java version of this code emitted
a literal "respond with this JSON shape" block at the tail; we drop it
here because the contract is the Pydantic schema, not a prose example
the model can drift away from.
"""

from __future__ import annotations

from hearqa_ai.live_ai.prompt_builder import (
    _TEMPLATE_PREFIXES,
    _language_quality_hints,
)
from hearqa_ai.live_ai.schemas import TemplateType as LiveAiTemplateType
from hearqa_ai.summary.schemas import (
    AgentSummaryInput,
    PhotoSnippet,
    QaPair,
    TemplateType,
    TranscriptLine,
)

# Per-section char budgets. Match the values the Java side enforced
# (hearqa.api.model.TruncationBudget) so the cut-over does not silently
# change which content survives the truncation pass.
TRANSCRIPT_MAX_CHARS = 8_000
QUESTION_MAX_CHARS = 500
RESPONSE_MAX_CHARS = 800
PHOTO_OCR_MAX_CHARS = 500
MAX_PHOTOS_IN_SUMMARY = 10


# Per-template summary focus. Verbatim port of the Java
# TemplatePromptBuilder.buildSummaryFocus map — the Java side is being
# deleted, this is the new source of truth.
_SUMMARY_FOCUS: dict[TemplateType, str] = {
    TemplateType.INTERVIEW: (
        "Focus on: questions the interviewer asked, the candidate's "
        "answers, areas where the candidate could improve, recommended "
        "follow-up questions, and an overall fit assessment for the role."
    ),
    TemplateType.EXAM: (
        "Focus on: questions encountered, the correct answers, topics "
        "that need more review, weak areas the student should study, and "
        "a suggested study plan for the next session."
    ),
    TemplateType.CERTIFICATION: (
        "Focus on: topics covered, key references and standards cited, "
        "concepts to review before retaking the exam, and practice "
        "problems the candidate should work through."
    ),
    TemplateType.PRESENTATION: (
        "Focus on: questions from the audience, the presenter's "
        "responses, key points discussed during the Q&A, and follow-up "
        "actions or commitments made."
    ),
    TemplateType.CONVERSATION: (
        "Focus on: key discussion points, decisions reached, action items "
        "with owners, next steps, customer/counterparty objections raised, "
        "and any commitments made by either side."
    ),
    TemplateType.PRACTICE: (
        "Focus on: highlights from the practice session, what the user did "
        "well, what they should improve, and suggested topics to explore in "
        "the next practice run."
    ),
}


def _truncate(text: str, max_chars: int) -> str:
    if not text:
        return ""
    return text if len(text) <= max_chars else text[:max_chars] + "..."


def _render_transcripts(transcripts: list[TranscriptLine]) -> str:
    if not transcripts:
        return ""
    parts: list[str] = [f"TRANSCRIPT ({len(transcripts)} lines):\n"]
    used = 0
    for m in transcripts:
        speaker = m.speaker or "Speaker"
        role = " (you)" if m.speaker_is_user else ""
        line = f"[{speaker}{role}]: {m.content}\n"
        if used + len(line) > TRANSCRIPT_MAX_CHARS:
            parts.append("... [transcript truncated to fit context budget] ...\n")
            break
        parts.append(line)
        used += len(line)
    parts.append("\n")
    return "".join(parts)


def _render_qa(qa_pairs: list[QaPair]) -> str:
    if not qa_pairs:
        return ""
    questions = [p for p in qa_pairs if p.kind == "question"]
    responses = [p for p in qa_pairs if p.kind == "response"]
    parts: list[str] = [
        f"AI QUESTIONS AND ANSWERS ({len(questions)} questions, "
        f"{len(responses)} responses):\n"
    ]
    q_idx = 0
    a_idx = 0
    for p in qa_pairs:
        if p.kind == "question":
            q_idx += 1
            parts.append(f"Q{q_idx}: {_truncate(p.content, QUESTION_MAX_CHARS)}\n")
        else:
            a_idx += 1
            parts.append(f"A{a_idx}: {_truncate(p.content, RESPONSE_MAX_CHARS)}\n")
    parts.append("\n")
    return "".join(parts)


def _render_photos(photos: list[PhotoSnippet]) -> str:
    if not photos:
        return ""
    limit = min(len(photos), MAX_PHOTOS_IN_SUMMARY)
    parts: list[str] = [f"PHOTOS CAPTURED ({len(photos)}):\n"]
    for i in range(limit):
        ocr = photos[i].ocr_text or "[no OCR available]"
        parts.append(f"Photo {i + 1}: {_truncate(ocr, PHOTO_OCR_MAX_CHARS)}\n")
    if len(photos) > limit:
        parts.append(f"... and {len(photos) - limit} more photos\n")
    parts.append("\n")
    return "".join(parts)


def _render_docs(doc_count: int) -> str:
    if doc_count <= 0:
        return ""
    return (
        f"REFERENCED DOCUMENTS: {doc_count} document(s) attached to this "
        "session for AI context.\n\n"
    )


def _template_persona(template: TemplateType) -> str:
    """Look up the live-AI persona prefix for this template.

    The summary schema enum and the live-AI schema enum carry the same
    string values; we coerce to the live-AI enum to share the dict so
    there is exactly one source of truth for the persona copy. If we
    ever add a template that has no live-AI prefix (the Q_AND_A /
    DESIGN cases), the lookup falls back to empty silently.
    """
    return _TEMPLATE_PREFIXES.get(LiveAiTemplateType(template.value), "")


def build_summary_prompt(req: AgentSummaryInput) -> str:
    """Assemble the full user-prompt string the summary agent will answer."""
    parts: list[str] = []

    # 1. Template persona prefix (shared with live-AI).
    prefix = _template_persona(req.template)
    if prefix:
        parts.append(prefix)
        parts.append("\n\n")

    # 2. Header line.
    header = f"Generate a structured session summary for a {req.template.value} session"
    if req.subject and req.subject.strip():
        header += f" about {req.subject.strip()}"
    parts.append(header)
    parts.append(".\n\n")

    # 3. Summary focus.
    focus = _SUMMARY_FOCUS.get(req.template, "")
    if focus:
        parts.append(f"SUMMARY FOCUS: {focus}\n\n")

    # 4. Language directive + per-locale tone hints.
    parts.append(f"LANGUAGE: Respond in {req.language}. Do not mention language choice.\n")
    hints = _language_quality_hints(req.language)
    if hints:
        parts.append(hints)
    parts.append("\n")

    # 5. Transcript.
    parts.append(_render_transcripts(req.transcripts))

    # 6. Q&A.
    parts.append(_render_qa(req.qa_pairs))

    # 7. Photos.
    parts.append(_render_photos(req.photos))

    # 8. Doc references.
    parts.append(_render_docs(req.doc_count))

    # 9. Session duration callout — bottom of the prompt because it
    #    influences calibration but is not the core content.
    if req.session_duration_minutes is not None:
        parts.append(
            f"SESSION DURATION: {req.session_duration_minutes} minutes. "
            "Calibrate the depth of the summary to the session size.\n\n"
        )

    # 10. Output instruction — short, because the structured-response
    #     tool is what actually enforces the shape.
    parts.append(
        "Call the structured response tool to return key_points, "
        "action_items, questions_and_answers, and highlights. Leave a "
        "section empty when the session genuinely has nothing to report "
        "for it — never fabricate filler content."
    )

    return "".join(parts)
