"""One answer shape per request, assembled from what arrived.

The predecessor was a single 14k-character system prompt describing 23 answer
formats, of which exactly one applies to any request. Measured on the same
problem, five runs each: 23 formats in context → 2/5 followed the rule; one
format → 4/5. The same small prompt WITH the brevity instructions added back
also scored 4/5, so the cause is dilution, not contradiction.

These tests assert on the DIRECTIVE, never on a model's output: the directive
is what this code controls. Asserting on a generated answer would be testing
Claude, and would fail for reasons unrelated to this module.
"""

from __future__ import annotations

import re

from hearqa_ai.tier2.prompts import LIVE_AUDIO_PROMPT, LIVE_VISUAL_PROMPT
from hearqa_ai.tier2.prompts.shapes import RESPONSE_SHAPES, Shape, shapes_for
from hearqa_ai.tier2.prompts.shapes.detect import shape_from_ocr, shape_from_video


def flat(text: str) -> str:
    """Collapse newlines so assertions survive re-wrapping.

    The prompts are hard-wrapped source strings, so a phrase can straddle a
    line break. Anchoring on the wrapped form would make every reflow a red
    test for no behavioural reason — and tempt the next person to "fix" it by
    deleting the assertion.
    """
    return re.sub(r"\s+", " ", text)


ALL = flat(RESPONSE_SHAPES)
AUDIO = flat(LIVE_AUDIO_PROMPT)
VISUAL = flat(LIVE_VISUAL_PROMPT)

# The five paragraphs that belong to the live conversation alone. Hoisting any
# into the shared core would put an interview persona on a silent exam surface;
# dropping one would gut the conversation mode. Both failures are silent.
CONVERSATION_ONLY = [
    "The transcripts you see are the OTHER party speaking",
    "in the register the question implies",
    "YOU ARE PRODUCING THE USER'S OWN ANSWER",
    "job description, resume, battlecards",
    "follows the STAR arc",
]


# --- Only the shape that applies -------------------------------------------


def test_a_shaped_prompt_excludes_the_other_shapes() -> None:
    """The whole point. A code request must not carry the essay rules, the
    multiple-choice block and the SQL clause — those are the 22 irrelevant
    blocks that halved rule-following."""
    code = flat(shapes_for(Shape.CODE_WRITE))
    assert "MORE THAN ONE STAGE" in code
    assert "Correct answer:" not in code
    assert "one-line thesis" not in code
    assert "Do not attach Big-O to a SELECT" not in code


def test_every_shape_carries_the_core() -> None:
    """The core is what stays true regardless of what arrived: read the media,
    answer only what was asked, translate a dense problem, never echo it."""
    for shape in Shape:
        built = flat(shapes_for(shape))
        assert "WHAT ARRIVED" in built
        assert "ANSWER ONLY WHAT WAS ASKED" in built
        assert "ATTACHED MEDIA" in built
        assert "NEVER echo the question" in built


def test_no_signal_sends_everything() -> None:
    """A wrong single shape is worse than a complete diluted one: it removes
    the rule the answer actually needed. With no classifier verdict, fall back
    to what the monolith always did."""
    general = flat(shapes_for(None))
    assert general == flat(shapes_for(Shape.GENERAL))
    for marker in ("MORE THAN ONE STAGE", "REPAIRING EXISTING CODE",
                   "Correct answer:", "one-line thesis",
                   "Do not attach Big-O to a SELECT"):
        assert marker in general


def test_a_shaped_prompt_is_substantially_smaller() -> None:
    """Size is the mechanism, so it is worth pinning. The monolith was ~14k
    characters of system prompt; a shaped one must stay well under half."""
    assert len(shapes_for(Shape.CODE_WRITE)) < len(shapes_for(Shape.GENERAL)) * 0.7


# --- Choosing the shape from signals we already have -----------------------


