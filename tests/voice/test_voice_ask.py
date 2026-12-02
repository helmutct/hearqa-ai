"""The escalation endpoint, and the duplication it is allowed to have.

`voice/ask.py` states its tool registry explicitly instead of importing the chat
path's, because that path assembles its list inline inside a 90-line request
handler with executor closures capturing `user_sub` — there is no function to
call. Extracting it is worthwhile and deliberately not done as part of shipping
a new endpoint.

That decision is only safe if the duplication is BOUNDED and VISIBLE. These
tests are what make it so: every tool the voice surface offers must be one the
chat surface already has, under the same name. A capability that exists on one
surface and not the other is the failure being prevented — this repo already
carries `surface: 'music'`, wired end-to-end on the server, that no client has
ever sent.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home import chat_tools
from hearqa_ai.shared.gemini_tools import to_gemini_tools, tool_names
from hearqa_ai.voice import ask


def _chat_tool_names() -> set[str]:
    """Every tool name the chat path can register, from the module itself.

    Read off `chat_tools` rather than duplicating a list here — a test that
    restates the answer cannot detect the answer changing.
    """
    return {
        str(getattr(chat_tools, n))
        for n in dir(chat_tools)
        if n.endswith("_TOOL_NAME")
    }


class TestTheVoiceRegistryCannotDriftFromTheChatOne:
    def test_every_voice_tool_exists_on_the_chat_surface(self) -> None:
        voice = tool_names(ask._TOOL_SCHEMAS)
        # `open_app` is shared but lives in `shared/open_app.py` rather than
        # `chat_tools.py`, because it is not a media tool — it belongs to no
        # single app by definition. Both surfaces register the SAME object.
        extra = voice - _chat_tool_names() - {"open_app"}
        assert not extra, (
            f"{sorted(extra)} exist only on the voice surface. A tool must be "
            f"added to the shared registry, not to one caller."
        )

    def test_the_schemas_are_the_same_objects_not_copies(self) -> None:
        """Identity, not equality. A copied schema drifts silently when the
        original's description is tuned — and these descriptions are prompt text
        the model reads to decide when to call the tool."""
        assert ask.PLAY_MEDIA_TOOL is chat_tools.PLAY_MEDIA_TOOL
        assert ask.WHERE_TO_WATCH_TOOL is chat_tools.WHERE_TO_WATCH_TOOL

    def test_every_schema_converts_for_gemini(self) -> None:
        """Runs the REAL registry through the real converter, so a future tool
        with an unconvertible schema fails here rather than at request time."""
        converted = to_gemini_tools(ask._TOOL_SCHEMAS)
        assert tool_names(converted) == tool_names(ask._TOOL_SCHEMAS)


class TestTheRegistrySuitsTheSurface:
    def test_favorite_track_is_absent(self) -> None:
        """It acts on the song already playing and takes no arguments. This
        endpoint is reached ONLY when the ask was not a transport verb, so a
        model calling it here is acting on something nobody asked about."""
        assert chat_tools.FAVORITE_TRACK_TOOL_NAME not in tool_names(ask._TOOL_SCHEMAS)

    def test_it_answers_beyond_music_WITHOUT_becoming_a_video_player(self) -> None:
        """The whole point, and the correction to how this test first read.

        It used to assert `find_vod` and `whats_on_now` were present, calling
        them "why this endpoint exists". They returned PLAY-READY film, series
        and live-channel cards — so the music app would have started playing
        video. Music is music. Reaching beyond music means ANSWERING about it
        and offering the app that can, not doing it here.

        As três tools de vídeo saíram em 2026-12 com as fontes do usuário, então
        a lista por nome virou história. A regra, não: **nada que TOQUE vídeo
        entra aqui**.
        A asserção passou a ser essa — uma tool de vídeo nova nasceria barrada,
        o que a lista fixa não garantia.

        See `tests/shared/test_open_app.py` for the full boundary.
        """
        names = tool_names(ask._TOOL_SCHEMAS)
        # Information and out-links: allowed.
        assert chat_tools.WHERE_TO_WATCH_TOOL_NAME in names
        # The honest answer for anything this app cannot do.
        assert "open_app" in names
        # Playback of video: never. Vale para qualquer tool que ponha vídeo na
        # tela, inclusive as que ainda não existem.
        proibidas = {"find_vod", "whats_on_now", "watch_game", "play_on_tv"}
        assert proibidas.isdisjoint(names), (
            f"o app de música não pode tocar vídeo: {proibidas & set(names)}"
        )

    def test_documents_are_added_only_when_the_user_has_them(self) -> None:
        """Gated exactly as the chat path gates it. Offering a document search
        to a user with no documents invites the model to call it and report
        nothing found — which reads as broken, not empty."""
        import inspect

        src = inspect.getsource(ask.answer_spoken_ask)
        assert "if has_docs:" in src
        assert "search_user_docs" not in {
            *tool_names(ask._TOOL_SCHEMAS)
        }, "the docs tool must not be in the unconditional registry"


class TestItAnswersThroughTheSharedLoop:
    @pytest.mark.asyncio
    async def test_the_query_and_locale_reach_the_model(self, monkeypatch) -> None:
        """The locale rides in the PROMPT rather than a field, because the reply
        is read aloud and must come back in the user's own language."""
        seen: dict = {}

        async def fake_run(**kwargs):  # noqa: ANN003
            seen.update(kwargs)
            from hearqa_ai.shared.gemini_agent import ToolTurn

            turn = ToolTurn()
            turn.text = "ok"
            return turn

        monkeypatch.setattr(ask, "run_tool_turn", fake_run)
        await ask.answer_spoken_ask(user_sub="u1", query="what's on TV?", locale="pt")

        assert "what's on TV?" in seen["prompt"]
        assert "pt" in seen["prompt"]
        assert seen["system_instruction"] is ask.SYSTEM_PROMPT

    @pytest.mark.asyncio
    async def test_no_locale_leaves_the_prompt_clean(self, monkeypatch) -> None:
        seen: dict = {}

        async def fake_run(**kwargs):  # noqa: ANN003
            seen.update(kwargs)
            from hearqa_ai.shared.gemini_agent import ToolTurn

            return ToolTurn()

        monkeypatch.setattr(ask, "run_tool_turn", fake_run)
        await ask.answer_spoken_ask(user_sub="u1", query="what's on TV?")
        assert seen["prompt"] == "what's on TV?"


