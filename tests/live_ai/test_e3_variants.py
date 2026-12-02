"""E3 — variant registry + assignment tests.

Asserts:
  * register_experiment validation (allocation in range, sum < 100,
    unique variant_ids, unique namespace).
  * assign_variant is deterministic given (session_id, namespace).
  * Sticky per session: same session_id → same variant across many
    requests.
  * Different namespaces roll independently.
  * Variants whose condition returns False are skipped (route to
    control).
  * Allocation respects the requested split across N sessions.
"""

from __future__ import annotations

from collections import Counter

import pytest

from hearqa_ai.live_ai.schemas import (
    LiveAiRequest,
    PracticeSubType,
    TemplateType,
)
from hearqa_ai.live_ai.variants import (
    Experiment,
    VariantSpec,
    _bucket,
    assign_variant,
    clear_registry_for_testing,
    get_registered_experiments,
    register_experiment,
    resolve_variant,
)


def setup_function() -> None:
    clear_registry_for_testing()


def _req(
    *,
    template: TemplateType = TemplateType.CERTIFICATION,
    sub_type: PracticeSubType | None = None,
) -> LiveAiRequest:
    return LiveAiRequest(
        question="q",
        locale="en-US",
        in_topic=False,
        conversation_history=[],
        template=template,
        practice_sub_type=sub_type,
    )


def _always(_req: LiveAiRequest) -> bool:
    return True


def _prepend(prefix: str):
    def _mod(system: str) -> str:
        return f"{prefix}\n{system}"
    return _mod


# ---- Registration validation -------------------------------------------


def test_register_rejects_empty_namespace() -> None:
    with pytest.raises(ValueError, match="namespace"):
        register_experiment(Experiment(namespace="", variants=()))


def test_register_rejects_no_variants() -> None:
    with pytest.raises(ValueError, match="no variants"):
        register_experiment(Experiment(namespace="exp1", variants=()))


def test_register_rejects_allocation_over_100() -> None:
    with pytest.raises(ValueError, match="out of"):
        register_experiment(
            Experiment(
                namespace="exp1",
                variants=(
                    VariantSpec(
                        variant_id="A",
                        allocation_pct=150,
                        condition=_always,
                        apply_to_prompt=_prepend("A"),
                    ),
                ),
            )
        )


def test_register_rejects_allocation_sum_reaching_100() -> None:
    """No control bucket left → reject so the experiment can't
    silently swallow all traffic."""
    with pytest.raises(ValueError, match=">= 100"):
        register_experiment(
            Experiment(
                namespace="exp1",
                variants=(
                    VariantSpec(
                        variant_id="A",
                        allocation_pct=60,
                        condition=_always,
                        apply_to_prompt=_prepend("A"),
                    ),
                    VariantSpec(
                        variant_id="B",
                        allocation_pct=40,
                        condition=_always,
                        apply_to_prompt=_prepend("B"),
                    ),
                ),
            )
        )


def test_register_rejects_duplicate_namespace() -> None:
    register_experiment(
        Experiment(
            namespace="exp1",
            variants=(
                VariantSpec(
                    variant_id="A",
                    allocation_pct=5,
                    condition=_always,
                    apply_to_prompt=_prepend("A"),
                ),
            ),
        )
    )
    with pytest.raises(ValueError, match="already registered"):
        register_experiment(
            Experiment(
                namespace="exp1",
                variants=(
                    VariantSpec(
                        variant_id="A",
                        allocation_pct=5,
                        condition=_always,
                        apply_to_prompt=_prepend("A"),
                    ),
                ),
            )
        )


def test_register_rejects_duplicate_variant_ids_within_experiment() -> None:
    with pytest.raises(ValueError, match="duplicate variant_id"):
        register_experiment(
            Experiment(
                namespace="exp1",
                variants=(
                    VariantSpec(
                        variant_id="A",
                        allocation_pct=5,
                        condition=_always,
                        apply_to_prompt=_prepend("A1"),
                    ),
                    VariantSpec(
                        variant_id="A",
                        allocation_pct=5,
                        condition=_always,
                        apply_to_prompt=_prepend("A2"),
                    ),
                ),
            )
        )


