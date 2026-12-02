"""Music is music. The TV is the TV. The handoff between them.

THE DEFECT THIS FIXES, and it was mine. The first version of the music app's
voice registry included `find_vod`, `whats_on_now` and `watch_game` — all three
return PLAY-READY cards for films, series and live channels. Nothing would have
errored (the shared media type accepts `kind: 'movie'`); a film would simply
have started playing in a music app.

That is not a bug in the sense of a crash. It is a product boundary being
crossed: two apps, two experiences, and the fact that both talk to the same
assistant does not merge them. The best a music app can do with "play a film" is
say where it lives and OFFER to take you there.
"""

from __future__ import annotations

import pytest

from hearqa_ai.shared.open_app import APPS, execute_open_app
from hearqa_ai.voice import ask


class TestTheMusicAppCannotPlayVideo:
    def test_no_video_playback_tool_is_offered(self) -> None:
        """The regression guard. Each of these returns a playable film, series
        or live-channel card; none belongs on a music surface."""
        names = {t["name"] for t in ask._TOOL_SCHEMAS}
        for forbidden in ("find_vod", "whats_on_now", "watch_game"):
            assert forbidden not in names, (
                f"{forbidden} returns play-ready video cards — the music app "
                f"would start a film. Offer open_app instead."
            )

    def test_where_to_watch_is_still_offered(self) -> None:
        """The distinction that makes this a boundary and not a ban: it returns
        INFORMATION and out-links, never playback. "Where can I watch Dune?" is
        a fine question for a music app; playing Dune is not."""
        names = {t["name"] for t in ask._TOOL_SCHEMAS}
        assert "where_to_watch" in names

    def test_the_handoff_is_offered(self) -> None:
        names = {t["name"] for t in ask._TOOL_SCHEMAS}
        assert "open_app" in names, "without this the answer is 'I can't help'"

    def test_the_prompt_states_the_boundary(self) -> None:
        # The registry stops the model ACTING; the prompt stops it CLAIMING.
        assert "cannot play films" in ask.SYSTEM_PROMPT
        assert "never say it is doing so" in ask.SYSTEM_PROMPT

    def test_the_prompt_demands_the_tool_not_just_words(self) -> None:
        """MEASURED: told only to "offer", the model twice replied "I can open
        HearQA TV for you" and called nothing — so there was no button to tap
        and nothing happened. An offer made only in words is worse than useless.
        """
        assert "only in words" in ask.SYSTEM_PROMPT


class TestTheOfferItself:
    @pytest.mark.asyncio
    async def test_it_proposes_rather_than_navigates(self) -> None:
        """`type: "open_app"` is an OFFER the client renders. Being moved
        between apps unasked is disorienting, and on a voice surface — where the
        user may not be looking — a silent jump would lose them entirely."""
        out = await execute_open_app({"app": "music"})
        assert out["action"]["type"] == "open_app"
        assert out["is_error"] is False

    @pytest.mark.asyncio
    async def test_a_named_title_deep_links(self) -> None:
        """Landing on a home screen means searching again by hand, which is the
        friction this exists to remove."""
        out = await execute_open_app({"app": "music", "query": "Chico Buarque"})
        assert out["action"]["url"] == "https://music.hearqa.com/search?q=Chico%20Buarque"

    @pytest.mark.asyncio
    async def test_a_vague_ask_lands_on_the_home_screen(self) -> None:
        """"Put on a film" names nothing, so there is nothing to search for."""
        out = await execute_open_app({"app": "music"})
        assert out["action"]["url"] == "https://music.hearqa.com"

    @pytest.mark.asyncio
    async def test_a_query_is_dropped_where_the_target_cannot_read_it(self) -> None:
        """The portal and karaoke do not parse `/search?q=`. Appending it would
        produce a link that silently ignores the query — the user lands on a
        home screen wondering what happened."""
        for app in ("adi",):
            out = await execute_open_app({"app": app, "query": "something"})
            assert "?q=" not in out["action"]["url"], f"{app} cannot read a query"

    @pytest.mark.asyncio
    async def test_an_unknown_app_is_reported_not_silently_dropped(self) -> None:
        out = await execute_open_app({"app": "spotify"})
        assert out["is_error"] is True

    @pytest.mark.asyncio
    async def test_the_query_is_url_encoded(self) -> None:
        out = await execute_open_app({"app": "music", "query": "Raul Seixas & Os Mutantes"})
        url = out["action"]["url"]
        assert " " not in url and "&" not in url.split("?q=")[1]


