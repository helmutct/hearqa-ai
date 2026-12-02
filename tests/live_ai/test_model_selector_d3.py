"""D3 model selector tests.

Pure-function router — no I/O, no mocks needed beyond LiveAiRequest
construction. Asserts each routing rule + the default fall-through.
"""

from __future__ import annotations

from hearqa_ai.config import get_settings
from hearqa_ai.live_ai.model_selector import select_model
from hearqa_ai.live_ai.schemas import (
    LiveAiRequest,
    PracticeMode,
    PracticeSubType,
    TemplateType,
)


def _req(**overrides: object) -> LiveAiRequest:
    base: dict[str, object] = {"question": "what is 2+2?"}
    base.update(overrides)
    return LiveAiRequest(**base)  # type: ignore[arg-type]


SONNET = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"


def test_settings_have_expected_model_ids() -> None:
    """Pin the production model IDs so a future config typo flips a
    test instead of silently routing everything wrong."""
    s = get_settings()
    assert s.bedrock_primary_model_id == HAIKU
    assert s.bedrock_complex_model_id == SONNET


# ---- Rule 1+2: Coding practice ---------------------------------------------


def test_coding_challenge_generate_routes_to_sonnet() -> None:
    selection = select_model(
        _req(
            template=TemplateType.PRACTICE,
            mode=PracticeMode.GENERATE_CHALLENGE,
            practice_sub_type=PracticeSubType.CODING,
            question_number=1,
            total_questions=5,
        ),
    )
    assert selection.model_id == SONNET
    assert selection.is_complex is True
    assert selection.reason == "practice_coding"


def test_coding_evaluation_routes_to_sonnet() -> None:
    selection = select_model(
        _req(
            template=TemplateType.PRACTICE,
            mode=PracticeMode.EVALUATE_RESPONSE,
            practice_sub_type=PracticeSubType.CODING,
            challenge_context="Write fizzbuzz.",
        ),
    )
    assert selection.model_id == SONNET
    assert selection.reason == "practice_coding"


def test_non_coding_practice_does_not_force_sonnet() -> None:
    """Other practice sub-types stay on Haiku — they don't have the
    same code-quality / edge-case correctness pressure."""
    selection = select_model(
        _req(
            template=TemplateType.PRACTICE,
            mode=PracticeMode.GENERATE_CHALLENGE,
            practice_sub_type=PracticeSubType.MOCK_INTERVIEW,
            question_number=1,
            total_questions=5,
        ),
    )
    assert selection.model_id == HAIKU


# ---- Rule 3: Certification + complexity ------------------------------------


def test_certification_with_complexity_token_routes_to_sonnet() -> None:
    selection = select_model(
        _req(
            template=TemplateType.CERTIFICATION,
            question=(
                "Compare AWS S3 storage classes for a multi-tier "
                "data warehouse workload."
            ),
        ),
    )
    assert selection.model_id == SONNET
    assert selection.reason == "certification_complex"


def test_certification_multi_clause_routes_to_sonnet() -> None:
    selection = select_model(
        _req(
            template=TemplateType.CERTIFICATION,
            question=(
                "Which of these is correct, and why, but also "
                "consider the trade-offs because cost matters?"
            ),
        ),
    )
    assert selection.model_id == SONNET


def test_certification_simple_question_stays_on_haiku() -> None:
    """A short factual cert question doesn't need Sonnet — Haiku
    handles definitional Q just fine and the cost difference matters
    at scale."""
    selection = select_model(
        _req(
            template=TemplateType.CERTIFICATION,
            question="What does IAM stand for?",
        ),
    )
    assert selection.model_id == HAIKU


def test_complexity_token_outside_certification_does_not_route_sonnet() -> None:
    """Complexity tokens only matter under certification template.
    Conversational 'compare these two options' is fine on Haiku."""
    selection = select_model(
        _req(
            template=TemplateType.CONVERSATION,
            question="Compare option A and option B for me.",
        ),
    )
    assert selection.model_id == HAIKU


# ---- Rule 4: Code block in long question -----------------------------------


def test_code_block_with_long_question_routes_to_sonnet() -> None:
    long_code_q = (
        "Here is the function:\n```python\n"
        + "def quicksort(arr):\n    pass\n" * 30
        + "```\nWhat is its time complexity?"
    )
    assert len(long_code_q) >= 500
    selection = select_model(_req(question=long_code_q))
    assert selection.model_id == SONNET
    assert selection.reason == "code_block_in_long_question"


def test_short_code_question_stays_on_haiku() -> None:
    """A brief code snippet doesn't trigger — the rule wants
    substantial code-analysis surface, not a one-liner."""
    short = "```python\nx = 1\n```\nWhat does this do?"
    assert len(short) < 500
    selection = select_model(_req(question=short))
    assert selection.model_id == HAIKU


def test_long_question_without_code_stays_on_haiku() -> None:
    """Long but no code block AND no complexity token → still Haiku.
    Length alone isn't sufficient — the user might just be verbose."""
    long_chat = "I want to tell you about my day. " * 50
    assert len(long_chat) >= 500
    selection = select_model(_req(question=long_chat))
    assert selection.model_id == HAIKU


# ---- Rule 5: Very long + complex ------------------------------------------


def test_very_long_question_with_complexity_token_routes_to_sonnet() -> None:
    long_complex = (
        "Walk through my reasoning step by step and tell me where I'm wrong. "
        * 30
    )
    assert len(long_complex) >= 1500
    selection = select_model(_req(question=long_complex))
    assert selection.model_id == SONNET
    assert selection.reason == "long_complex_question"


def test_very_long_question_without_complexity_stays_on_haiku() -> None:
    long_no_complex = "I went to the store and bought some apples. " * 50
    assert len(long_no_complex) >= 1500
    selection = select_model(_req(question=long_no_complex))
    assert selection.model_id == HAIKU


# ---- Default fall-through --------------------------------------------------


def test_simple_question_routes_to_haiku() -> None:
    selection = select_model(_req(question="hello, how are you?"))
    assert selection.model_id == HAIKU
    assert selection.is_complex is False
    assert selection.reason == "default_haiku"


def test_empty_question_routes_to_haiku_without_crash() -> None:
    """Defensive — Pydantic min_length blocks empty in production but
    the selector handles it gracefully if it ever flows through."""
    selection = select_model(_req(question="?"))
    assert selection.model_id == HAIKU


def test_routing_is_deterministic() -> None:
    """Pure-function contract — same input always yields same output.
    Pin so a future refactor can't introduce hidden state."""
    req = _req(
        template=TemplateType.PRACTICE,
        mode=PracticeMode.GENERATE_CHALLENGE,
        practice_sub_type=PracticeSubType.CODING,
        question_number=1,
        total_questions=3,
    )
    a = select_model(req)
    b = select_model(req)
    assert a == b
