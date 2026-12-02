"""Send someone to the app that actually does the thing they asked for.

MUSIC IS MUSIC. THE TV IS THE TV. They are two products with two experiences,
and the fact that both speak to the same assistant does not merge them. A music
app asked for a film should not play the film — the best it can honestly do is
say where that lives and offer to take you there.

This is the handoff, and it already existed in one direction: the portal's
ambient voice calls `openMusicApp()` the moment an ask turns out to be music
(`useAmbientVoice.ts`). This is the same move, available to every surface.

IT ONLY EVER PROPOSES. The tool returns an `action` the client renders as an
offer; nothing navigates on its own. Being moved between apps without asking is
disorienting at the best of times, and on a voice surface — where the user may
not be looking at the screen — a silent jump would lose them entirely.
"""

from __future__ import annotations

import json
from typing import Any

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

OPEN_APP_TOOL_NAME = "open_app"

#: The apps a user can be sent to, and what each is FOR. The description is what
#: the model reads to decide, so it is written as capability boundaries rather
#: than as a list of URLs.
APPS: dict[str, dict[str, str]] = {
    "tv": {
        "url": "https://tv.hearqa.com",
        "search": "https://tv.hearqa.com/search",
        "label": "HearQA TV",
        # ⚠️ ISTO É PROMPT, não comentário: é o que o modelo lê para decidir o
        # destino. Dizia "films and series from the user's own IPTV provider" —
        # essas fontes saíram em 2026-12, e prometer um catálogo que não existe
        # manda o usuário para uma tela vazia.
        "for": "live TV channels, video on the big screen, and the karaoke stage",
    },
    "music": {
        "url": "https://music.hearqa.com",
        "search": "https://music.hearqa.com/search",
        "label": "HearQA Music",
        "for": "songs, artists, albums, radio stations",
    },
    # O alvo `tv_remote` saiu em 2026-12 junto com `/portal/remote/` e o
    # `features/tv/` do site: era o controle da TV pelo telefone. Mantê-lo
    # aqui mandaria quem perguntasse à Alexa para uma página que não existe.
    "adi": {
        "url": "https://hearqa.com/portal/",
        "label": "Adi",
        "for": "documents, memory, projects, and long-form questions",
    },
}

OPEN_APP_TOOL: dict[str, Any] = {
    "name": OPEN_APP_TOOL_NAME,
    "description": (
        "Offer to open a DIFFERENT HearQA app, when what the user asked for "
        "belongs to that app rather than this one. Call this instead of "
        "pretending you cannot help: 'play a movie' or 'put on the news' asked "
        "inside the music app belongs to HearQA TV; a song asked inside the TV "
        "app belongs to HearQA Music. Say briefly what you found and that it "
        "plays over there — the user chooses whether to go. Never claim to be "
        "playing something this app cannot play.\n"
        "Pick 'tv' when they want to WATCH — on the device in front of them "
        "or on their television."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "app": {
                "type": "string",
                "enum": sorted(APPS),
                "description": "Which app can do this: tv, music, adi or karaoke.",
            },
            "reason": {
                "type": "string",
                "description": (
                    "One short phrase naming what the user gets there, in their "
                    "own words where possible — 'to watch Dune', 'for the game'."
                ),
            },
            "query": {
                "type": "string",
                "description": (
                    "The TITLE or thing they asked for, so the other app opens "
                    "straight onto it. ALWAYS pass this when they named "
                    "something specific — 'The Sopranos', 'Flamengo'. Omitting "
                    "it drops them on a home screen to search again by hand, "
                    "which is the whole friction this is meant to remove. Leave "
                    "empty ONLY when they named nothing ('put on a film')."
                ),
            },
        },
        "required": ["app"],
    },
}


async def execute_open_app(raw_input: dict[str, Any]) -> dict[str, Any]:
    """Propose a handoff. Returns the standard executor envelope.

    The `action` is an OFFER, not a navigation: `type: "open_app"` tells the
    client to show "Open HearQA TV?" and wait. See this module's docstring for
    why nothing here may navigate on its own.
    """
    app = str(raw_input.get("app") or "").strip().lower()
    target = APPS.get(app)
    if target is None:
        # A model naming an app we do not have is a registry mismatch. Report it
        # so the turn can recover, rather than sending someone nowhere.
        return {
            "content": f"There is no HearQA app called {app!r}.",
            "is_error": True,
        }

    query = str(raw_input.get("query") or "").strip()
    reason = str(raw_input.get("reason") or "").strip()

    # THE DEEP LINK IS A SEARCH, NOT A PLAY. Landing on a search for the title
    # lets the user see what was found and pick; landing on autoplay would be
    # the same "started something I did not choose" the offer exists to avoid.
    #
    # ONLY WHERE THE TARGET ACTUALLY READS IT. `hearqa-tv` and `hearqa-music`
    # both parse `/search?q=` (verified in their routers); the portal and
    # karaoke do not, and appending it there would produce a link that silently
    # drops the query — the user lands on a home screen wondering what happened.
    url = target["url"]
    if query and target.get("search"):
        from urllib.parse import quote

        url = f"{target['search']}?q={quote(query)}"

    log.info("open_app_offer", app=app, has_query=bool(query))
    return {
        # A TOOL RESULT IS A FACT, NOT AN INSTRUCTION. This used to read
        # "HearQA TV handles ... Offer to open it", and the model read that
        # BACK TO THE USER verbatim — including the word "Offer", and in
        # English inside an otherwise-Portuguese reply. Anything phrased as a
        # directive to the model is liable to be spoken as one. State the fact;
        # the button is already attached as an action, so the model only has to
        # say what it found.
        #
        # AND NOTHING ABOUT THE BUTTON. A `note` field reading "a button is
        # already on screen" was read aloud too — narrating the interface
        # instead of answering. The user can see the button; describing it is
        # noise, and on a voice surface it is noise nobody can even look at.
        "content": json.dumps(
            {
                "app": target["label"],
                "handles": target["for"],
                "deep_linked_to": query or None,
            },
            ensure_ascii=False,
        ),
        "is_error": False,
        "action": {
            "type": "open_app",
            "app": app,
            "label": target["label"],
            "url": url,
            "reason": reason,
        },
    }
