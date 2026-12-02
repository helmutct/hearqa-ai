"""An image turn must use the words the user typed when no classifier ran.

The gap this pins: `InlineImage.contentType` is documented as the signal that
narrows 23 answer formats down to the one that applies — worth 2/5 → 4/5 on
rule adherence. But the chat composer never produced one (it sends the image
straight to the model rather than paying for a second vision call), so
`_shape_for_turn` returned None on EVERY photo and the dilution the shapes
package exists to remove was still present on Challenge's main case.

The typed text was sitting right there, unused.
"""

from __future__ import annotations

import pytest

from hearqa_ai.tier2.prompts.shapes import Shape
from hearqa_ai.tier2.prompts.shapes.detect import shape_from_ocr, shape_from_text


class TestWordsImplyAShape:
    def test_writing_a_function_is_code_write(self) -> None:
        assert shape_from_text("write a function that merges these intervals") is Shape.CODE_WRITE

    def test_a_problem_statement_is_code_write(self) -> None:
        assert shape_from_text("Given a list of student records, return the top 3") is Shape.CODE_WRITE

    def test_a_failing_test_is_repair_not_write(self) -> None:
        """Repair must win over write. A pasted failure that says 'implement
        the fix' carries both markers, and decomposing existing code is the
        one thing the repair shape forbids."""
        assert shape_from_text("this test is failing, implement the fix") is Shape.CODE_REPAIR

    def test_a_traceback_is_repair(self) -> None:
        assert shape_from_text("Traceback (most recent call last)") is Shape.CODE_REPAIR

    def test_multiple_choice_is_quiz(self) -> None:
        assert shape_from_text("Which of the following is a NoSQL database?") is Shape.QUIZ


class TestItAbstains:
    """A wrong single shape is worse than the full set: it removes the one
    rule the answer needed. Anything ambiguous must return None."""

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "   ",
            "what does this mean?",
            "help me with this",
            "can you explain this function to me",  # prose ABOUT code
            "is this correct?",
        ],
    )
    def test_ambiguous_text_yields_no_shape(self, text: str) -> None:
        assert shape_from_text(text) is None


class TestTheClassifierStillWins:
    """The OCR verdict is the stronger signal and must not be overridden by
    the text fallback — the fallback only fills the gap when it is absent."""

    def test_an_ocr_verdict_decides_on_its_own(self) -> None:
        assert shape_from_ocr("question", "write a function") is Shape.QUIZ

    def test_no_verdict_means_no_answer_from_that_function(self) -> None:
        assert shape_from_ocr(None, "write a function") is None


class TestBareOptionLabelsAreNotAQuiz:
    """`(a)` / `(b)` were quiz markers on their own and misfired on ordinary
    code: `f(a)` and "the wrong value for (a) but not (b)" both became QUIZ —
    the second one turning an actual REPAIR into a quiz. Measured 2 false
    positives in 10 realistic non-quiz messages before this was tightened.

    A label only means multiple-choice when several appear together.
    """

    @pytest.mark.parametrize(
        "text",
        [
            "is f(a) the same as f(b) here?",
            "the function returns the wrong value for (a) but not (b)",
            "call it with (a) and check",
        ],
    )
    def test_a_stray_parenthesis_is_not_a_quiz(self, text: str) -> None:
        assert shape_from_text(text) is not Shape.QUIZ

    def test_a_real_option_list_still_is(self) -> None:
        assert shape_from_text("(i) RDS (ii) DynamoDB (iii) Redshift") is Shape.QUIZ
        assert shape_from_text("(a) true (b) false (c) neither (d) both") is Shape.QUIZ

    def test_two_labels_are_not_enough(self) -> None:
        """Two is where a function call and a two-option question are
        indistinguishable, so the tie goes to abstaining."""
        assert shape_from_text("compare (a) and (b)") is not Shape.QUIZ

    def test_the_repair_reading_survives(self) -> None:
        """The case that regressed: a failure description that happens to
        contain option-shaped parentheses is still a repair."""
        assert shape_from_text(
            "this fails: the function returns the wrong value for (a) but not (b)"
        ) is Shape.CODE_REPAIR


