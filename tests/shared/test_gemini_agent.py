"""The tool loop, exercised on the paths that decide whether a turn survives.

Every test here drives `run_tool_turn` with a FAKE Gemini client, because the
questions worth asking are about control flow — what happens when a tool
explodes, when the model names a tool we never offered, when the API itself
fails — and none of those need a real model to answer.

The loop's contract, in one line: **a voice turn must degrade, never raise.**
The user has already finished speaking; there is nothing to retry.
"""

from __future__ import annotations

import pytest

from hearqa_ai.live_ai.tools import MAX_TOOL_USE_ROUNDS
from hearqa_ai.shared import gemini_agent


class _Call:
    def __init__(self, name: str, args: dict | None = None) -> None:
        self.name = name
        self.args = args or {}


class _Part:
    def __init__(self, call: _Call | None = None) -> None:
        self.function_call = call


class _Content:
    def __init__(self, parts: list[_Part]) -> None:
        self.parts = parts


class _Candidate:
    def __init__(self, parts: list[_Part]) -> None:
        self.content = _Content(parts)


class _Response:
    def __init__(self, parts: list[_Part], text: str = "") -> None:
        self.candidates = [_Candidate(parts)]
        self.text = text


class _FakeModels:
    """Returns a scripted sequence of responses, one per round."""

    def __init__(self, script: list[_Response] | Exception) -> None:
        self._script = script
        self.calls = 0

    def generate_content(self, **_kw):  # noqa: ANN003
        if isinstance(self._script, Exception):
            raise self._script
        i = min(self.calls, len(self._script) - 1)
        self.calls += 1
        return self._script[i]


class _FakeClient:
    def __init__(self, script) -> None:  # noqa: ANN001
        self.models = _FakeModels(script)


@pytest.fixture()
def patch_client(monkeypatch):
    def _install(script):  # noqa: ANN001
        client = _FakeClient(script)
        monkeypatch.setattr(gemini_agent, "get_vertex_client", lambda: client)
        return client
    return _install


TOOL = {"name": "play_media", "description": "play", "input_schema": {"type": "object", "properties": {}}}


class TestItAnswersAndCollectsActions:
    @pytest.mark.asyncio
    async def test_a_tool_call_runs_and_its_action_is_returned(self, patch_client) -> None:
        patch_client([
            _Response([_Part(_Call("play_media", {"query": "toto africa"}))]),
            _Response([], text="Playing Africa."),
        ])

        async def play(args):  # noqa: ANN001
            assert args == {"query": "toto africa"}
            return {"content": "{}", "is_error": False, "action": {"type": "play"}}

        turn = await gemini_agent.run_tool_turn(
            prompt="play toto africa", executors={"play_media": play}, tool_schemas=[TOOL]
        )
        assert turn.actions == [{"type": "play"}]
        assert turn.tool_names == ["play_media"]
        assert turn.text == "Playing Africa."

    @pytest.mark.asyncio
    async def test_a_plain_answer_needs_no_tools(self, patch_client) -> None:
        patch_client([_Response([], text="Rock is a genre.")])
        turn = await gemini_agent.run_tool_turn(
            prompt="what is rock", executors={}, tool_schemas=[TOOL]
        )
        assert turn.text == "Rock is a genre."
        assert turn.actions == [] and turn.rounds == 1