def test_register_accepts_clean_experiment() -> None:
    exp = Experiment(
        namespace="exp1",
        variants=(
            VariantSpec(
                variant_id="A",
                allocation_pct=5,
                condition=_always,
                apply_to_prompt=_prepend("A"),
            ),
            VariantSpec(
                variant_id="B",
                allocation_pct=5,
                condition=_always,
                apply_to_prompt=_prepend("B"),
            ),
        ),
    )
    register_experiment(exp)
    assert exp in get_registered_experiments()


# ---- Bucket determinism ------------------------------------------------


def test_bucket_is_deterministic_for_same_inputs() -> None:
    assert _bucket("sess-42", "exp1") == _bucket("sess-42", "exp1")


def test_bucket_differs_across_namespaces_for_same_session() -> None:
    """Different experiments should ROLL INDEPENDENTLY — a session
    landing on variant-A in experiment X has no correlation with
    its variant in experiment Y."""
    differences = 0
    for sess_n in range(50):
        sess = f"s-{sess_n}"
        if _bucket(sess, "exp1") != _bucket(sess, "exp2"):
            differences += 1
    # With independent hashes, we expect ~99% of sessions to land on
    # different buckets. Allowing 80% as a defensive lower bound.
    assert differences >= 40


def test_bucket_is_in_range() -> None:
    for sess_n in range(100):
        b = _bucket(f"s-{sess_n}", "exp1")
        assert 0 <= b < 100


# ---- Assignment --------------------------------------------------------


def test_assign_returns_none_for_missing_session_id() -> None:
    exp = Experiment(
        namespace="exp1",
        variants=(
            VariantSpec(
                variant_id="A",
                allocation_pct=50,
                condition=_always,
                apply_to_prompt=_prepend("A"),
            ),
        ),
    )
    register_experiment(exp)
    assert assign_variant(experiment=exp, session_id=None, request=_req()) is None
    assert assign_variant(experiment=exp, session_id="", request=_req()) is None


def test_assign_routes_to_control_when_no_condition_matches() -> None:
    """All variants' conditions return False → variant=None even
    though session_id + namespace produce some bucket."""
    exp = Experiment(
        namespace="exp1",
        variants=(
            VariantSpec(
                variant_id="A",
                allocation_pct=80,
                condition=lambda r: r.template == TemplateType.PRACTICE,
                apply_to_prompt=_prepend("A"),
            ),
        ),
    )
    register_experiment(exp)
    result = assign_variant(
        experiment=exp,
        session_id="sess-1",
        request=_req(template=TemplateType.CERTIFICATION),
    )
    assert result is None


def test_assign_is_sticky_per_session() -> None:
    """Same session_id + namespace + request → same variant
    across many calls. Tested by running 100 different request
    objects (same template) through the same session_id."""
    exp = Experiment(
        namespace="exp1",
        variants=(
            VariantSpec(
                variant_id="A",
                allocation_pct=50,
                condition=_always,
                apply_to_prompt=_prepend("A"),
            ),
        ),
    )
    register_experiment(exp)

    first = assign_variant(
        experiment=exp, session_id="sess-sticky", request=_req(),
    )
    for _ in range(100):
        result = assign_variant(
            experiment=exp, session_id="sess-sticky", request=_req(),
        )
        assert result == first


def test_assign_respects_allocation_pct_across_many_sessions() -> None:
    """50% allocation should land ~50% of distinct sessions on the
    variant. We check the empirical share is in [40%, 60%] which
    is a generous bound (the hash is 100-bucket uniform so the
    error around 50% on 1000 samples is ~3%)."""
    exp = Experiment(
        namespace="exp_share",
        variants=(
            VariantSpec(
                variant_id="A",
                allocation_pct=50,
                condition=_always,
                apply_to_prompt=_prepend("A"),
            ),
        ),
    )
    register_experiment(exp)

    counter: Counter[str] = Counter()
    for sess_n in range(1000):
        result = assign_variant(
            experiment=exp,
            session_id=f"sess-{sess_n}",
            request=_req(),
        )
        counter[result.variant_id if result else "control"] += 1

    a_count = counter["A"]
    assert 400 <= a_count <= 600, f"expected ~500 A, got {a_count}"


