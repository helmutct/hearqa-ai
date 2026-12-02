"""Detect + strip the ``__topic_status__: continuing|shifted`` marker.

When the user is in **topic mode** (multi-turn follow-up on a single
problem), the system prompt asks Claude to emit a trailing status line so
the UI can surface a "looks like a new question — end topic?" suggestion
when the user drifts. The marker MUST NOT reach the user.

The frontend has a mirror scrub as a safety net (``stripTopicStatusMarker``
in ``parseEvaluation.ts``), but server-side stripping is what keeps the
persisted ``SessionMessage.content`` clean.

This is the verbatim port of the Java
``ContextAwareAiService.parseTopicMarker`` regex.
"""

from __future__ import annotations

import re
from typing import NamedTuple

# Permissive matcher — tolerates the variations Claude produces in practice:
# inline (no preceding newline), quoted values, trailing periods, single
# underscores instead of double, spaces around the dunder name, mixed case.
_MARKER_RE = re.compile(
    r'(?i)\s*_{1,2}\s*topic[_\s]*status\s*_{1,2}\s*[:\-=]\s*"?(continuing|shifted)"?\.?\s*'
)
_DOUBLE_SPACE_RE = re.compile(r"[ \t]{2,}")
_TRIPLE_NEWLINE_RE = re.compile(r"\n{3,}")


class TopicMarkerResult(NamedTuple):
    cleaned_response: str
    shifted: bool


def parse_topic_marker(response: str | None) -> TopicMarkerResult:
    """Strip every topic marker from ``response`` and return ``shifted=True``
    iff any of them said ``shifted``.

    Returns the original string with ``shifted=False`` when the marker
    is absent — that is the "still on topic" fail-safe.
    """
    if response is None or not response.strip():
        return TopicMarkerResult(response or "", False)

    shifted = False
    found_any = False
    cleaned_parts: list[str] = []
    prev_end = 0
    for m in _MARKER_RE.finditer(response):
        found_any = True
        if m.group(1).lower() == "shifted":
            shifted = True
        cleaned_parts.append(response[prev_end : m.start()])
        # Replace the marker with a single space so words on either side
        # don't collide if the marker was embedded inline.
        if m.start() > 0 and m.end() < len(response):
            cleaned_parts.append(" ")
        prev_end = m.end()

    if not found_any:
        return TopicMarkerResult(response, False)

    cleaned_parts.append(response[prev_end:])
    result = "".join(cleaned_parts)
    result = _DOUBLE_SPACE_RE.sub(" ", result)
    result = _TRIPLE_NEWLINE_RE.sub("\n\n", result)
    return TopicMarkerResult(result.strip(), shifted)