class TestTheRegistryMatchesTheProduct:
    def test_karaoke_is_NOT_a_handoff_target(self) -> None:
        """Founder decision, and it matches the code: karaoke has no audio
        capture by design, and guests join by code inside a party. The owner's
        only job is opening the app and picking the first song. A door there
        leads nowhere useful."""
        assert "karaoke" not in APPS

    def test_o_controle_remoto_da_tv_nao_e_mais_um_destino(self) -> None:
        """⚠️ ESTE TESTE AFIRMAVA O CONTRÁRIO, e estava certo até 2026-12.

        Havia TRÊS destinos ligados à televisão: `tv_remote` (o telefone
        dirigindo uma TV pareada), que saiu com `/portal/remote/`; e `tv`
        (`tv.hearqa.com`, o app `hearqa-tv`), que saiu em 2026-12 com o IPTV.

        A lição é a mesma para os dois, e é por isso que este teste continua:
        manter um destino no registro depois que o alvo morre manda quem
        perguntasse "põe X na TV" para uma página que não existe — e a Alexa
        DIZ O ENDEREÇO EM VOZ ALTA, então o defeito é audível.

        O karaokê não entra no lugar: ver `test_karaoke_is_NOT_a_handoff_target`."""
        for morto in ("tv", "tv_remote"):
            assert morto not in APPS, (
                f"o destino `{morto}` voltou — se o app voltou de verdade, este "
                "teste volta a prender a URL dele; se não, é um link quebrado "
                "que a Alexa vai anunciar"
            )


class TestTheAppRegistry:
    def test_every_app_declares_what_it_is_for(self) -> None:
        """The model reads `for` to decide where to send someone; an app with a
        vague purpose gets the wrong traffic."""
        for name, app in APPS.items():
            assert app.get("url", "").startswith("https://"), name
            assert app.get("label"), name
            assert len(app.get("for", "")) > 15, f"{name} needs a real purpose"

    def test_only_apps_that_parse_a_query_declare_a_search_url(self) -> None:
        # Verified in its router: hearqa-music reads `/search?q=`; the portal
        # does not. (hearqa-tv também lia, e saiu em 2026-12.)
        assert APPS["music"].get("search")
        assert not APPS["adi"].get("search")


class TestTheToolResultIsAFactNotAnInstruction:
    """MEASURED, and it shipped wrong first. The result read

        "HearQA TV handles ... Offer to open it."

    and the model read that BACK TO THE USER verbatim — the word "Offer" and
    all, in English, inside an otherwise-Portuguese reply. A later version added
    a `note` saying "a button is already on screen", and that was narrated too:
    describing the interface instead of answering.

    Anything in a tool result phrased as a directive is liable to be spoken as
    one. State facts; the button is attached as an `action` and needs no words.
    """

    @pytest.mark.asyncio
    async def test_it_contains_no_imperative_to_the_model(self) -> None:
        out = await execute_open_app({"app": "music", "reason": "to hear the album"})
        content = out["content"].lower()
        for directive in ("offer to", "you should", "tell the user", "say that"):
            assert directive not in content, f"{directive!r} will be read aloud"

    @pytest.mark.asyncio
    async def test_it_does_not_describe_the_interface(self) -> None:
        """On a voice surface the user cannot look at what you are narrating."""
        out = await execute_open_app({"app": "music"})
        content = out["content"].lower()
        for ui in ("button", "on screen", "tap ", "click"):
            assert ui not in content, f"{ui!r} narrates the UI instead of answering"

    @pytest.mark.asyncio
    async def test_it_is_structured_so_the_model_rephrases_rather_than_echoes(
        self,
    ) -> None:
        """JSON, not a sentence. A ready-made sentence invites echoing; fields
        have to be turned into the user's own language."""
        import json

        out = await execute_open_app({"app": "music", "query": "Raul Seixas"})
        parsed = json.loads(out["content"])
        assert parsed["app"] == "HearQA Music"
        assert parsed["deep_linked_to"] == "Raul Seixas"
