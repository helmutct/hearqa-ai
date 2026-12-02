"""Conservative PII redaction for text headed to the LLM.

Verbatim port of the Java ``hearqa.api.util.PiiRedactor`` regex set.
We keep the patterns identical so a session summary generated from
Python matches what Java's live-AI path was redacting before A2.

The token strings are also identical so downstream analytics that
count REDACTED_* occurrences continue to bucket consistently.

Pattern set is intentionally small + conservative:
  - Email — RFC-leaning, anchored at word boundaries
  - SSN-like — US 3-2-4 digits with hyphens
  - Credit-card-like — 13-19 digits in 4-4-4-4 / contiguous groupings
  - Phone — 10-15 contiguous digits with common separators

Order matters: SSN and card run before phone so the more specific
pattern claims the digits first.
"""

from __future__ import annotations

import re

EMAIL_TOKEN = "[REDACTED_EMAIL]"
PHONE_TOKEN = "[REDACTED_PHONE]"
SSN_TOKEN = "[REDACTED_SSN]"
CARD_TOKEN = "[REDACTED_CARD]"


_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_CARD = re.compile(r"\b(?:\d{4}[\s-]?){3}\d{1,4}\b")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE = re.compile(
    r"\b(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?){2,4}\d{2,4}\b",
)


def redact(text: str | None) -> str:
    """Apply the redaction pass. ``None`` and empty pass through unchanged."""
    if not text:
        return text or ""
    out = _EMAIL.sub(EMAIL_TOKEN, text)
    out = _SSN.sub(SSN_TOKEN, out)
    out = _CARD.sub(CARD_TOKEN, out)
    out = _PHONE.sub(PHONE_TOKEN, out)
    return out


__all__ = [
    "CARD_TOKEN",
    "EMAIL_TOKEN",
    "PHONE_TOKEN",
    "SSN_TOKEN",
    "redact",
]