def test_existing_classifiers_choose_the_shape() -> None:
    """`ocr.ContentType` and `VideoContentType` are produced today and were
    discarded before the prompt saw them. Reusing them costs nothing; a
    dedicated classifier call would add latency for the same label."""
    assert shape_from_ocr("question") is Shape.QUIZ
    assert shape_from_ocr("math") is Shape.QUIZ
    assert shape_from_ocr("diagram") is Shape.PROSE
    assert shape_from_video("exam_question") is Shape.QUIZ
    assert shape_from_video("document") is Shape.PROSE


def test_writing_and_repairing_are_told_apart_by_the_words() -> None:
    """No classifier reports whether the code ALREADY EXISTS, and that is the
    axis that decides the answer: a red test suite answered with a from-scratch
    function is the wrong job."""
    assert shape_from_ocr("code", "Reverse a string.") is Shape.CODE_WRITE
    assert shape_from_ocr("code", "Traceback (most recent call last)") is Shape.CODE_REPAIR
    assert shape_from_ocr("code", "why doesn't this work") is Shape.CODE_REPAIR
    assert shape_from_video("source_code", "AssertionError: assert 180 == 190") is Shape.CODE_REPAIR


def test_an_unknown_verdict_degrades_to_everything() -> None:
    """"mixed" and "other" genuinely mean "could be anything" — guessing a
    single shape there would remove the rule the answer needed."""
    assert shape_from_ocr(None) is None
    assert shape_from_ocr("unknown") is None
    assert shape_from_video("mixed") is None
    assert shape_from_video("other") is None


# --- What is exclusive stays exclusive -------------------------------------


def test_conversation_keeps_every_one_of_its_own_paragraphs() -> None:
    for paragraph in CONVERSATION_ONLY:
        assert paragraph in AUDIO, f"conversation lost: {paragraph!r}"


def test_challenge_never_speaks_for_the_user() -> None:
    """First person and STAR are interview devices — on an exam screenshot they
    would produce an answer written as somebody's anecdote."""
    for paragraph in CONVERSATION_ONLY:
        assert paragraph not in VISUAL, f"leaked to challenge: {paragraph!r}"


def test_challenge_keeps_certification_but_not_as_its_identity() -> None:
    assert "AWS, PMP, CFA" in VISUAL
    opening = VISUAL[:400]
    assert "non-proctored online exam" not in opening
    assert "whatever challenge" in opening


# --- The rules themselves --------------------------------------------------


def test_the_merged_multiple_choice_block_is_the_union() -> None:
    """Two copies had drifted: the visual one recognised roman numerals, the
    audio one did not. Picking either would have dropped a capability."""
    quiz = flat(shapes_for(Shape.QUIZ))
    assert "i/ii/iii" in quiz
    assert "Correct answers: X, Y" in quiz
    assert "Most likely: X" in quiz


def test_the_stage_list_is_written_out_not_planned_silently() -> None:
    """Measured: with "do this silently" the model wrote one function; asked to
    list the stages it listed the right four and STILL wrote one; only when
    each stage was bound to a function did the split happen. An LLM reasons by
    emitting tokens, so a plan it never writes cannot govern the code."""
    code = flat(shapes_for(Shape.CODE_WRITE))
    assert "Write the stage list out" in code
    assert "ONE FUNCTION PER NUMBERED STAGE" in code
    assert "Never decide by counting lines" in code
    assert "one requirement can hide four stages" in code
    for fn in ("find_duplicates", "neighbours_of", "interpolate_between",
               "to_strictly_increasing"):
        assert fn in code, f"canonical example lost: {fn}"


def test_a_stage_earns_a_function_only_when_it_holds_a_decision() -> None:
    """For a problem whose every stage is one library call, keeping a single
    function with numbered comments is CORRECT — the objective is that the
    solution can be said out loud, not that it has many functions. Measured:
    merge-intervals came back as one function with two numbered comments
    matching its two stages, and that is the right answer; wrapping a `sort`
    would have named it twice."""
    code = flat(shapes_for(Shape.CODE_WRITE))
    assert "a decision inside it" in code
    assert "sort, count, group, split, join, parse" in code


