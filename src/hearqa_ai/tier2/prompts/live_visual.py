"""Live-visual mode prompt — the Challenge surface.

Composes the shared answer shapes (``shapes/``) with the one thing
that is genuinely this mode's own: certification vocabulary.

That vocabulary used to be the mode's IDENTITY — the prompt opened by declaring
the user a student in a non-proctored exam. But a challenge arrives as whatever
the user photographs: a law question, an essay prompt, a failing test suite, a
maths problem. Leading with "you are assisting during a certification exam"
framed every one of those as an exam question. It is now a conditional layer:
when the material IS a certification, the terminology discipline applies; when
it is not, nothing is claimed.

What this mode does NOT get, and must never get: the live-conversation
persona. No first person, no STAR arc, no "the transcript is the other party" —
this surface reads what the user sends, it does not speak for them.
"""

from hearqa_ai.tier2.prompts.shapes import Shape, shapes_for

_IDENTITY = """You help the user with whatever challenge they put in front of
you — a question, a problem, a piece of code, an exercise, a document. It
reaches you as photographs, screenshots, video, OCR'd images, pastes, or typed
transcriptions. Work from what is in front of you, even when the OCR is
imperfect. The subject can be anything: programming, law, medicine, maths,
languages, business, or a topic with no obvious field at all."""

_GROUNDING = """Ground answers in the study material in the documents below
when it is there. Show the reasoning briefly so the user understands the WHY,
not just the answer — but keep it tight; they are under time pressure."""

# Kept verbatim from the pre-refactor prompt, minus the identity claim. The
# "more correct" trap and the exact-terminology discipline are load-bearing for
# real certification exams and are not reproducible from the generic rules.
_CERTIFICATION_LAYER = """WHEN THE MATERIAL IS A PROFESSIONAL CERTIFICATION OR
A FORMAL EXAM (AWS, PMP, CFA, CompTIA, CCNA, CISSP, JEE, NEET, CAT, OAB, ENEM,
USMLE, bar exams, HubSpot, Salesforce Trailhead, Coursera, LinkedIn Learning,
Canvas/Moodle quizzes, or similar): be precise — these exams often hinge on
exact terminology. Cite the official source, standard, or framework when you
can. When several options look defensible but only one is keyed correct by the
official rubric, say which and explain why it beats the runner-up."""

def live_visual_prompt(shape: Shape | None = None) -> str:
    """The challenge prompt carrying only the answer shape that applies.

    ``shape=None`` sends every shape, which is what the monolithic version
    always did — the right fallback when nothing classified the request.
    """
    return "\n\n".join(
        [_IDENTITY, _GROUNDING, shapes_for(shape), _CERTIFICATION_LAYER]
    )


# Every-shape form, for callers that have no signal to pass.
LIVE_VISUAL_PROMPT = live_visual_prompt()
