"""E3 — A/B testing infrastructure for prompt variants.

Why
===

Phase 2 / 3 shipped a lot of quality-affecting machinery: D3 model
routing, D5 rolling summarisation, D7 tool_use, D1 multi-sample
self-consistency. The natural next quality lift (D2 / D8 — 264
hand-written few-shot examples per template + locale) is content
work where each new example might help OR hurt depending on whether
it actually nudges the model in the direction we want. Without
A/B infrastructure, deploying 264 examples is shipping 264 untested
hypotheses at once.

E3 builds the variant-assignment layer so future quality changes
ship as A/B experiments first, get measured against control via the
E1+E2 telemetry stack, and only get pinned as default after the
data shows a real lift.

Design
======

Three pieces:

1. **VariantSpec** — a declarative description of one variant.
   Carries the variant_id (the stable string that lands on E1's
   prompt_variant_id field), the allocation percentage (0-100), the
   condition that decides which calls are eligible, and the
   modifier function that mutates the prompt.

2. **assign_variant(experiment, session_id, request)** — pure
   function. Hashes ``(session_id, experiment_namespace)`` into a
   100-bucket space, compares against the allocation thresholds in
   the experiment's variants. Returns the chosen variant_id (or
   "control" when no variant applies). Sticky per session — the
   same session_id always lands on the same variant for the same
   experiment.

3. **VARIANT_REGISTRY** — module-level registry. ``register()``
   adds a new variant; ``apply_to_prompt()`` looks up + applies
   the modifier. Empty at first ship — Phase 3.5 (D2 / D8) will
   register the first real variants.

Sticky-by-session-not-by-user
=============================

The plan said "5% of sessions onto a variant, sticky per session."
We hash session_id, NOT user_id. Why:

  * A user across 5 sessions sees 5 independent variant rolls. A
    user whose first session lands on variant-A and bombs the
    practice quiz won't pollute the comparison by also having their
    second session forced onto variant-A.
  * Session_id has more entropy than user_id (3 sessions/day for
    Free vs 1 user identity per account). The 100-bucket hash is
    more uniformly distributed.
  * If we wanted user-level stickiness (long-running experiments
    where the user's behaviour adapts to the variant), we'd hash
    user_id. That's a different experiment shape — leave for when
    the use case actually emerges.

Deterministic + auditable
=========================

The hash is ``hashlib.sha256(f"{session_id}:{experiment}").digest()
[:8]`` interpreted as a uint64, modulo 100. Pure, reproducible —
given a session_id + experiment_namespace, the bucket is fixed.
Useful for:

  * Audit ("did this session see variant-A?"): re-compute with the
    same inputs and assert.
  * Tests: pin the assignment for known session_ids.
  * Re-running historical analysis: variant assignment doesn't
    depend on a stateful service that could be lost or corrupted.

The salt (experiment_namespace) ensures different experiments roll
INDEPENDENTLY. A session that lands on variant-A in experiment X
has no correlation with its variant for experiment Y.

Cost of an experiment
=====================

Each variant adds:
  * ~1 hash compute per request (~µs).
  * 0 cost when not eligible (condition returns False, we route to
    control without touching the prompt).
  * 1 string compare per E1 event emit.

So shipping E3's infrastructure has near-zero baseline cost. The
cost of an EXPERIMENT is whatever the variant's prompt modifier
costs (extra tokens for few-shot examples, etc.) × allocation %.

Athena export — deferred
========================

The plan mentions Athena queries against structured logs. At our
maintenance-gate scale (~10 calls/day across 3 users), CloudWatch
Logs Insights handles all analysis cheaply. Athena requires:
  * CloudWatch Logs subscription filter to S3.
  * Glue catalog for the JSON schema.
  * Athena workgroup + query result S3 bucket.

That's a meaningful infrastructure addition. We'll build it when
we have enough traffic to justify the indexing cost (~10K events
per day is the breakeven for Athena vs Logs Insights). Until then,
E2 dashboards + Logs Insights queries are sufficient for variant
analysis.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hearqa_ai.logging_config import get_logger

if TYPE_CHECKING:
    from hearqa_ai.live_ai.schemas import LiveAiRequest


log = get_logger(__name__)


# ---------- Type aliases ---------------------------------------------------


# A condition returns True iff the variant should be eligible for
# this request. Examples:
#   - lambda req: req.template == TemplateType.CERTIFICATION
#   - lambda req: req.locale.startswith("pt")
#   - lambda req: req.practice_sub_type == PracticeSubType.CODING
EligibilityCondition = Callable[["LiveAiRequest"], bool]


# A prompt modifier receives the assembled system_prompt string and
# returns the modified system_prompt. Pure function — no IO. The
# E3 infrastructure calls this when the variant is the chosen
# assignment; it does NOT call it for control. Variants that don't
# need a prompt change (e.g. an experiment that flips a model_id)
# can return the input unchanged.
PromptModifier = Callable[[str], str]


# ---------- Variant + experiment data classes ----------------------------


@dataclass(frozen=True)
class VariantSpec:
    """One variant inside an experiment.

    ``variant_id`` is what E1's ``prompt_variant_id`` will be stamped
    with for any AI call routed onto this variant. Convention:
    ``{experiment_namespace}.{variant_short_name}`` so the stamped
    value alone tells the dashboard which experiment was active.

    ``allocation_pct`` is the share of eligible traffic that lands
    on this variant. The remainder (control) gets no modification.
    Sum of allocations across all variants in an experiment must be
    < 100 (the rest is control). E.g.: A=5, B=5, control=90.

    ``condition`` decides whether this request is eligible for the
    experiment at all. Used to scope an experiment to e.g. only
    certification questions, or only Portuguese-locale calls. When
    the condition returns False, the request silently routes to
    control regardless of the hash bucket.

    ``apply_to_prompt`` is the modifier. Called with the assembled
    system_prompt; returns the modified version. Pure function.
    """

    variant_id: str
    allocation_pct: int
    condition: EligibilityCondition
    apply_to_prompt: PromptModifier


@dataclass(frozen=True)
class Experiment:
    """A bundle of variants competing against control.

    ``namespace`` is the salt for the hash — different experiments
    roll independently. Choose a stable, descriptive name; renaming
    the namespace re-rolls everyone (breaking before/after
    comparisons for in-flight experiments).

    ``variants`` is the list of competing arms. Allocation
    percentages are checked at registration time; sum must be < 100.
    """

    namespace: str
    variants: tuple[VariantSpec, ...] = field(default_factory=tuple)


# ---------- Registry ------------------------------------------------------


# Module-level registry. Empty at first ship — D2/D8 will register
# the first real experiments. The registry is intentionally a plain
# list rather than a class with mutators; experiments are
# declarative + register-once at import time.
_REGISTRY: list[Experiment] = []


def register_experiment(experiment: Experiment) -> None:
    """Register an experiment. Fails fast on common mis-configurations.

    Validates that:
      * Allocation percentages are in [0, 100].
      * Sum of allocations is in [0, 100). 100 would leave no
        control bucket; require strictly less.
      * variant_ids are unique within the experiment.
      * The experiment namespace is unique across the registry.

    Idempotent only by virtue of failing on duplicate namespace.
    """
    if not experiment.namespace:
        msg = "Experiment namespace must be non-empty"
        raise ValueError(msg)
    if any(e.namespace == experiment.namespace for e in _REGISTRY):
        msg = f"Experiment {experiment.namespace} already registered"
        raise ValueError(msg)
    if len(experiment.variants) == 0:
        msg = f"Experiment {experiment.namespace} has no variants"
        raise ValueError(msg)

    total = 0
    seen_ids: set[str] = set()
    for v in experiment.variants:
        if v.allocation_pct < 0 or v.allocation_pct > 100:
            msg = (
                f"Variant {v.variant_id}: allocation {v.allocation_pct}"
                " out of [0, 100]"
            )
            raise ValueError(msg)
        if v.variant_id in seen_ids:
            msg = (
                f"Experiment {experiment.namespace}: duplicate variant_id "
                f"{v.variant_id}"
            )
            raise ValueError(msg)
        seen_ids.add(v.variant_id)
        total += v.allocation_pct

    if total >= 100:
        msg = (
            f"Experiment {experiment.namespace}: allocation sum {total} >= 100,"
            " leaves no control bucket"
        )
        raise ValueError(msg)

    _REGISTRY.append(experiment)
    log.info(
        "experiment_registered",
        namespace=experiment.namespace,
        variant_count=len(experiment.variants),
        total_allocation_pct=total,
    )


def clear_registry_for_testing() -> None:
    """Clear all registered experiments. Tests call this in setup.

    Not exposed in __all__; only for the test suite."""
    _REGISTRY.clear()


def get_registered_experiments() -> tuple[Experiment, ...]:
    """Read-only view of the registered experiments. Useful for
    tests + introspection."""
    return tuple(_REGISTRY)


# ---------- Assignment ----------------------------------------------------


_BUCKET_SPACE = 100


def _bucket(session_id: str, namespace: str) -> int:
    """Hash ``session_id`` + ``namespace`` into a deterministic
    bucket in [0, 100).

    SHA-256's first 8 bytes interpreted as a uint64 give a uniform
    distribution. Modulo 100 → bucket. Same (session_id, namespace)
    always returns the same bucket; different namespaces (different
    experiments) roll independently.
    """
    key = f"{session_id}:{namespace}".encode()
    digest = hashlib.sha256(key).digest()[:8]
    return int.from_bytes(digest, "big") % _BUCKET_SPACE


def assign_variant(
    *,
    experiment: Experiment,
    session_id: str | None,
    request: LiveAiRequest,
) -> VariantSpec | None:
    """Decide which variant to run for this request, or None for
    control.

    The function:
      1. Returns None when session_id is missing (no sticky anchor
         — control is the safest default).
      2. Filters variants to those whose ``condition(request)`` is
         True. Variants that don't apply silently route to control.
      3. Hashes (session_id, namespace) into a bucket in [0, 100).
      4. Iterates eligible variants in their registered order; the
         FIRST variant whose cumulative allocation range covers the
         bucket wins.
      5. Returns None when no eligible variant's range covers the
         bucket (the request is in the control bucket).
    """
    if not session_id:
        return None

    eligible = [v for v in experiment.variants if v.condition(request)]
    if not eligible:
        return None

    bucket = _bucket(session_id, experiment.namespace)
    cumulative = 0
    for v in eligible:
        cumulative += v.allocation_pct
        if bucket < cumulative:
            return v
    return None  # control bucket


def resolve_variant(
    *,
    session_id: str | None,
    request: LiveAiRequest,
) -> VariantSpec | None:
    """Walk every registered experiment and return the FIRST
    variant that wins for this request.

    Multi-experiment composition is intentionally left simple: one
    request can only run one variant. If multiple experiments would
    fire, the EARLIER registered one wins.

    This matches how we'd actually run experiments in practice —
    typically we want to test ONE thing at a time on cert/exam,
    not stack 3 changes. When a multi-arm shape is needed (e.g.
    independently varying example_count × locale_examples), build
    it explicitly as ONE experiment with combined variants instead
    of stacking experiments.
    """
    for experiment in _REGISTRY:
        chosen = assign_variant(
            experiment=experiment,
            session_id=session_id,
            request=request,
        )
        if chosen is not None:
            log.info(
                "variant_assigned",
                experiment=experiment.namespace,
                variant_id=chosen.variant_id,
                session_id=session_id,
            )
            return chosen
    return None


__all__ = [
    "EligibilityCondition",
    "Experiment",
    "PromptModifier",
    "VariantSpec",
    "assign_variant",
    "get_registered_experiments",
    "register_experiment",
    "resolve_variant",
]
