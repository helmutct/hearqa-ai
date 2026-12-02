"""Web search: the shape it must have, and the failure it must not hide.

THE BUG THIS FILE EXISTS FOR is not a crash — it is a 200.

Vertex rejects grounding alongside function declarations outright (400,
"Multiple tools are supported only when they are all search tools"), which is
loud and safe. But merging both into ONE tool entry returns **200 and is
silently ungrounded**: `grounding_chunks` empty, the model answering from its
own weights while every log line says success. Measured live — that shape would
have shipped a web-search feature that never searches.

So the tests below care about two things above all: that the grounded call goes
out ALONE, and that an answer arriving without sources is reported as uncertain
rather than passed off as researched.
"""

from __future__ import annotations

from typing import Any

import pytest

from hearqa_ai.shared import web_search
from hearqa_ai.shared.gemini_tools import search_only_tools, to_gemini_tools


class _Web:
    def __init__(self, title: str) -> None:
        self.title = title
        self.uri = f"https://{title}/x"


class _Chunk:
    def __init__(self, title: str) -> None:
        self.web = _Web(title)


class _Meta:
    def __init__(self, titles: list[str]) -> None:
        self.grounding_chunks = [_Chunk(t) for t in titles]


class _Candidate:
    def __init__(self, titles: list[str] | None) -> None:
        if titles is not None:
            self.grounding_metadata = _Meta(titles)


class _Response:
    def __init__(self, text: str, titles: list[str] | None) -> None:
        self.text = text
        self.candidates = [_Candidate(titles)]


@pytest.fixture()
def capture(monkeypatch):
    """Install a fake client and hand back what it was called with."""
    seen: dict[str, Any] = {}

    def _install(response: Any) -> dict[str, Any]:
        class _Models:
            def generate_content(self, **kw: Any) -> Any:
                seen.update(kw)
                if isinstance(response, Exception):
                    raise response
                return response

        class _Client:
            models = _Models()

        monkeypatch.setattr(web_search, "get_vertex_client", lambda: _Client())
        return seen

    return _install


class TestTheGroundedCallGoesOutAlone:
    @pytest.mark.asyncio
    async def test_no_function_declarations_ride_along(self, capture) -> None:
        """THE 400 THIS PREVENTS, and the silent 200 behind it.

        If a future change appends the registry to this request, Vertex either
        rejects it or — worse — accepts a merged shape and returns an answer
        that was never grounded.
        """
        seen = capture(_Response("Argentina won.", ["wikipedia.org"]))
        await web_search.execute_web_search({"query": "who won in 2022?"})

        # THE SDK COERCES the plain dict into a `Tool` object, so this asserts
        # on the coerced form — comparing against `search_only_tools()` verbatim
        # passes only while nothing is coerced, which is not a property worth
        # pinning. What matters is what the request CARRIES.
        tools = seen["config"].tools
        assert len(tools) == 1, "grounding must travel alone"
        only = tools[0]
        assert getattr(only, "google_search", None) is not None
        assert not getattr(only, "function_declarations", None), (
            "a function declaration alongside grounding is a 400 — or worse, a "
            "silently ungrounded 200"
        )

    def test_the_search_tools_list_holds_nothing_else(self) -> None:
        assert search_only_tools() == [{"google_search": {}}]

    def test_the_converter_never_emits_grounding_on_its_own(self) -> None:
        """`to_gemini_tools` must stay grounding-free — mixing is what fails."""
        converted = to_gemini_tools([web_search.WEB_SEARCH_TOOL])
        assert {"google_search": {}} not in converted


