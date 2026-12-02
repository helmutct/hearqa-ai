"""PR 17 — Comprehend-backed PII scrubber for observability logs.

The existing ``shared/pii.py`` redacts EMAIL / PHONE / SSN / CARD via
regex; that's enough for transcripts headed to the LLM. For the
*observability path* — every ``tier1_reason`` string we stamp into
CloudWatch logs / DDB — we want broader coverage so a transcript
quoted in a log line ("user asked about Sarah Chen at Stripe") loses
the named entities too. Comprehend's ``detect_entities`` covers
PERSON / ORGANIZATION / LOCATION / DATE etc.

Cost: $0.0001 per 100-char unit → < $1/day at the current scale.
Latency: ~50-100 ms per call → we batch as much as we can, and the
fallback path (regex-only `pii.redact`) takes over on Comprehend
failure so a Comprehend outage never blocks log emission.

The scrubber is intentionally synchronous and best-effort; the
router calls it inline before stamping ``custom['tier1_reason']``.
For very high call volumes we could move this to an async worker —
the API surface stays the same.
"""

from __future__ import annotations

import os
from typing import Final

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.pii import redact as regex_redact

log = get_logger(__name__)


# Lazy module-level Comprehend client to amortize the boto3 init cost
# across calls inside the same warm Lambda instance.
_client = None
_client_init_attempted = False


def _comprehend_client() -> object | None:
    """Lazy-initialise the Comprehend client. Returns None on init
    failure so callers fall through to the regex-only path."""
    global _client, _client_init_attempted
    if _client is not None:
        return _client
    if _client_init_attempted:
        return None
    _client_init_attempted = True
    try:
        import boto3  # type: ignore[import-untyped]

        region = os.environ.get("AWS_REGION") or "us-east-1"
        _client = boto3.client("comprehend", region_name=region)
        return _client
    except Exception:
        log.warning(
            "pii_scrubber_comprehend_init_failed_using_regex_fallback",
            exc_info=True,
        )
        return None


PERSON_TOKEN: Final[str] = "<NAME>"
ORG_TOKEN: Final[str] = "<ORG>"
LOC_TOKEN: Final[str] = "<LOC>"
DATE_TOKEN: Final[str] = "<DATE>"

# Comprehend's English-name → placeholder map. Other entity types
# (COMMERCIAL_ITEM, QUANTITY, TITLE, OTHER, EVENT) intentionally
# pass through — they're not personal identifiers.
_ENTITY_TOKENS: dict[str, str] = {
    "PERSON": PERSON_TOKEN,
    "ORGANIZATION": ORG_TOKEN,
    "LOCATION": LOC_TOKEN,
    "DATE": DATE_TOKEN,
}

# Hard cap to keep a single Comprehend call under the 5 000 byte
# DetectEntities limit + tighten the per-call cost.
_MAX_CHARS_PER_CALL: Final[int] = 2_000

# Minimum confidence score Comprehend assigns to an entity for us to
# act on it. The default 0.5 picks up enough noise (capitalised
# titles, common-word names like "Mark" / "Will") that we'd over-
# redact log lines; 0.85 keeps the false-positive rate low while
# still catching the genuine PII targets.
_MIN_ENTITY_SCORE: Final[float] = 0.85


def scrub(text: str | None, *, language_code: str = "en") -> str:
    """Scrub PERSON / ORG / LOCATION / DATE entities from ``text``,
    after also running the regex EMAIL/PHONE/SSN/CARD pass.

    On Comprehend failure (init / API call / quota), falls back to
    regex-only redaction. Empty / None input is a no-op.

    Args:
        text: free-form string to scrub.
        language_code: Comprehend ``LanguageCode`` (e.g. "en", "pt",
            "es", "fr", "de"). Comprehend currently does NOT support
            "hi" / "ja" / "ko" for ``detect_entities``; callers
            should map to the regex-only path or pass "en" knowing
            the multilingual coverage is partial. Defaults to "en".
    """
    if not text:
        return text or ""
    # Always run the regex pass first — covers EMAIL / SSN / CARD /
    # PHONE which Comprehend doesn't classify under our entity set.
    intermediate = regex_redact(text)
    if not intermediate:
        return intermediate
    if len(intermediate) > _MAX_CHARS_PER_CALL:
        intermediate = intermediate[:_MAX_CHARS_PER_CALL]

    client = _comprehend_client()
    if client is None:
        return intermediate

    try:
        resp = client.detect_entities(  # type: ignore[attr-defined]
            Text=intermediate,
            LanguageCode=language_code,
        )
    except Exception:
        log.warning(
            "pii_scrubber_comprehend_call_failed_using_regex_fallback",
            exc_info=True,
        )
        return intermediate

    entities = resp.get("Entities") or []
    # Sort by descending position so replacements don't shift the
    # offsets of the entries that haven't been applied yet.
    entities = sorted(
        (e for e in entities if e.get("Score", 0.0) >= _MIN_ENTITY_SCORE),
        key=lambda e: int(e.get("BeginOffset", 0)),
        reverse=True,
    )
    out = intermediate
    for ent in entities:
        token = _ENTITY_TOKENS.get(str(ent.get("Type", "")))
        if not token:
            continue
        begin = int(ent.get("BeginOffset", 0))
        end = int(ent.get("EndOffset", 0))
        if 0 <= begin < end <= len(out):
            out = out[:begin] + token + out[end:]
    return out


__all__ = [
    "DATE_TOKEN",
    "LOC_TOKEN",
    "ORG_TOKEN",
    "PERSON_TOKEN",
    "scrub",
]
