"""Two vendors, ONE registry — asserted, not hoped for.

The whole design of `shared/gemini_tools.py` rests on one claim: the executors in
`home/chat_tools.py` are provider-neutral, so only the schema WRAPPER differs
between Anthropic and Gemini. If that stops being true, the two agent paths
quietly diverge and a user discovers it by asking the one app whose registry lost
a capability.

These tests exist to make that divergence a red build.

THE FAILURE BEING PREVENTED is specific and has a precedent in this codebase:
`surface: 'music'` is wired end-to-end on the server and **no client has ever
sent it** — a capability that exists, passes review, and is dead. A second tool
registry would rot the same way, invisibly.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.chat_tools import (
    FIND_VOD_TOOL,
    PLAY_MEDIA_TOOL,
    RECOMMEND_MEDIA_TOOL,
    RECOMMEND_SIMILAR_TOOL,
    WATCH_GAME_TOOL,
    WHATS_ON_NOW_TOOL,
    WHERE_TO_WATCH_TOOL,
)
from hearqa_ai.shared.gemini_tools import (
    UnsupportedToolSchema,
    to_gemini_declaration,
    to_gemini_tools,
    tool_names,
    search_only_tools,
)

# The real registry the Bedrock path offers on a general surface.
REAL_TOOLS = [
    PLAY_MEDIA_TOOL,
    RECOMMEND_MEDIA_TOOL,
    RECOMMEND_SIMILAR_TOOL,
    WHERE_TO_WATCH_TOOL,
    WHATS_ON_NOW_TOOL,
    WATCH_GAME_TOOL,
    FIND_VOD_TOOL,
]


class TestTheTwoVendorsOfferTheSameCapabilities:
    def test_no_tool_is_lost_in_conversion(self) -> None:
        """The drift guard. Names must survive exactly — no additions either,
        since an extra name means someone built a Gemini-only tool instead of
        adding it to the shared registry."""
        assert tool_names(to_gemini_tools(REAL_TOOLS)) == tool_names(REAL_TOOLS)

    def test_every_real_tool_converts(self) -> None:
        """Runs against the ACTUAL schemas, not fixtures. A new tool with an
        unconvertible schema fails here rather than at request time."""
        converted = to_gemini_tools(REAL_TOOLS)
        assert len(converted) == 1, "Gemini takes ONE entry holding many declarations"
        assert len(converted[0]["function_declarations"]) == len(REAL_TOOLS)


class TestTheConversionItself:
    def test_input_schema_becomes_parameters(self) -> None:
        """The entire transformation, stated once."""
        out = to_gemini_declaration(PLAY_MEDIA_TOOL)
        assert set(out) == {"name", "description", "parameters"}
        assert out["parameters"] == PLAY_MEDIA_TOOL["input_schema"]

    def test_name_and_description_pass_through_untouched(self) -> None:
        """Both are load-bearing PROMPT TEXT — the model reads them to decide
        when to call the tool. Rewriting them for one vendor would make the two
        paths behave differently on identical input."""
        out = to_gemini_declaration(PLAY_MEDIA_TOOL)
        assert out["name"] == PLAY_MEDIA_TOOL["name"]
        assert out["description"] == PLAY_MEDIA_TOOL["description"]

    def test_a_tool_with_no_parameters_still_gets_an_object(self) -> None:
        """Anthropic tolerates a missing `input_schema`; Gemini rejects a
        declaration without `parameters`. The six transport tools (skip, pause…)
        are exactly this shape."""
        out = to_gemini_declaration({"name": "skip_track", "description": "skip"})
        assert out["parameters"] == {"type": "object", "properties": {}}


class TestItFailsLoudlyRatherThanAtTheAPI:
    def test_an_unexpressible_schema_names_the_tool(self) -> None:
        """A `$ref`/`oneOf` tool would otherwise produce a Gemini 400 that says
        nothing about WHICH of fourteen tools was at fault."""
        bad = {
            "name": "future_tool",
            "description": "x",
            "input_schema": {"type": "object", "properties": {"a": {"oneOf": [{"type": "string"}]}}},
        }
        with pytest.raises(UnsupportedToolSchema, match="future_tool"):
            to_gemini_declaration(bad)

    def test_a_nameless_tool_is_rejected(self) -> None:
        with pytest.raises(UnsupportedToolSchema):
            to_gemini_declaration({"description": "no name"})


class TestGroundingCannotRideWithTheFunctions:
    """This class previously asserted the OPPOSITE, and was wrong.

    It read: "Gemini supports built-in tools and custom functions in ONE
    request — that combination is what lets 'what's in theatres that we have?'
    ground on the web and then call find_vod." The test passed, because it only
    checked that a dict had been appended to a list. Nothing ever sent it.

    Measured against the live Vertex API:

        functions only              -> 200
        google_search only          -> 200, grounding_metadata, 9 chunks
        BOTH, as two tool entries   -> 400 INVALID_ARGUMENT
              "Multiple tools are supported only when they are all search tools."
        BOTH, merged into one entry -> 200, and grounding_chunks EMPTY

    The last line is why this matters more than a fixed docstring: that shape
    looks like success everywhere except the answer, which comes from the
    model's own weights. Web search is therefore its OWN request, wrapped as an
    ordinary tool — see `shared/web_search.py`.
    """

    def test_the_grounded_request_carries_nothing_else(self) -> None:
        assert search_only_tools() == [{"google_search": {}}]

    def test_the_function_converter_never_adds_grounding(self) -> None:
        """The two must stay separable; folding them is the 400 above."""
        assert {"google_search": {}} not in to_gemini_tools(REAL_TOOLS)

    def test_there_is_no_way_to_ask_for_both(self) -> None:
        """`with_google_search` is GONE, deliberately. Leaving it as a
        deprecated shim would keep a call site available for the one shape the
        API rejects."""
        import hearqa_ai.shared.gemini_tools as mod

        assert not hasattr(mod, "with_google_search")
