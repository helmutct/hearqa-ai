"""Tests for the request-agnostic D3 core ``select_model_for`` — the
single routing function now shared by live-AI, the typed Adi chat, and
the practice endpoints.
"""

from __future__ import annotations

from hearqa_ai.live_ai.model_selector import select_model_for
from hearqa_ai.live_ai.schemas import (
    PracticeMode,
    PracticeSubType,
    TemplateType,
)

SONNET = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
NOVA_LITE = "us.amazon.nova-lite-v1:0"


def test_plain_chat_question_defaults_to_haiku() -> None:
    sel = select_model_for("what is 2+2?")
    assert sel.model_id == HAIKU
    assert sel.reason == "default_haiku"


def test_downgrade_forces_economy_model() -> None:
    sel = select_model_for("anything", downgrade=True)
    assert sel.model_id == NOVA_LITE
    assert sel.reason == "downgrade_economy"


def test_coding_practice_routes_to_sonnet() -> None:
    """The bug this fixes: coding practice used to default to Haiku."""
    sel = select_model_for(
        "write a function",
        practice_sub_type=PracticeSubType.CODING,
        mode=PracticeMode.GENERATE_CHALLENGE,
    )
    assert sel.model_id == SONNET
    assert sel.reason == "practice_coding"


def test_qa_practice_stays_on_haiku() -> None:
    sel = select_model_for(
        "explain recursion",
        practice_sub_type=None,
        mode=PracticeMode.GENERATE_CHALLENGE,
    )
    assert sel.model_id == HAIKU


def test_long_code_block_question_routes_to_sonnet() -> None:
    question = "```python\n" + ("x = 1\n" * 100) + "```\nwhy does this fail?"
    sel = select_model_for(question)
    assert sel.model_id == SONNET
    assert sel.reason == "code_block_in_long_question"


def test_certification_complex_routes_to_sonnet() -> None:
    sel = select_model_for(
        "compare IAM roles and SCPs and explain why one wins",
        template=TemplateType.CERTIFICATION,
    )
    assert sel.model_id == SONNET
    assert sel.reason == "certification_complex"