class TestTheWaysPeopleSayItBroke:
    """`_REPAIR_MARKERS` had "failed " and "failing" but not "fails" — so
    "this test fails", the most natural phrasing there is, matched nothing and
    was read as a request to WRITE new code. Repair and write want opposite
    answers (repair must not decompose), so this was not a near miss."""

    @pytest.mark.parametrize(
        "text",
        [
            "this test fails",
            "the build fails on line 12",
            "assertion failure in test_cart",
            "why does this throw an exception?",
            "this doesn't work",
        ],
    )
    def test_a_broken_thing_asks_for_a_repair(self, text: str) -> None:
        assert shape_from_text(text) is Shape.CODE_REPAIR


class TestNoFalsePositivesOnOrdinaryRequests:
    """The whole package abstains rather than guesses: a wrong single shape
    removes the one rule the answer needed. This is the corpus that caught the
    bare-parenthesis bug, kept as a regression floor."""

    @pytest.mark.parametrize(
        "text",
        [
            "what does this code do?",
            "explain the difference between a list and a tuple",
            "is f(a) the same as f(b) here?",
            "summarise this article",
            "translate this to Portuguese",
            "what is the capital of France?",
            "can you read the handwriting in this photo?",
            "what's the total on this receipt?",
            "who wrote this book?",
            "what is this diagram showing?",
        ],
    )
    def test_it_abstains(self, text: str) -> None:
        assert shape_from_text(text) is None


class TestExistingCodeVersusNewCode:
    """The axis the whole code family hangs on: repair must NOT decompose, and
    write must. `_REPAIR_MARKERS` only covered code that THREW — traceback,
    exception, "failed". Measured against 19 ordinary ways of saying "this
    code exists, fix it", 17 were read as WRITE, including "make it faster",
    "what's wrong with this?", "it returns None" and "make the tests pass".

    This corpus is the regression floor for BOTH directions, because widening
    the repair list is exactly how the write path gets broken — a first pass
    with bare "faster" turned "write an efficient solution, faster than
    O(n^2)" into a repair.

    Exercised through `shape_from_ocr("code", ...)`, the PRODUCTION path for a
    photo the OCR classified as code — not only the typed-text fallback.
    """

    ALREADY_WRITTEN = [
        # threw
        "Traceback (most recent call last)", "this test fails",
        "the build fails on line 12", "it crashes on startup",
        "this is broken", "AssertionError: assert 180 == 190",
        # ran, wrong answer — no exception, so the old list saw nothing
        "wrong output for the second case", "it returns None",
        "unexpected result when the list is empty", "off by one somewhere",
        # asking what is wrong
        "what's wrong with this?", "why does this loop forever?",
        "this doesn't work", "find the bug",
        # change what exists
        "make it faster", "speed this up", "improve this", "clean this up",
        "simplify this", "refactor this", "review this",
        # stub / red suite
        "complete this function", "finish this", "make the tests pass",
    ]

    NOT_WRITTEN_YET = [
        "Given a list of meeting intervals, merge the overlapping ones",
        "Write a function that reverses a string",
        "Given an array of integers, return the two indices that sum to target",
        "Implement an LRU cache",
        "Write a program that prints the fibonacci sequence",
        "Given a string, return the longest palindromic substring",
        "Design a rate limiter",
        "Return the k most frequent elements",
        "Sort these records by score descending",
        # The trap: a complexity CONSTRAINT on new code, not an optimise ask.
        "Write an efficient solution, faster than O(n^2)",
    ]

    @pytest.mark.parametrize("text", ALREADY_WRITTEN)
    def test_existing_code_asks_for_a_repair(self, text: str) -> None:
        assert shape_from_ocr("code", text) is Shape.CODE_REPAIR

    @pytest.mark.parametrize("text", NOT_WRITTEN_YET)
    def test_a_fresh_problem_asks_for_code(self, text: str) -> None:
        assert shape_from_ocr("code", text) is Shape.CODE_WRITE

    def test_the_video_path_reads_it_the_same_way(self) -> None:
        """`source_code` from the video extractor routes through the same
        `_code_shape`, so it must not diverge from the photo path."""
        from hearqa_ai.tier2.prompts.shapes.detect import shape_from_video

        assert shape_from_video("source_code", "make it faster") is Shape.CODE_REPAIR
        assert shape_from_video("source_code", "implement an LRU cache") is Shape.CODE_WRITE