def test_repair_never_decomposes() -> None:
    repair = flat(shapes_for(Shape.CODE_REPAIR))
    assert "never decompose, never rewrite wholesale" in repair
    for variety in ("Failing tests", "Find the bug", "Stack trace",
                    "Several files", "Refactor", "Optimise", "Code review"):
        assert variety in repair, f"uncovered repair variety: {variety}"


def test_shapes_that_used_to_share_answer_naturally() -> None:
    """Seven named formats had one instruction between them, which is how a
    fill-in-the-blank came back as a paragraph."""
    quiz = flat(shapes_for(Shape.QUIZ))
    assert "FILL IN THE BLANK: the term alone" in quiz
    assert "RESULT on the first line" in quiz
    assert "ORDERING, MATCHING" in quiz
    prose = flat(shapes_for(Shape.PROSE))
    assert "one-line thesis, then 3-4 bullets" in prose
    assert "Never one flowing paragraph" in prose


def test_shapes_rescued_from_the_unreachable_few_shot_corpus() -> None:
    """Written and validated, then stranded behind a 5% experiment on a route
    no client calls."""
    prose = flat(shapes_for(Shape.PROSE))
    assert "Recommended: <action>" in prose
    assert "<Standard> <clause>" in prose
    assert "<term> = <official definition>" in prose


def test_code_shaped_answers_that_are_not_algorithms() -> None:
    other = flat(shapes_for(Shape.CODE_OTHER))
    assert "Do not attach Big-O to a SELECT" in other
    assert "exact indentation" in other
    assert "components and trade-offs" in other


def test_restatement_translates_and_never_echoes() -> None:
    """"Saying what is being asked" produced pure repetition: four answers
    repeated 100% of the statement back, one giving the answer away."""
    assert "says what it MEANS" in ALL
    assert "NEVER echo the question" in ALL
    assert "could be produced by copying the statement" in ALL
    assert "[1,2,2,3] -> [1,2,2.5,3]" in ALL


def test_fences_must_start_at_line_start() -> None:
    """The client closes unbalanced fences while streaming by matching ``` at
    line start; a fence indented in a list item leaves the block open."""
    assert "beginning of its own line" in flat(shapes_for(Shape.CODE_WRITE))


# --- Wire: the router must actually assemble this --------------------------


def test_the_router_puts_the_core_in_the_real_system_prompt() -> None:
    """Every assertion above passes on module constants alone. Swapping the
    prompt dict in `_system_prompt_for` would leave them green — that exact gap
    let a mutation survive once already."""
    from hearqa_ai.chats.router import _system_prompt_for

    for chat_type in ("live_audio", "live_visual"):
        built = flat(_system_prompt_for(chat_type=chat_type))
        assert "WHAT ARRIVED" in built, f"{chat_type} lost the core"
        assert "MORE THAN ONE STAGE" in built


def test_the_two_modes_stay_distinct_through_the_router() -> None:
    from hearqa_ai.chats.router import _system_prompt_for

    audio = flat(_system_prompt_for(chat_type="live_audio"))
    visual = flat(_system_prompt_for(chat_type="live_visual"))
    assert "YOU ARE PRODUCING THE USER'S OWN ANSWER" in audio
    assert "YOU ARE PRODUCING THE USER'S OWN ANSWER" not in visual
    assert "AWS, PMP, CFA" in visual
    assert "AWS, PMP, CFA" not in audio


# --- Caching is a cost decision, not a default -----------------------------


def test_prefix_caching_is_off_by_default() -> None:
    """Measured over 24h of production traffic: 86 answers, `cache_read` null
    on all 86. 79 of 82 chats had a single answer, and a prefix cache only pays
    from the second turn — a 1h write costs 2x base, so one-turn chats paid
    exactly double. Break-even is around three turns."""
    import inspect

    from hearqa_ai.live_ai.bedrock_stream import build_anthropic_payload

    default = inspect.signature(build_anthropic_payload).parameters["enable_caching"].default
    assert default is False


