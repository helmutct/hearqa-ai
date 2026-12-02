"""D2 / D8 — few-shot infrastructure tests.

Covers:
  * Registry validation (empty examples rejected, duplicate
    description rejected within a key).
  * Lookup by key + optional description filter.
  * Locale prefix matching: en-US lookup matches an en-GB request.
  * Prompt-injection block format is stable (XML tags + intro
    line, preserves example ordering).
  * Experiment wrapper: condition matches when (template, sub_type,
    locale-prefix) line up; mismatch routes to control.
  * Sample cert/en-US batch loads cleanly + has the right shape.
"""

from __future__ import annotations

import pytest

from hearqa_ai.few_shot.experiments import (
    _locale_prefix,
    register_few_shot_experiment,
)
from hearqa_ai.few_shot.prompt_injection import (
    format_block,
    prepend_to_system_prompt,
)
from hearqa_ai.few_shot.registry import (
    clear_registry_for_testing,
    get_registry_for_testing,
    lookup,
    register,
)
from hearqa_ai.few_shot.schemas import ExampleSet, FewShotExample
from hearqa_ai.live_ai.schemas import (
    LiveAiRequest,
    PracticeSubType,
    TemplateType,
)
from hearqa_ai.live_ai.variants import (
    clear_registry_for_testing as clear_variants,
)
from hearqa_ai.live_ai.variants import (
    get_registered_experiments,
)


def setup_function() -> None:
    clear_registry_for_testing()
    clear_variants()


def _ex(question: str = "q?", answer: str = "a.") -> FewShotExample:
    return FewShotExample(question=question, answer=answer)


def _set(
    *,
    template: TemplateType = TemplateType.CERTIFICATION,
    sub_type: PracticeSubType | None = None,
    locale: str = "en-US",
    description: str = "v1",
    examples: tuple[FewShotExample, ...] = (_ex(),),
) -> ExampleSet:
    return ExampleSet(
        template=template,
        sub_type=sub_type,
        locale=locale,
        examples=examples,
        description=description,
    )


# ---- Registry validation -----------------------------------------------


def test_register_rejects_empty_examples() -> None:
    with pytest.raises(ValueError, match="no examples"):
        register(_set(examples=()))


def test_register_rejects_duplicate_description_for_same_key() -> None:
    register(_set(description="v1"))
    with pytest.raises(ValueError, match="already has description"):
        register(_set(description="v1"))


def test_register_allows_multiple_descriptions_for_same_key() -> None:
    """A/B testing requires multiple ExampleSets per key — v1 and
    v2 should coexist so an experiment can pick between them."""
    register(_set(description="v1"))
    register(_set(description="v2"))
    state = get_registry_for_testing()
    descriptions = [
        s.description
        for s in state[(TemplateType.CERTIFICATION, None, "en-US")]
    ]
    assert descriptions == ["v1", "v2"]


# ---- Lookup ------------------------------------------------------------


def test_lookup_returns_none_when_no_template() -> None:
    register(_set())
    assert lookup(template=None, sub_type=None, locale="en-US") is None


def test_lookup_returns_first_registered_when_no_description() -> None:
    register(_set(description="v1"))
    register(_set(description="v2"))
    result = lookup(
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
    )
    assert result is not None
    assert result.description == "v1"


def test_lookup_filters_by_description() -> None:
    register(_set(description="v1"))
    register(_set(description="v2"))
    result = lookup(
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        description="v2",
    )
    assert result is not None
    assert result.description == "v2"


def test_lookup_returns_none_when_description_not_found() -> None:
    register(_set(description="v1"))
    result = lookup(
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        description="v999",
    )
    assert result is None


def test_lookup_returns_none_when_template_not_in_registry() -> None:
    register(_set(template=TemplateType.CERTIFICATION))
    result = lookup(
        template=TemplateType.INTERVIEW,
        sub_type=None,
        locale="en-US",
    )
    assert result is None


# ---- Prompt injection --------------------------------------------------


def test_format_block_wraps_each_example_in_xml_tags() -> None:
    s = _set(
        examples=(
            FewShotExample(question="Q1?", answer="A1."),
            FewShotExample(question="Q2?", answer="A2."),
        ),
    )
    block = format_block(s)
    assert "<example index=\"1\">" in block
    assert "<example index=\"2\">" in block
    assert "<question>" in block
    assert "<answer>" in block
    # Preserves example ordering.
    assert block.index("Q1?") < block.index("Q2?")


def test_format_block_empty_set_returns_empty_string() -> None:
    """Defensive — the registry rejects empty sets at register
    time, but if one is constructed and passed directly we return
    empty rather than emitting a degenerate XML block."""
    s = ExampleSet(
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        examples=(),
        description="v_empty",
    )
    assert format_block(s) == ""


def test_format_block_includes_intro_line() -> None:
    """The intro explicitly tells the model 'do not quote these
    verbatim' — necessary to prevent the model echoing the example
    questions back to the user."""
    s = _set()
    block = format_block(s)
    assert "Do not quote" in block


def test_prepend_to_system_prompt_combines_block_with_existing() -> None:
    s = _set(examples=(FewShotExample(question="EX_Q", answer="EX_A"),))
    out = prepend_to_system_prompt(
        system_prompt="EXISTING_PROMPT", example_set=s,
    )
    assert out.startswith("Below are example exchanges")
    assert "EX_Q" in out
    assert "EX_A" in out
    assert out.endswith("EXISTING_PROMPT")


