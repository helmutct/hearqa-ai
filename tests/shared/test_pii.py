"""Tests for the PII redactor — verbatim port of Java's PiiRedactor.

The patterns are deliberately conservative; over-redaction (eating
legitimate doc content) is worse than under-redaction (missing a
non-obvious format). These tests pin the high-confidence cases the
Java side covered and nothing more — false negatives on the long tail
(IBAN, CPF, NIN) are by design.
"""

from __future__ import annotations

import pytest

from hearqa_ai.shared.pii import (
    CARD_TOKEN,
    EMAIL_TOKEN,
    PHONE_TOKEN,
    SSN_TOKEN,
    redact,
)


@pytest.mark.parametrize(
    "raw,expected_token",
    [
        ("Email me at alice@example.com.", EMAIL_TOKEN),
        ("My contact: bob.smith+tag@sub.example.co.", EMAIL_TOKEN),
    ],
)
def test_email_redacted(raw: str, expected_token: str) -> None:
    assert expected_token in redact(raw)


def test_ssn_redacted() -> None:
    assert SSN_TOKEN in redact("SSN: 123-45-6789")


@pytest.mark.parametrize(
    "raw",
    [
        "4111 1111 1111 1111",
        "4111-1111-1111-1111",
        "5500000000000004",
    ],
)
def test_card_redacted(raw: str) -> None:
    assert CARD_TOKEN in redact(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "Call (415) 555-1234",
        "Phone: +1 415 555 1234",
        "+55 11 91234-5678",
    ],
)
def test_phone_redacted(raw: str) -> None:
    assert PHONE_TOKEN in redact(raw)


def test_none_and_empty_pass_through() -> None:
    assert redact(None) == ""
    assert redact("") == ""


def test_ssn_takes_precedence_over_phone() -> None:
    """SSN regex runs before phone; the digits would also satisfy
    phone, but the SSN token must win on the canonical 3-2-4 format."""
    out = redact("My SSN is 123-45-6789 and please don't dial it.")
    assert SSN_TOKEN in out
    # The SSN token replaces those digits; the phone token must NOT
    # also appear on the same span (only on additional matches).
    assert out.count(PHONE_TOKEN) == 0


def test_card_takes_precedence_over_phone() -> None:
    """Same precedence story for credit-card-shaped digits."""
    out = redact("Card: 4111 1111 1111 1111")
    assert CARD_TOKEN in out
    # Phone pattern would also accept these digits; the more specific
    # token must claim them first.
    assert out.count(PHONE_TOKEN) == 0