class TestItDegradesRatherThanRaising:
    """The contract. A spoken sentence cannot be retried."""

    @pytest.mark.asyncio
    async def test_an_api_failure_returns_an_empty_turn(self, patch_client) -> None:
        patch_client(RuntimeError("vertex exploded"))
        turn = await gemini_agent.run_tool_turn(
            prompt="anything", executors={}, tool_schemas=[TOOL]
        )
        assert turn.text == "" and turn.actions == []

    @pytest.mark.asyncio
    async def test_one_failing_tool_does_not_end_the_turn(self, patch_client) -> None:
        """The other tools may still answer, and the model can say what broke."""
        patch_client([
            _Response([_Part(_Call("play_media")), _Part(_Call("other"))]),
            _Response([], text="One of those failed."),
        ])

        async def boom(_args):  # noqa: ANN001
            raise RuntimeError("tool exploded")

        async def ok(_args):  # noqa: ANN001
            return {"content": "{}", "is_error": False, "action": {"type": "recommend"}}

        turn = await gemini_agent.run_tool_turn(
            prompt="x", executors={"play_media": boom, "other": ok}, tool_schemas=[TOOL]
        )
        assert turn.actions == [{"type": "recommend"}], "the healthy tool must still act"
        assert turn.text == "One of those failed."

    @pytest.mark.asyncio
    async def test_an_unknown_tool_is_reported_back_not_dropped(self, patch_client) -> None:
        """A model naming a tool we never offered is a registry/prompt mismatch.
        Telling it lets it recover inside the round budget; silence wastes the
        whole turn."""
        patch_client([
            _Response([_Part(_Call("nonexistent_tool"))]),
            _Response([], text="I cannot do that."),
        ])
        turn = await gemini_agent.run_tool_turn(
            prompt="x", executors={}, tool_schemas=[TOOL]
        )
        assert turn.tool_names == [], "an unoffered tool was never executed"
        assert turn.text == "I cannot do that."

    @pytest.mark.asyncio
    async def test_a_blocked_or_empty_response_does_not_crash(self, patch_client) -> None:
        """A content filter yields candidates == [] — indexing it would turn a
        filter into a 500."""
        empty = _Response([], text="")
        empty.candidates = []
        patch_client([empty])
        turn = await gemini_agent.run_tool_turn(
            prompt="x", executors={}, tool_schemas=[TOOL]
        )
        assert turn.text == "" and turn.actions == []


class TestTheLoopIsBounded:
    @pytest.mark.asyncio
    async def test_a_model_that_never_stops_calling_is_capped(self, patch_client) -> None:
        """An unbounded loop is a model deciding how much of someone's quota to
        spend. The cap is the SAME constant the Bedrock path uses."""
        client = patch_client([_Response([_Part(_Call("play_media"))])])

        async def always(_args):  # noqa: ANN001
            return {"content": "{}", "is_error": False, "action": None}

        turn = await gemini_agent.run_tool_turn(
            prompt="x", executors={"play_media": always}, tool_schemas=[TOOL]
        )
        assert turn.rounds == MAX_TOOL_USE_ROUNDS
        assert client.models.calls == MAX_TOOL_USE_ROUNDS


async def _ok(_args: dict) -> dict:
    """A tool that succeeds and returns an action."""
    return {"content": "{}", "is_error": False, "action": {"type": "play"}}


class TestTextArrivingAlongsideAToolCall:
    """Gemini may put TEXT and a FUNCTION CALL in the same response.

    Observed live: the SDK logs "there are non-text parts in the response:
    ['function_call'], returning concatenated text result from text parts",
    which means `response.text` is a PARTIAL answer written before the tool ran.
    The loop reads `.text` on every round, so the question is what survives.
    """

    @pytest.mark.asyncio
    async def test_the_final_answer_wins_over_the_preamble(self, patch_client) -> None:
        """"Let me check..." must not be the answer the user hears.

        A preamble is written BEFORE the tool result exists, so it cannot
        contain the answer. Read aloud across a room it is worse than silence:
        it sounds like a reply and carries nothing.
        """
        patch_client([
            _Response([_Part(_Call("play_media", {"query": "Raul Seixas"}))],
                      text="Let me look that up..."),
            _Response([], text="Playing Raul Seixas."),
        ])
        turn = await gemini_agent.run_tool_turn(
            prompt="play Raul Seixas",
            executors={"play_media": _ok},
            tool_schemas=[TOOL],
        )
        assert turn.text == "Playing Raul Seixas."

    @pytest.mark.asyncio
    async def test_a_preamble_is_kept_when_the_model_says_nothing_after(
        self, patch_client
    ) -> None:
        """THE HONEST TRADE, stated because it is not obviously right.

        If the last round returns no text, the preamble is all there is. Keeping
        it means the user may hear "Let me look that up..." as the whole reply —
        but the alternative is SILENCE for a request that was understood and
        acted on, and this path already ran the tool and has an action to
        return. A stale sentence plus a song playing is recoverable; nothing at
        all is the failure this whole escalation exists to remove.
        """
        patch_client([
            _Response([_Part(_Call("play_media", {"query": "x"}))], text="One moment."),
            _Response([], text=""),
        ])
        turn = await gemini_agent.run_tool_turn(
            prompt="play x",
            executors={"play_media": _ok},
            tool_schemas=[TOOL],
        )
        assert turn.text == "One moment."
        assert turn.actions, "the tool still ran — the action must survive"


