"""Map the signals we already produce onto an answer shape.

None of these classifiers is new. ``ocr.ContentType`` and ``VideoContentType``
are populated today during extraction — and were being discarded before the
prompt saw them. ``QuestionKind`` comes from the Tier-1 gate on the live-audio
path. Reusing them costs nothing; a dedicated classifier call would add
150-200 ms to produce a label these already give.

Every mapping degrades to ``None`` (= send every shape) rather than guessing.
A wrong single shape is worse than a complete diluted one: it removes the rule
the answer actually needed.
"""

from __future__ import annotations

from hearqa_ai.tier2.prompts.shapes import Shape

# Whether code ALREADY EXISTS is the axis that separates writing from
# repairing, and no classifier reports it — they only say "this is source
# code". These are the words a failing-test or debugging screenshot carries,
# in the text the user typed or the OCR extracted.
_REPAIR_MARKERS = (
    # It threw / it broke.
    "traceback", "stack trace", "assertionerror", "error:", "exception",
    "failed ", "failing", "fails", "failure", "crash", "broken", "is broken",
    # It ran, and the answer is wrong. No exception, so none of the words
    # above appear — this family was entirely missing.
    "wrong output", "wrong value", "wrong result", "unexpected result",
    "unexpected output", "returns none", "off by one", "incorrect result",
    # The user asking what is wrong.
    "why does", "why is", "what's wrong", "what is wrong", "bug", "debug",
    "doesn't work", "does not work", "not working", "isn't working",
    # Change code that already exists. "make it faster" names no fault at all,
    # yet the code is plainly already written.
    # NOTE: bare "faster" was here and was removed — "write an efficient
    # solution, faster than O(n^2)" is a CONSTRAINT on new code, not a request
    # to optimise something existing. Only the imperative forms qualify.
    "fix ", "refactor", "optimise", "optimize", "improve", "clean up",
    "clean this", "simplify", "make it faster", "make this faster",
    "speed this up", "speed it up", "review this",
    # A stub or a red suite: the file exists and the job is to make it pass.
    "complete this", "finish this", "fill in", "make the tests pass",
    "tests pass", "tests green", "make it pass",
)


def shape_from_ocr(content_type: str | None, text: str = "") -> Shape | None:
    """Answer shape implied by the OCR classifier's verdict on an image."""
    if not content_type:
        return None
    match content_type:
        case "code":
            return _code_shape(text)
        case "question":
            return Shape.QUIZ
        case "math":
            return Shape.QUIZ
        case "diagram" | "text":
            return Shape.PROSE
        case _:
            return None


def shape_from_video(content_type: str | None, text: str = "") -> Shape | None:
    """Answer shape implied by the video extractor's verdict."""
    if not content_type:
        return None
    match content_type:
        case "source_code":
            return _code_shape(text)
        case "exam_question":
            return Shape.QUIZ
        case "document":
            return Shape.PROSE
        case "diagram":
            return Shape.PROSE
        # "mixed" and "other" genuinely mean "could be anything".
        case _:
            return None


def _code_shape(text: str) -> Shape:
    """Writing new code and repairing existing code want opposite answers, and
    the content classifiers cannot tell them apart. The distinction is in the
    words: an error, a failing test or a "why doesn't this…" means the code is
    already there and the job is to locate the fault."""
    low = text.lower()
    if any(m in low for m in _REPAIR_MARKERS):
        return Shape.CODE_REPAIR
    return Shape.CODE_WRITE


# The words a user types when they want code WRITTEN. Deliberately narrow:
# these are imperatives about producing a program, not any mention of code.
# "explain this function" is not here — that is prose about code, and the
# CODE_* shapes would push it toward emitting a solution the user did not ask
# for.
_WRITE_MARKERS = (
    "write a function", "write a program", "write code", "implement",
    "given a list", "given an array", "given a string", "return the",
    "leetcode", "hackerrank", "time complexity", "big-o", "big o",
)

# Words that mark a multiple-choice question regardless of subject. An image
# turn carrying these is a quiz even when no OCR ran.
#
# Bare option labels — "(a)", "(b)", "(i)" — were here and were REMOVED after
# measuring: they matched `f(a)` and "the wrong value for (a) but not (b)",
# turning a plain code question and an actual REPAIR into a quiz. An option
# label only means "multiple choice" when several appear together, which is
# what `_looks_like_option_list` checks; on its own it is just a parenthesis.
_QUIZ_MARKERS = (
    "which of the following", "choose the correct", "select the correct",
    "multiple choice", "true or false", "all of the above", "none of the above",
)

# Option labels only count as a list when at least THREE distinct ones appear
# — the smallest set that cannot be an ordinary parenthesis or a function call.
_OPTION_LABELS = ("(a)", "(b)", "(c)", "(d)", "(i)", "(ii)", "(iii)", "(iv)")


def _looks_like_option_list(low: str) -> bool:
    """True when the text carries an actual menu of choices."""
    return sum(1 for label in _OPTION_LABELS if label in low) >= 3


def shape_from_text(text: str) -> Shape | None:
    """Answer shape implied by the words the user typed.

    The fallback for an image turn when no classifier verdict rode along. It
    exists because the previous behaviour discarded the typed text entirely
    on image turns: a photo sent with "write a function that merges these
    intervals" got the full undifferentiated format set, which is the exact
    dilution the shapes package was built to remove.

    Same discipline as the classifier mappings above — abstain unless the
    words are unambiguous. Repair is checked FIRST because a failing test
    pasted with "implement the fix" is a repair, not a fresh implementation.
    """
    if not text or not text.strip():
        return None
    low = text.lower()
    if any(m in low for m in _REPAIR_MARKERS):
        return Shape.CODE_REPAIR
    if any(m in low for m in _QUIZ_MARKERS) or _looks_like_option_list(low):
        return Shape.QUIZ
    if any(m in low for m in _WRITE_MARKERS):
        return Shape.CODE_WRITE
    return None
