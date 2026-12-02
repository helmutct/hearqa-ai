"""D2 / D8 — Convenience wrappers turning ExampleSets into E3
experiments.

The pattern: an ExampleSet describes "what good looks like" for one
(template, sub_type, locale) cell; an E3 Experiment is "5% of
sessions get the examples vs 95% control". This module ties them
together so content authors don't have to write boilerplate
condition lambdas + modifier closures by hand.

Usage
=====

::

    register_few_shot_experiment(
        namespace="d2.cert_en_us_v1",
        template=TemplateType.CERTIFICATION,
        sub_type=None,
        locale="en-US",
        allocation_pct=5,
    )

The namespace pattern is ``d2.<short_descriptor>`` (or ``d8.``
for locale-variant experiments) so dashboards can filter by
``prompt_variant_id LIKE 'd2.%'`` to see all D2 experiments at
once.

When the variant fires
======================

The condition checks:
  * Request template matches the registered set's template.
  * Request locale STARTS WITH the registered set's locale prefix
    (so en-US, en-GB, en-AU all match an "en-US" set; pt-BR and
    pt-PT both match a "pt-BR" set).
  * Request sub_type matches OR the set has sub_type=None.

When all match, the variant fires; otherwise the request silently
routes to control.
"""

from __future__ import annotations

from hearqa_ai.few_shot.prompt_injection import prepend_to_system_prompt
from hearqa_ai.few_shot.registry import lookup
from hearqa_ai.live_ai.schemas import PracticeSubType, TemplateType
from hearqa_ai.live_ai.variants import (
    Experiment,
    VariantSpec,
    register_experiment,
)
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


def _locale_prefix(locale: str) -> str:
    """Return the 2-letter language code at the head of a
    BCP-47 / RFC 5646 tag (en-US -> en, pt-BR -> pt). Used for
    cross-region locale matching."""
    if not locale:
        return ""
    return locale.split("-")[0].lower()


def register_few_shot_experiment(
    *,
    namespace: str,
    template: TemplateType,
    sub_type: PracticeSubType | None,
    locale: str,
    allocation_pct: int,
    description: str = "v1",
) -> None:
    """Register an E3 experiment that toggles a registered
    ExampleSet on/off.

    The example set MUST already be registered (via the content
    module's call to ``few_shot.registry.register``). This
    function locates it by (template, sub_type, locale,
    description) and wraps it in an Experiment + VariantSpec.

    Idempotent only via E3's duplicate-namespace rejection — calling
    twice with the same namespace raises ValueError.
    """
    example_set = lookup(
        template=template,
        sub_type=sub_type,
        locale=locale,
        description=description,
    )
    if example_set is None:
        msg = (
            f"No ExampleSet registered for template={template.value} "
            f"sub_type={sub_type.value if sub_type else None} "
            f"locale={locale} description={description}; "
            f"register the content module first"
        )
        raise ValueError(msg)

    set_locale_prefix = _locale_prefix(example_set.locale)

    def _matches(req) -> bool:  # type: ignore[no-untyped-def]
        # ``req`` is a LiveAiRequest. Avoid the type import at
        # module level — would create a dependency cycle for the
        # variants module which imports back from schemas.
        if req.template != template:
            return False
        if sub_type is not None and req.practice_sub_type != sub_type:
            return False
        return _locale_prefix(req.locale) == set_locale_prefix

    def _apply(system_prompt: str) -> str:
        return prepend_to_system_prompt(
            system_prompt=system_prompt,
            example_set=example_set,
        )

    variant_id = f"{namespace}.examples"
    register_experiment(
        Experiment(
            namespace=namespace,
            variants=(
                VariantSpec(
                    variant_id=variant_id,
                    allocation_pct=allocation_pct,
                    condition=_matches,
                    apply_to_prompt=_apply,
                ),
            ),
        )
    )
    log.info(
        "few_shot_experiment_registered",
        namespace=namespace,
        variant_id=variant_id,
        template=template.value,
        sub_type=sub_type.value if sub_type else None,
        locale=locale,
        allocation_pct=allocation_pct,
        example_count=len(example_set.examples),
    )


__all__ = ["register_few_shot_experiment"]