class TestThePromptStatesWhatTheLoopAllows:
    """The 3-round loop has always PERMITTED chaining; nothing told the model.

    Verified live before this was written: given "play something from the album
    mentioned in my contract", the model calls `search_user_docs`, reads
    "Kind of Blue", then calls `play_media` with that value — two tools, one
    turn. The prompt now says so, because a capability the model never
    exercises is the same as one that does not exist.
    """

    def test_it_says_tools_may_be_combined(self) -> None:
        assert "TOOLS COMBINE" in ask.SYSTEM_PROMPT

    def test_it_forbids_guessing_when_the_first_tool_finds_nothing(self) -> None:
        """THE DANGEROUS HALF. Chaining invites the model to invent a name to
        feed the second tool when the first returns nothing — which plays
        something the user never mentioned, out loud, across a room."""
        prompt = ask.SYSTEM_PROMPT.lower()
        assert "found nothing" in prompt or "if it found nothing" in prompt
        assert "never mentioned" in prompt

    def test_the_chat_surface_carries_the_same_rule(self) -> None:
        """Both surfaces run the SAME executors. A rule on one and not the
        other is how "ask anything from anywhere" stops being true."""
        from hearqa_ai.tier2.prompts import ADI_GENERAL_PROMPT

        assert "TOOLS COMBINE IN ONE TURN" in ADI_GENERAL_PROMPT
        assert "do not guess a name" in ADI_GENERAL_PROMPT
