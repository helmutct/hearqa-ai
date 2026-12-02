"""PR 17 — Comprehend PII scrubber tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import hearqa_ai.shared.pii_scrubber as pii_scrubber
from hearqa_ai.shared.pii_scrubber import (
    DATE_TOKEN,
    LOC_TOKEN,
    ORG_TOKEN,
    PERSON_TOKEN,
    scrub,
)


@pytest.fixture(autouse=True)
def _reset_client_cache() -> None:
    """Each test starts with a fresh boto3-client cache state."""
    pii_scrubber._client = None
    pii_scrubber._client_init_attempted = False


def _fake_client_returning(entities: list[dict[str, object]]) -> MagicMock:
    fake = MagicMock()
    fake.detect_entities.return_value = {"Entities": entities}
    return fake


# ---- Regex fallback always applied -----------------------------------------


def test_empty_input_passes_through() -> None:
    assert scrub("") == ""
    assert scrub(None) == ""


def test_regex_pass_runs_even_when_comprehend_unavailable() -> None:
    """Comprehend init failure → regex EMAIL / PHONE etc. still apply."""
    with patch.object(pii_scrubber, "_comprehend_client", return_value=None):
        out = scrub("Contact me at hi@example.com or +1 555-123-4567.")
    assert "[REDACTED_EMAIL]" in out
    # Phone fallback runs too.
    assert "555-123-4567" not in out


# ---- Comprehend integration -------------------------------------------------


def test_person_org_loc_redacted_above_score_threshold() -> None:
    # Offsets are computed against the regex-pass-through text. Since
    # "Sarah Chen at Stripe in New York" carries no email / phone /
    # SSN / card patterns, the regex pass is a no-op and these
    # offsets line up with the raw input.
    fake = _fake_client_returning(
        [
            {"Type": "PERSON", "Score": 0.99, "BeginOffset": 0, "EndOffset": 10},   # Sarah Chen
            {"Type": "ORGANIZATION", "Score": 0.99, "BeginOffset": 14, "EndOffset": 20},  # Stripe
            {"Type": "LOCATION", "Score": 0.99, "BeginOffset": 24, "EndOffset": 32},  # New York
        ],
    )
    with patch.object(pii_scrubber, "_comprehend_client", return_value=fake):
        out = scrub("Sarah Chen at Stripe in New York")
    assert PERSON_TOKEN in out
    assert ORG_TOKEN in out
    assert LOC_TOKEN in out
    assert "Sarah Chen" not in out
    assert "Stripe" not in out
    assert "New York" not in out


def test_low_confidence_entities_are_kept() -> None:
    fake = _fake_client_returning(
        [
            {"Type": "PERSON", "Score": 0.50, "BeginOffset": 0, "EndOffset": 5},
        ],
    )
    with patch.object(pii_scrubber, "_comprehend_client", return_value=fake):
        out = scrub("Hello world.")
    assert PERSON_TOKEN not in out


def test_unknown_entity_types_pass_through() -> None:
    fake = _fake_client_returning(
        [
            {"Type": "COMMERCIAL_ITEM", "Score": 0.99, "BeginOffset": 0, "EndOffset": 6},
            {"Type": "QUANTITY", "Score": 0.99, "BeginOffset": 7, "EndOffset": 10},
        ],
    )
    with patch.object(pii_scrubber, "_comprehend_client", return_value=fake):
        out = scrub("Coffee 12 cups")
    # No PERSON / ORG / LOC types → nothing redacted.
    assert "Coffee" in out
    assert "12" in out


def test_date_entity_redacted() -> None:
    fake = _fake_client_returning(
        [{"Type": "DATE", "Score": 0.99, "BeginOffset": 11, "EndOffset": 22}],
    )
    with patch.object(pii_scrubber, "_comprehend_client", return_value=fake):
        out = scrub("Meeting on 2026-01-15.")
    assert DATE_TOKEN in out


def test_comprehend_api_failure_falls_back_to_regex_only() -> None:
    """A live Comprehend RPC error must not block log emission. The
    regex pass on EMAIL / PHONE / SSN / CARD still applies; PERSON /
    ORG / LOC entities pass through without redaction."""
    fake = MagicMock()
    fake.detect_entities.side_effect = RuntimeError("Comprehend 5xx")
    with patch.object(pii_scrubber, "_comprehend_client", return_value=fake):
        out = scrub("Sarah Chen emailed hi@example.com")
    # Regex still scrubs email.
    assert "[REDACTED_EMAIL]" in out
    # Comprehend failed — PERSON not redacted (no NAME token).
    assert PERSON_TOKEN not in out


# ---- Replacement ordering correctness --------------------------------------


def test_multiple_entities_replaced_without_offset_drift() -> None:
    """Entities are applied tail-to-head so earlier-offset entries see
    the original text positions."""
    text = "Alice met Bob at Acme HQ"
    # "Alice"=0..5, " met "=5..10, "Bob"=10..13, " at "=13..17, "Acme"=17..21
    fake = _fake_client_returning(
        [
            {"Type": "PERSON", "Score": 0.99, "BeginOffset": 0, "EndOffset": 5},
            {"Type": "PERSON", "Score": 0.99, "BeginOffset": 10, "EndOffset": 13},
            {"Type": "ORGANIZATION", "Score": 0.99, "BeginOffset": 17, "EndOffset": 21},
        ],
    )
    with patch.object(pii_scrubber, "_comprehend_client", return_value=fake):
        out = scrub(text)
    assert out.count(PERSON_TOKEN) == 2
    assert out.count(ORG_TOKEN) == 1
    assert "Alice" not in out and "Bob" not in out and "Acme" not in out
    # The non-entity tokens survive (verifies replacement is bounded).
    assert " met " in out and " at " in out


def test_overlapping_offsets_skipped_safely() -> None:
    """A malformed Comprehend response with out-of-range offsets must
    not crash; the entity is simply skipped."""
    fake = _fake_client_returning(
        [
            {"Type": "PERSON", "Score": 0.99, "BeginOffset": 0, "EndOffset": 999},
        ],
    )
    with patch.object(pii_scrubber, "_comprehend_client", return_value=fake):
        out = scrub("Hello.")
    # Out-of-range offset means the entity replacement is skipped.
    assert out == "Hello."
