"""D2 / D8 — Few-shot example data classes.

Pinning the shape so content modules can't drift, the prompt
formatter can iterate without surprises, and tests can pin the
exact wire bytes of the example block.
"""

from __future__ import annotations

from dataclasses import dataclass

from hearqa_ai.live_ai.schemas import PracticeSubType, TemplateType


@dataclass(frozen=True)
class FewShotExample:
    """One worked example.

    Embedded in the system_prompt as the "here's what good looks
    like" anchor. The model emulates the shape — header phrasing,
    structure, level of detail — when answering questions in the
    same category.

    Fields:
      * ``question``: the prompt the example is answering. Keep
        short (1-2 sentences) and representative of what a real
        user would ask in this template + sub_type.
      * ``answer``: the model-style answer demonstrating the
        target voice + structure. Length matches HearQA's
        actual response budget (typically 3-8 sentences for
        non-coding, longer for coding).
      * ``brief``: a short editorial note explaining what this
        example SHOWS (NOT shipped to the model — for human
        reviewers + future maintainers). E.g. "demonstrates the
        Correct answer: <letter> + Why: structure for an AWS
        cert question."

    A FewShotExample is immutable — frozen dataclass. Content
    modules build them at import time; nobody mutates them at
    runtime.
    """

    question: str
    answer: str
    brief: str = ""


@dataclass(frozen=True)
class ExampleSet:
    """A bundle of FewShotExamples targeted at one
    (template, sub_type, locale) combination.

    Why bundle by all three: the same template can have very
    different ideal answer shapes depending on practice sub_type
    (a coding evaluation vs an exam MCQ) and locale (Portuguese
    cert answers cite OAB, Korean ones cite different regulatory
    bodies). The bundling key matches the prompt-modifier
    dimension surface.

    A None sub_type means "applies to any sub_type for this
    template" (cert/exam/conversation don't have sub_types).
    Locale is REQUIRED — even en-US must be explicit so D8 can
    enumerate "which locales have content."

    The ``description`` is the human-readable variant name (lands
    on E1 prompt_variant_id via the experiment wrapper). Keep it
    short + descriptive: e.g. "v1_4_examples", "v2_short_form".
    """

    template: TemplateType
    sub_type: PracticeSubType | None
    locale: str
    examples: tuple[FewShotExample, ...]
    description: str = "v1"


__all__ = ["ExampleSet", "FewShotExample"]