def test_assign_walks_variants_in_order_first_match_wins() -> None:
    """Two variants 30% + 30% → bucket [0, 30) wins A, [30, 60)
    wins B, [60, 100) is control."""
    exp = Experiment(
        namespace="exp_order",
        variants=(
            VariantSpec(
                variant_id="A",
                allocation_pct=30,
                condition=_always,
                apply_to_prompt=_prepend("A"),
            ),
            VariantSpec(
                variant_id="B",
                allocation_pct=30,
                condition=_always,
                apply_to_prompt=_prepend("B"),
            ),
        ),
    )
    register_experiment(exp)

    counter: Counter[str] = Counter()
    for sess_n in range(1000):
        result = assign_variant(
            experiment=exp,
            session_id=f"s-{sess_n}",
            request=_req(),
        )
        counter[result.variant_id if result else "control"] += 1

    # Each variant ~30%, control ~40%.
    assert 250 <= counter["A"] <= 350
    assert 250 <= counter["B"] <= 350
    assert 350 <= counter["control"] <= 450


# ---- resolve_variant (multi-experiment walk) ---------------------------


def test_resolve_walks_registered_experiments_in_order() -> None:
    """Two experiments registered; the FIRST one whose assignment
    returns a non-None variant wins. Single-variant-per-request is
    the deliberate composition rule."""
    exp1 = Experiment(
        namespace="exp1",
        variants=(
            VariantSpec(
                variant_id="exp1.A",
                allocation_pct=100,  # cant happen — sum must be < 100
                condition=lambda r: r.template == TemplateType.INTERVIEW,
                apply_to_prompt=_prepend("A"),
            ),
        ),
    )
    # Drop the variant's pct to 99 to satisfy registration.
    exp1 = Experiment(
        namespace="exp1",
        variants=(
            VariantSpec(
                variant_id="exp1.A",
                allocation_pct=99,
                condition=lambda r: r.template == TemplateType.CERTIFICATION,
                apply_to_prompt=_prepend("A"),
            ),
        ),
    )
    exp2 = Experiment(
        namespace="exp2",
        variants=(
            VariantSpec(
                variant_id="exp2.X",
                allocation_pct=99,
                condition=lambda r: r.template == TemplateType.CERTIFICATION,
                apply_to_prompt=_prepend("X"),
            ),
        ),
    )
    register_experiment(exp1)
    register_experiment(exp2)

    result = resolve_variant(session_id="any-sess", request=_req())
    # exp1 is registered first; for sessions in exp1's 99% bucket,
    # exp1 wins. There's a 1% chance of falling through to exp2;
    # we test the cumulative behaviour across many sessions.
    counter: Counter[str] = Counter()
    for sess_n in range(1000):
        r = resolve_variant(
            session_id=f"s-{sess_n}", request=_req(),
        )
        counter[r.variant_id if r else "control"] += 1
    # exp1 wins ~99%; the remaining 1% falls through to exp2.
    assert counter["exp1.A"] >= 950
    # Defensive: result above for "any-sess" is one of the variants.
    assert result is not None
    assert result.variant_id in {"exp1.A", "exp2.X"} or result is None


# ---- Modifier purity ----------------------------------------------------


def test_apply_to_prompt_is_pure_no_side_effects() -> None:
    """A variant's prompt modifier must not mutate global state.
    We can't enforce it via Python types, but we test the
    contract that calling the modifier twice on the same input
    returns identical output."""
    spec = VariantSpec(
        variant_id="A",
        allocation_pct=5,
        condition=_always,
        apply_to_prompt=_prepend("PREFIX"),
    )
    assert spec.apply_to_prompt("base") == spec.apply_to_prompt("base")
    assert spec.apply_to_prompt("base") == "PREFIX\nbase"
