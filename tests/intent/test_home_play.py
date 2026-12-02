"""Recommend-vs-play guard for the instant-play fast path.

The bug: a user asking for RECOMMENDATIONS got media auto-played. The fast
path (`_extract_home_play`) must fire ONLY for explicit play imperatives, and
must bow out for informational / recommendation phrasings so the agentic chat
can return choosable cards via `recommend_media` instead.
"""

from __future__ import annotations

import pytest

from hearqa_ai.intent.agent import _extract_home_play

# Explicit ACTION commands the fast path is designed to catch (play / watch /
# listen to / tune to) → should produce a play intent. ("put on X" without a
# noun anchor is intentionally left to the agentic chat's play_media tool.)
ACTION_PHRASES = [
    "play Big Buck Bunny",
    "watch Sintel",
    "listen to Take Five",
    "tune to the news",
]

# Informational / RECOMMEND asks → must NOT produce a play intent.
RECOMMEND_PHRASES = [
    "recommend me horror movies",
    "recommend some jazz",
    "suggest a good documentary",
    "what should I watch tonight",
    "any good sci-fi movies",
    "give me some movie ideas",
    "show me some options",
    "play something like Daft Punk",
    "movies similar to Inception",
    "more like this",
    "best horror movies",
    "good movies to watch",
]


@pytest.mark.parametrize("text", ACTION_PHRASES)
def test_action_phrases_play(text: str) -> None:
    assert _extract_home_play(text) is not None, f"expected play intent for {text!r}"


@pytest.mark.parametrize("text", RECOMMEND_PHRASES)
def test_recommend_phrases_do_not_play(text: str) -> None:
    assert _extract_home_play(text) is None, f"recommend phrase must NOT auto-play: {text!r}"