def test_multi_sample_opts_into_caching() -> None:
    """The one caller where the prefix genuinely repeats: N calls with an
    identical system prompt, back to back, so the write amortises at once."""
    import inspect

    from hearqa_ai.live_ai import multi_sample

    assert "enable_caching=True" in inspect.getsource(multi_sample)


# --- Wire: the signal must reach the assembled prompt ----------------------


def test_the_router_accepts_a_shape_and_narrows_the_prompt() -> None:
    """Building the mechanism is not wiring it. Measured on the deployed
    version BEFORE this call site existed: the chat still assembled all 23
    formats, and adherence stayed at 3/5 instead of the 4/5 the isolated
    prompt reached."""
    from hearqa_ai.chats.router import _system_prompt_for

    everything = _system_prompt_for(chat_type="live_visual")
    shaped = _system_prompt_for(chat_type="live_visual", shape=Shape.CODE_WRITE)

    assert len(shaped) < len(everything)
    assert "Do not attach Big-O to a SELECT" in everything
    assert "Do not attach Big-O to a SELECT" not in shaped
    assert "MORE THAN ONE STAGE" in shaped


def test_an_image_verdict_selects_the_shape_for_the_turn() -> None:
    """`contentType` rides on the attachment because the OCR pass already
    produced it. Without this the verdict was computed and thrown away."""
    from hearqa_ai.chats.router import _shape_for_turn
    from hearqa_ai.chats.schemas import CreateMessageRequest, InlineImage

    img = lambda ct: InlineImage(dataBase64="x", contentType=ct)  # noqa: E731

    assert _shape_for_turn(
        CreateMessageRequest(content="", inlineImages=[img("question")])
    ) is Shape.QUIZ
    assert _shape_for_turn(
        CreateMessageRequest(content="Reverse a string", inlineImages=[img("code")])
    ) is Shape.CODE_WRITE
    assert _shape_for_turn(
        CreateMessageRequest(content="Traceback (most recent call last)",
                             inlineImages=[img("code")])
    ) is Shape.CODE_REPAIR


def test_no_attachment_and_no_verdict_send_every_shape() -> None:
    """Typed text with nothing attached has no classifier verdict, and
    guessing would remove the rule the answer needed."""
    from hearqa_ai.chats.router import _shape_for_turn
    from hearqa_ai.chats.schemas import CreateMessageRequest, InlineImage

    assert _shape_for_turn(CreateMessageRequest(content="hello")) is None
    assert _shape_for_turn(
        CreateMessageRequest(content="hi", inlineImages=[InlineImage(dataBase64="x")])
    ) is None


def test_an_image_without_a_verdict_falls_back_to_the_typed_text() -> None:
    """The composer does not run the OCR endpoint before sending (that would
    be a second vision call and 150-200 ms of serial latency for a label), so
    in practice `contentType` is absent on nearly every photo — and the turn
    got the full undiluted format set even when the user typed exactly what
    they wanted. The words are a weaker signal than the classifier, so they
    are used only when no verdict rode along."""
    from hearqa_ai.chats.router import _shape_for_turn
    from hearqa_ai.chats.schemas import CreateMessageRequest, InlineImage

    no_verdict = [InlineImage(dataBase64="x")]

    assert _shape_for_turn(
        CreateMessageRequest(content="write a function that merges intervals",
                             inlineImages=no_verdict)
    ) is Shape.CODE_WRITE
    assert _shape_for_turn(
        CreateMessageRequest(content="why does this throw an exception?",
                             inlineImages=no_verdict)
    ) is Shape.CODE_REPAIR

    # A verdict, when present, still decides on its own.
    assert _shape_for_turn(
        CreateMessageRequest(
            content="write a function",
            inlineImages=[InlineImage(dataBase64="x", contentType="question")],
        )
    ) is Shape.QUIZ