def test_prepend_to_system_prompt_empty_set_returns_existing_unchanged() -> None:
    """If the set is empty, the system prompt is returned
    unchanged — no spurious whitespace, no degenerate block."""
    s = ExampleSet(
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        examples=(),
        description="v_empty",
    )
    out = prepend_to_system_prompt(
        system_prompt="EXISTING_PROMPT", example_set=s,
    )
    assert out == "EXISTING_PROMPT"


# ---- Locale prefix helper ----------------------------------------------


def test_locale_prefix_extracts_2_letter_code() -> None:
    assert _locale_prefix("en-US") == "en"
    assert _locale_prefix("pt-BR") == "pt"
    assert _locale_prefix("ja-JP") == "ja"


def test_locale_prefix_handles_no_region_suffix() -> None:
    assert _locale_prefix("en") == "en"
    assert _locale_prefix("PT") == "pt"


def test_locale_prefix_handles_empty_string() -> None:
    assert _locale_prefix("") == ""


# ---- Experiment wrapper ------------------------------------------------


def test_register_few_shot_experiment_requires_existing_example_set() -> None:
    with pytest.raises(ValueError, match="No ExampleSet registered"):
        register_few_shot_experiment(
            namespace="exp1",
            template=TemplateType.INTERVIEW,
            sub_type=None,
            locale="en-US",
            allocation_pct=5,
        )


def test_register_few_shot_experiment_creates_e3_variant() -> None:
    register(_set())
    register_few_shot_experiment(
        namespace="d2.test_v1",
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        allocation_pct=5,
    )
    experiments = get_registered_experiments()
    assert len(experiments) == 1
    assert experiments[0].namespace == "d2.test_v1"
    assert experiments[0].variants[0].variant_id == "d2.test_v1.examples"
    assert experiments[0].variants[0].allocation_pct == 5


def test_experiment_variant_condition_matches_locale_prefix() -> None:
    """An ExampleSet registered for en-US should match requests
    with locale=en-US AND en-GB (any English variant)."""
    register(_set(locale="en-US"))
    register_few_shot_experiment(
        namespace="exp1",
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        allocation_pct=99,
    )
    variant = get_registered_experiments()[0].variants[0]

    for locale in ("en-US", "en-GB", "en-AU", "en"):
        req = LiveAiRequest(
            question="q",
            locale=locale,
            in_topic=False,
            conversation_history=[],
            template=TemplateType.CERTIFICATION,
        )
        assert variant.condition(req) is True, f"{locale} should match"


def test_experiment_variant_condition_rejects_different_language() -> None:
    register(_set(locale="en-US"))
    register_few_shot_experiment(
        namespace="exp1",
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        allocation_pct=99,
    )
    variant = get_registered_experiments()[0].variants[0]

    for locale in ("pt-BR", "ja-JP", "ko-KR"):
        req = LiveAiRequest(
            question="q",
            locale=locale,
            in_topic=False,
            conversation_history=[],
            template=TemplateType.CERTIFICATION,
        )
        assert variant.condition(req) is False


def test_experiment_variant_condition_rejects_different_template() -> None:
    register(_set(template=TemplateType.CERTIFICATION))
    register_few_shot_experiment(
        namespace="exp1",
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        allocation_pct=99,
    )
    variant = get_registered_experiments()[0].variants[0]

    req = LiveAiRequest(
        question="q",
        locale="en-US",
        in_topic=False,
        conversation_history=[],
        template=TemplateType.INTERVIEW,
    )
    assert variant.condition(req) is False


def test_experiment_variant_modifier_actually_prepends_examples() -> None:
    register(
        ExampleSet(
            template=TemplateType.CERTIFICATION,
            sub_type=None,
            locale="en-US",
            examples=(
                FewShotExample(
                    question="MARKER_Q?",
                    answer="MARKER_A.",
                ),
            ),
            description="v1",
        )
    )
    register_few_shot_experiment(
        namespace="exp1",
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        allocation_pct=99,
    )
    variant = get_registered_experiments()[0].variants[0]

    out = variant.apply_to_prompt("EXISTING_SYSTEM_PROMPT")
    assert "MARKER_Q?" in out
    assert "MARKER_A." in out
    assert out.endswith("EXISTING_SYSTEM_PROMPT")


# ---- Cert sample batch -------------------------------------------------


def test_cert_en_us_sample_batch_has_expected_shape() -> None:
    """The cert/en-US module defines a module-level constant
    with the example tuple. Pin its shape directly so a renaming
    refactor surfaces here, NOT in prod when the registration
    silently drops."""
    from hearqa_ai.few_shot.content.en_us_certification import (
        _EN_US_CERT_EXAMPLES,
    )

    # The four canonical certification answer shapes the plan
    # named: MCQ rubric, scenario, regulation citation,
    # exact-terminology.
    assert len(_EN_US_CERT_EXAMPLES) == 4

    mcq = _EN_US_CERT_EXAMPLES[0]
    # The CERT prompt prefix promises a
    # "Correct answer: X / Why:" two-block shape. The sample MCQ
    # example must demonstrate exactly that — drift would teach
    # the model the WRONG format.
    assert mcq.answer.startswith("Correct answer:")
    assert "Why:" in mcq.answer
