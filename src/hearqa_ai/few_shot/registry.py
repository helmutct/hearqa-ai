"""D2 / D8 — Few-shot ExampleSet registry.

Module-level dict mapping ``(template, sub_type, locale)`` to a
tuple of registered ExampleSets. Content modules call
``register(...)`` at import time; the live-AI router (via the E3
variant wrapper in experiments.py) calls ``lookup(...)`` per
request to fetch the active example set.

Why a tuple-keyed dict instead of nested dicts
==============================================

The lookup is per-request on the hot path. A single dict access
with the tuple key is O(1) and easy to reason about. Nested dicts
would require multiple lookups + branching on None for sub_type.

Why allow multiple example sets per key
=======================================

Two reasons:

  1. A/B testing. We can register v1 + v2 example sets for the
     same (template, sub_type, locale) and the E3 experiment
     wrapper picks between them per session.

  2. Future-proofing. Once D2/D8 is mature, we'll want to
     iterate examples without losing the previous version's
     analytics. Keeping both registered means the variant
     experiment can pin one as default while the other stays
     accessible.

The lookup helper returns the FIRST registered set by default,
but the experiment wrapper can request a specific variant by
description.
"""

from __future__ import annotations

from hearqa_ai.few_shot.schemas import ExampleSet
from hearqa_ai.live_ai.schemas import PracticeSubType, TemplateType
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


# Key: (template, sub_type, locale). Value: tuple of registered
# example sets for that key. Iteration order is registration order.
_REGISTRY: dict[
    tuple[TemplateType, PracticeSubType | None, str],
    tuple[ExampleSet, ...],
] = {}


def register(example_set: ExampleSet) -> None:
    """Add an example set to the catalog.

    Allows multiple sets per (template, sub_type, locale) key —
    appended to the existing tuple. Validates the set is non-empty
    and the description is unique within its key (so the
    experiment wrapper can pick by description without
    ambiguity)."""
    if not example_set.examples:
        msg = (
            f"ExampleSet for {example_set.template.value}/{example_set.locale} "
            "has no examples"
        )
        raise ValueError(msg)

    key = (example_set.template, example_set.sub_type, example_set.locale)
    existing = _REGISTRY.get(key, ())
    for prior in existing:
        if prior.description == example_set.description:
            msg = (
                f"ExampleSet for {key} already has description "
                f"'{example_set.description}' registered"
            )
            raise ValueError(msg)

    _REGISTRY[key] = (*existing, example_set)
    log.info(
        "few_shot_example_set_registered",
        template=example_set.template.value,
        sub_type=example_set.sub_type.value if example_set.sub_type else None,
        locale=example_set.locale,
        description=example_set.description,
        example_count=len(example_set.examples),
    )


def lookup(
    *,
    template: TemplateType | None,
    sub_type: PracticeSubType | None,
    locale: str,
    description: str | None = None,
) -> ExampleSet | None:
    """Fetch an example set matching the (template, sub_type,
    locale) key.

    When ``description`` is supplied, returns ONLY the matching
    description (or None). When omitted, returns the FIRST
    registered set (the default for that key).

    Returns None when:
      * ``template`` is None (the request has no template
        assigned — no examples to apply).
      * No example set is registered for the key.
      * A specific description was requested but doesn't exist.
    """
    if template is None:
        return None

    key = (template, sub_type, locale)
    candidates = _REGISTRY.get(key, ())
    if not candidates:
        return None

    if description is None:
        return candidates[0]

    for cand in candidates:
        if cand.description == description:
            return cand
    return None


def clear_registry_for_testing() -> None:
    """Reset the registry. Tests call this in setup."""
    _REGISTRY.clear()


def get_registry_for_testing() -> dict[
    tuple[TemplateType, PracticeSubType | None, str],
    tuple[ExampleSet, ...],
]:
    """Read-only view of the registry. Tests + introspection only."""
    return dict(_REGISTRY)


__all__ = [
    "clear_registry_for_testing",
    "get_registry_for_testing",
    "lookup",
    "register",
]