class TestAnUngroundedAnswerIsNotPassedOffAsResearched:
    @pytest.mark.asyncio
    async def test_missing_sources_are_flagged_as_uncertain(self, capture) -> None:
        """The whole point. An answer with no citations came from the model's
        own weights — exactly what the user asked us not to rely on for things
        that change. The outer model is told so it can hedge."""
        capture(_Response("Some team won.", []))
        out = await web_search.execute_web_search({"query": "who won?"})

        assert "uncertain" in out["content"].lower()
        # NOT an error: the text may still be useful, and failing the tool would
        # lose the turn. It is the CLAIM that is downgraded, not the result.
        assert out["is_error"] is False

    @pytest.mark.asyncio
    async def test_a_grounded_answer_names_its_sources(self, capture) -> None:
        capture(_Response("Argentina won.", ["wikipedia.org", "britannica.com"]))
        out = await web_search.execute_web_search({"query": "who won?"})

        assert "wikipedia.org" in out["content"]
        assert "britannica.com" in out["content"]
        assert "uncertain" not in out["content"].lower()

    @pytest.mark.asyncio
    async def test_sources_are_capped_and_deduplicated(self, capture) -> None:
        """Read aloud, a list of nine domains crowds out the answer itself."""
        capture(_Response("x", ["a.com", "a.com", "b.com", "c.com", "d.com", "e.com"]))
        out = await web_search.execute_web_search({"query": "q"})

        named = out["content"].split("Sources: ")[1]
        assert named.count("a.com") == 1, "a repeated domain is one source"
        assert len(named.split(", ")) <= web_search.MAX_SOURCES


class TestFailuresDoNotLoseTheTurn:
    @pytest.mark.asyncio
    async def test_an_upstream_error_returns_an_envelope_not_an_exception(
        self, capture
    ) -> None:
        """The outer loop may have already run other tools. Raising here throws
        that work away along with the user's question."""
        capture(RuntimeError("boom"))
        out = await web_search.execute_web_search({"query": "q"})

        assert out["is_error"] is True
        assert "failed" in out["content"].lower()

    @pytest.mark.asyncio
    async def test_an_empty_query_never_reaches_the_model(self, capture) -> None:
        seen = capture(_Response("unused", ["x.com"]))
        out = await web_search.execute_web_search({"query": "   "})

        assert out["is_error"] is True
        assert seen == {}, "an empty search must not cost a model call"

    @pytest.mark.asyncio
    async def test_an_empty_result_is_reported_honestly(self, capture) -> None:
        """Nothing found is a real answer. Inventing something to fill the
        silence is the failure the product's own prompt rules forbid."""
        capture(_Response("", []))
        out = await web_search.execute_web_search({"query": "q"})

        assert out["is_error"] is False
        assert "nothing" in out["content"].lower()

    @pytest.mark.asyncio
    async def test_a_response_with_no_metadata_at_all_does_not_crash(
        self, capture
    ) -> None:
        """An ungrounded reply simply has no `grounding_metadata` attribute."""
        capture(_Response("An answer.", None))
        out = await web_search.execute_web_search({"query": "q"})

        assert out["is_error"] is False
        assert "uncertain" in out["content"].lower()


class TestThePromptAndTheCapabilityMoveTogether:
    """The plan named this risk explicitly: "§2 changes what Adi claims it can
    do. The prompt and the capability must move together, or it refuses or
    hallucinates a browse."

    It very nearly did not. The prompt said "What you cannot do: ... browse the
    open web" long after `web_search` existed, while a chaining example told Adi
    to call it — so the model was simultaneously instructed to use a tool and
    told it did not have one. Measured before the fix: asked "what's in cinemas
    that I also have?", it searched the web and then REFUSED to cross-reference,
    answering half the question.
    """

    def test_the_prompt_no_longer_denies_the_web(self) -> None:
        from hearqa_ai.tier2.prompts import ADI_GENERAL_PROMPT

        assert "browse the open web" not in ADI_GENERAL_PROMPT

    def test_the_prompt_documents_the_tool(self) -> None:
        from hearqa_ai.tier2.prompts import ADI_GENERAL_PROMPT

        assert "web_search" in ADI_GENERAL_PROMPT

    def test_every_tool_the_prompt_names_is_actually_registered(self) -> None:
        """THE GENERAL GUARD, not just this one tool. A prompt that names a tool
        the model was not given produces a refusal — the model believes it
        should call something that is not there."""
        import re

        from hearqa_ai.chats.router import _build_tool_registry_names
        from hearqa_ai.tier2.prompts import ADI_GENERAL_PROMPT

        registered = _build_tool_registry_names()
        # Tool names as the prompt lists them: "- <name> — description"
        named = set(re.findall(r"^- ([a-z_]+) —", ADI_GENERAL_PROMPT, re.M))
        assert named, "precondition: the prompt lists its tools"
        missing = named - registered
        assert not missing, f"the prompt promises {sorted(missing)}, which is not registered"
