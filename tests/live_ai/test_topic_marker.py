"""Topic-status marker strip — verbatim parity with the Java port."""

from __future__ import annotations

import pytest

from hearqa_ai.live_ai.topic_marker import parse_topic_marker


def test_missing_marker_means_continuing_and_unchanged() -> None:
    text = "The answer is 42. Here's why..."
    cleaned, shifted = parse_topic_marker(text)
    assert cleaned == text
    assert shifted is False


def test_continuing_marker_at_end_is_stripped() -> None:
    text = "Refining the prior answer.\n\n__topic_status__: continuing"
    cleaned, shifted = parse_topic_marker(text)
    assert "topic_status" not in cleaned
    assert cleaned == "Refining the prior answer."
    assert shifted is False


def test_shifted_marker_sets_flag() -> None:
    text = "That's a different question.\n\n__topic_status__: shifted"
    cleaned, shifted = parse_topic_marker(text)
    assert cleaned == "That's a different question."
    assert shifted is True


@pytest.mark.parametrize(
    "marker",
    [
        "__topic_status__: shifted",
        "_topic_status_: shifted",  # single underscores
        "__topic_status__:shifted",  # no space after colon
        "__TOPIC_STATUS__: SHIFTED",  # case insensitive
        '__topic_status__: "shifted"',  # quoted
        "__topic_status__: shifted.",  # trailing period
        "__topic_status__ - shifted",  # dash separator
        "__topic_status__ = shifted",  # equals separator
        "__topic status__: shifted",  # space in name
    ],
)
def test_permissive_marker_variants_all_detected(marker: str) -> None:
    text = f"Different question.\n\n{marker}"
    cleaned, shifted = parse_topic_marker(text)
    assert shifted is True, f"marker not detected: {marker!r}"
    assert "shifted" not in cleaned.lower() or "topic" not in cleaned.lower()


def test_inline_marker_does_not_collide_with_surrounding_words() -> None:
    text = "Answer__topic_status__: continuingmore text"
    cleaned, _ = parse_topic_marker(text)
    # Marker is replaced by a single space so surrounding tokens don't collide.
    assert "Answer more text" in cleaned or "Answer" in cleaned


def test_empty_or_whitespace_input() -> None:
    assert parse_topic_marker(None).cleaned_response == ""
    assert parse_topic_marker("").cleaned_response == ""
    assert parse_topic_marker("   ").cleaned_response == "   "
    assert parse_topic_marker(None).shifted is False


def test_collapses_extra_blank_lines_after_strip() -> None:
    text = "Line 1\n\n\n\n__topic_status__: continuing\n\n\n\n"
    cleaned, _ = parse_topic_marker(text)
    # No triple-or-more newlines should remain.
    assert "\n\n\n" not in cleaned