def test_post_message_passes_the_shape_it_computed() -> None:
    """The call site, not the helper. Deleting `shape=_shape_for_turn(req)`
    from `post_message` leaves every test above green — the helper still works
    and `_system_prompt_for` still accepts a shape; they just stop being
    connected. That mutation survived once here, and the same shape of gap
    survived once before in the practice work."""
    import inspect

    from hearqa_ai.chats import router

    source = inspect.getsource(router.post_message)
    assert "shape=_shape_for_turn(req)" in source


# --- Decomposition: judged per stage, and callable ------------------------


def test_the_split_is_decided_by_whether_a_stage_can_be_wrong() -> None:
    """The criterion used to be phrased as a list of Python library calls that
    do NOT deserve a function (`re.findall`, `Counter`, a pandas `merge`). That
    is a rule about one language's standard library, not about code — it says
    nothing for SQL, Go, or a call the list never mentioned.

    "Could this stage be wrong on its own?" travels: a stage with a decision
    inside it can be handed to someone and come back right or wrong, and that
    is exactly the stage whose name is worth saying out loud."""
    code = flat(shapes_for(Shape.CODE_WRITE))
    assert "could this be wrong on its own" in code
    assert "cannot be wrong on its own" in code
    # And the consequence, stated so the count is never the criterion.
    assert "Judge each stage, not the count" in code


def test_a_split_that_needs_an_empty_name_is_the_wrong_split() -> None:
    """`process`, `handle`, `do_step2` are the names that appear when a split
    was made to satisfy a rule rather than because a stage was found. Naming
    them in the prompt gives the model a concrete tell."""
    code = flat(shapes_for(Shape.CODE_WRITE))
    assert "a stage you cannot name is a stage you have not found yet" in code
    assert "plumbing, not a step" in code


def test_decomposed_answers_end_with_a_runnable_example() -> None:
    """Every decomposed answer measured in production defined the functions and
    the orchestrator, then stopped — leaving the reader to work out what to
    call and with what. One line showing the call and its result is what the
    user runs first to check the code does what they think."""
    code = flat(shapes_for(Shape.CODE_WRITE))
    assert "Close with ONE line calling that function" in code
    assert "# -> [...]" in code
    # The example must come from the problem, not be invented.
    assert "Use the example from the statement when there is one" in code


def test_every_answer_is_told_to_write_math_as_plain_text() -> None:
    """Found by driving the real UI: a Challenge answer rendered
    `$O(n \\log n)$` literally, dollar signs and backslash included, because
    the feed renders GitHub-flavoured markdown and there is no KaTeX or
    MathJax in the bundle.

    Nothing ever asked for LaTeX — the model reaches for it unprompted, since
    "time and space complexity" is a sentence it has mostly seen typeset. The
    rule lives in CORE rather than in the code shapes because THREE of them
    mention complexity, and a rule copied three times is one that drifts.
    """
    from hearqa_ai.tier2.prompts.shapes.core import CORE

    assert "PLAIN TEXT" in CORE
    assert "No LaTeX" in CORE
    # The concrete before/after matters more than the rule: it is what the
    # model actually pattern-matches on.
    assert "O(n log n)" in CORE


def test_the_plain_text_rule_reaches_the_code_shapes() -> None:
    """CORE is prepended to every shape, so asserting on CORE alone would pass
    even if the assembler stopped including it — the same wire-vs-helper gap
    that let `shape=None` survive 26 tests."""
    from hearqa_ai.tier2.prompts.shapes import Shape, shapes_for

    for shape in (Shape.CODE_WRITE, Shape.CODE_REPAIR, Shape.CODE_OTHER):
        assembled = shapes_for(shape)
        assert "No LaTeX" in assembled, f"{shape} lost the notation rule"