class TestWebSearchIsOfferedAsAnOrdinaryTool:
    """`allow_web_search` used to append `{"google_search": {}}` to the tools
    list. Vertex rejects that (400, "Multiple tools are supported only when they
    are all search tools"), and the merged variant returns a silently ungrounded
    200. It is now a normal function tool wrapping its own grounded call.
    """

    @pytest.mark.asyncio
    async def test_the_flag_adds_the_tool_and_its_executor(self, patch_client) -> None:
        patch_client([_Response([], text="ok")])
        captured: dict = {}

        original = gemini_agent.to_gemini_tools

        def spy(schemas):  # noqa: ANN001
            captured["names"] = {s["name"] for s in schemas}
            return original(schemas)

        gemini_agent.to_gemini_tools = spy
        try:
            await gemini_agent.run_tool_turn(
                prompt="what's in the news?",
                executors={},
                tool_schemas=[TOOL],
                allow_web_search=True,
            )
        finally:
            gemini_agent.to_gemini_tools = original

        assert "web_search" in captured["names"]

    @pytest.mark.asyncio
    async def test_it_is_absent_by_default(self, patch_client) -> None:
        """Grounding is a per-surface decision and costs a nested model call.
        A surface that did not ask for it must not silently pay for it."""
        patch_client([_Response([], text="ok")])
        captured: dict = {}

        original = gemini_agent.to_gemini_tools

        def spy(schemas):  # noqa: ANN001
            captured["names"] = {s["name"] for s in schemas}
            return original(schemas)

        gemini_agent.to_gemini_tools = spy
        try:
            await gemini_agent.run_tool_turn(
                prompt="play x", executors={}, tool_schemas=[TOOL]
            )
        finally:
            gemini_agent.to_gemini_tools = original

        assert "web_search" not in captured["names"]

    @pytest.mark.asyncio
    async def test_a_callers_own_web_search_wins(self, patch_client) -> None:
        """`setdefault`, not assignment. A surface that supplies its own
        implementation (a different provider, a stub in a test) must keep it —
        overwriting it would silently swap the caller's tool for ours."""
        patch_client([
            _Response([_Part(_Call("web_search", {"query": "q"}))]),
            _Response([], text="done"),
        ])
        used: list[str] = []

        async def mine(args):  # noqa: ANN001
            used.append("caller")
            return {"content": "{}", "is_error": False}

        await gemini_agent.run_tool_turn(
            prompt="news?",
            executors={"web_search": mine},
            tool_schemas=[TOOL],
            allow_web_search=True,
        )
        assert used == ["caller"]

    @pytest.mark.asyncio
    async def test_the_callers_executor_dict_is_not_mutated(self, patch_client) -> None:
        """The caller's dict is COPIED before the tool is added. Mutating an
        argument would leak `web_search` into a registry the caller reuses for
        a later turn that did not ask for it."""
        patch_client([_Response([], text="ok")])
        executors: dict = {}

        await gemini_agent.run_tool_turn(
            prompt="news?",
            executors=executors,
            tool_schemas=[TOOL],
            allow_web_search=True,
        )
        assert executors == {}, "the caller's dict must be untouched"

    @pytest.mark.asyncio
    async def test_the_callers_schema_list_is_not_mutated(self, patch_client) -> None:
        patch_client([_Response([], text="ok")])
        schemas = [TOOL]

        await gemini_agent.run_tool_turn(
            prompt="news?", executors={}, tool_schemas=schemas, allow_web_search=True
        )
        assert schemas == [TOOL], "the caller's list must be untouched"
