"""B1-fix — template-aware framing for the multi-image analyze prompt.

The CameraController.java multi-image path used to carry its OWN
inline switch over (interview / conversation / presentation /
exam / certification / practice) with hand-rolled context
sentences. That was the THIRD copy of template-specific prompt
logic (the deleted Java TemplatePromptBuilder + Python's
prompt_builder._TEMPLATE_PREFIXES being the others). Three
copies = silent drift when one updates and the others don't.

This module is the single Python home for multi-image template
framing. Adding a new scenario means editing ONE file.

Why a separate framing module from prompt_builder._TEMPLATE_PREFIXES
==================================================================

Live-AI prefixes are for streaming conversational answers in a
SESSION context — the model reads a long system prompt assembling
persona + locale hints + reference context.

Multi-image framing is for ONE non-streaming analysis call where
the model SEES the images and answers ONE question about them. The
prompt is much shorter; the framing is about "the image is X — help
the user with Y." Same scenario names, different prompt shapes.

Sharing the enum + the persona axis lets us preserve B1
(single source of truth in Python) while acknowledging the
different prompt contexts.
"""

from __future__ import annotations

from hearqa_ai.multi_image.schemas import TemplateName

# Multi-image framing per template. Each entry answers the
# question "the image is something the user wants help with;
# WHAT CONTEXT is the user in?" The Java code's hand-rolled
# sentences ported verbatim so the answer voice across the
# migration is identical to today's production output.
_TEMPLATE_FRAMING: dict[TemplateName, str] = {
    "interview": (
        "Context: the user is in a job interview. The image is "
        "something the interviewer is presenting on screen — a "
        "coding challenge, a slide, a JD, a diagram, or a code "
        "snippet shared via Zoom / Meet / Teams. First describe "
        "concretely what you see in the image (the actual problem / "
        "slide content), then help the candidate answer or respond "
        "to it. Do NOT give generic interview-coaching framing; "
        "answer the literal content shown.\n\n"
    ),
    "conversation": (
        "Context: the user is on a business / sales / client call. "
        "The image is something the other party shared on the call "
        "— a slide, a proposal, a contract clause, a dashboard, a "
        "quote. First describe what's on screen, then help the user "
        "respond, ask a sharp follow-up, or address the point.\n\n"
    ),
    "presentation": (
        "Context: the user is delivering a presentation. The image "
        "is one of their own slides or supporting material. Help "
        "them speak to it — key talking points, anticipated "
        "audience questions, deeper context.\n\n"
    ),
    # Exam + certification share the same framing — both are
    # "study material; read together and answer precisely."
    "exam": (
        "These images show different parts of the same study "
        "material. Read them together as one continuous context "
        "and answer the question precisely.\n\n"
    ),
    "certification": (
        "These images show different parts of the same study "
        "material. Read them together as one continuous context "
        "and answer the question precisely.\n\n"
    ),
    "practice": (
        "Context: the user is practising. The image is study "
        "material or a captured challenge. Help them work through "
        "it step by step, explain the reasoning, and verify their "
        "answer when they give one.\n\n"
    ),
}

_DEFAULT_FRAMING = (
    "These images show different parts of the same context. Read "
    "them together and answer the user's question concretely with "
    "reference to what you actually see in the images.\n\n"
)


def framing_for(template: TemplateName | None) -> str:
    """Return the template-specific framing block for the
    multi-image analyze prompt. Falls back to the default when the
    template is None or unknown."""
    if template is None:
        return _DEFAULT_FRAMING
    return _TEMPLATE_FRAMING.get(template, _DEFAULT_FRAMING)


__all__ = ["framing_for"]
