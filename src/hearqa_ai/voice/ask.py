"""What the music app can ask once the six verbs run out.

`/v1/voice/understand` answers playback: play, pause, next, previous, stop,
favorite. Anything else was, until now, either discarded as overheard speech or
handed to the music search — which is why "what does my contract say?" looked
for those words on YouTube.

This module builds the tool registry for that escalation and runs it through
`shared/gemini_agent`. It re-exports nothing of its own: every tool here is the
SAME object the Bedrock chat path registers, so a capability cannot exist on one
surface and be missing on the other.

WHY THE SIX-VERB FAST PATH STAYS — MEASURED, NOT ASSUMED
========================================================
The plan for this work said to decide by measurement whether the tool loop
supersedes `/v1/voice/understand`. It does not, and LATENCY IS NOT THE REASON.

Timed on the same commands, text-only, median of 3:

    next               fast 1585 ms   loop 1549 ms
    pause              fast 1399 ms   loop 1529 ms
    play Raul Seixas   fast 1865 ms   loop 1601 ms

A first run read 0.7-0.8x in the loop's favour and a second read 0.9-1.1x — the
spread between RUNS is larger than the spread between PATHS, so anyone citing
these numbers to kill either path is reading noise.

The real reason is structural: `/v1/voice/understand` reads AUDIO, and this
endpoint takes TEXT. The escalation exists precisely because that model already
read the utterance once; deleting the fast path would leave nothing that can
hear. See `voice/agent.py` for why a transcript cannot represent what was said.

WHY THE REGISTRY IS BUILT HERE RATHER THAN IMPORTED WHOLE
=========================================================
`chats/router.py` assembles its list inline, inside a 90-line request handler,
mixing surface flags (`iptv_only`, `music_surface`, `has_docs`) with executor
closures that capture `user_sub`. There is no function to call. Extracting that
is worthwhile and is NOT done here — it would mean editing the busiest handler
in the product to ship a new endpoint, and the two would be reviewed together.

So this file states the music-surface registry explicitly, and
`test_voice_ask.py` asserts it stays a SUBSET of what the chat path offers.
That way the duplication is bounded and visible, rather than silent.
"""

from __future__ import annotations

from typing import Any

from hearqa_ai.home.chat_tools import (
    ENQUEUE_MEDIA_TOOL,
    PAUSE_RESUME_TOOL,
    PLAY_GENRE_STATION_TOOL,
    PLAY_MEDIA_TOOL,
    PLAY_NEXT_MEDIA_TOOL,
    RECOMMEND_MEDIA_TOOL,
    RECOMMEND_SIMILAR_TOOL,
    SKIP_TRACK_TOOL,
    WHERE_TO_WATCH_TOOL,
    execute_enqueue_media,
    execute_pause_resume,
    execute_play_genre_station,
    execute_play_media,
    execute_play_next_media,
    execute_recommend_media,
    execute_recommend_similar,
    execute_skip_track,
    execute_where_to_watch,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.gemini_agent import ToolTurn, run_tool_turn
from hearqa_ai.shared.open_app import OPEN_APP_TOOL, execute_open_app

log = get_logger(__name__)

# MUSIC IS MUSIC. IPTV IS IPTV. TWO APPS, TWO EXPERIENCES.
#
# The first version of this list handed the music app `find_vod`, `whats_on_now`
# and `watch_game` — all three return PLAY-READY cards for films, series and
# live channels. That turned the music player into a video player, which is not
# what it was built for and not a product anyone asked for. A `kind: 'movie'`
# envelope is accepted by the shared media type, so nothing would have errored;
# it would simply have started a film in a music app.
#
# The rule instead: the music app answers about music, and for anything else the
# best it can do is SAY where that lives and offer to take you there. The
# handoff already exists in the other direction — the portal's ambient voice
# calls `openMusicApp()` the moment an ask turns out to be music — so this is
# the same pattern, pointed the other way.
#
# `where_to_watch` STAYS, and the distinction is the whole point: it returns
# information and official out-links, never playback. "Where can I watch Dune?"
# is a question a music app may answer; playing Dune is not something it may do.
#
# `favorite_track` is deliberately ABSENT for a different reason. It acts on the
# song already playing and takes no arguments, so a model reaching this endpoint
# — only reached when the ask was NOT a transport verb — has no business calling
# it.
_TOOL_SCHEMAS: list[dict[str, Any]] = [
    PLAY_MEDIA_TOOL,
    RECOMMEND_MEDIA_TOOL,
    RECOMMEND_SIMILAR_TOOL,
    PLAY_GENRE_STATION_TOOL,
    ENQUEUE_MEDIA_TOOL,
    PLAY_NEXT_MEDIA_TOOL,
    SKIP_TRACK_TOOL,
    PAUSE_RESUME_TOOL,
    WHERE_TO_WATCH_TOOL,
    OPEN_APP_TOOL,
]

SYSTEM_PROMPT = """You are Adi, answering one spoken request from a music app.

The user is listening to music and asked something out loud. Answer it, using a
tool when a tool can get the real answer — their documents, where a title
streams, music to play, or the open web.

THIS IS THE MUSIC APP. It plays MUSIC. It cannot play films, series or live TV,
and you must never say it is doing so.

When someone asks for one of those, CALL open_app. Do not merely say "I can
open HearQA TV for you" — an offer made only in words gives the user nothing to
tap, so nothing happens and the answer is worse than useless. The tool call IS
the offer; it puts a button on screen and the user still chooses. "I can't help"
is equally wrong, and so is pretending to play it here.

Anything that CHANGES OVER TIME — news, scores, prices, what is in cinemas — must
come from web_search, never from memory. Say what you found; if a search returns
nothing or is uncertain, say that instead of filling the gap.

TOOLS COMBINE. You may call one, read what it returned, and call another with
what you learned — "play something from the album in my contract" is one search
of their documents followed by one play. Use what the first tool actually
returned; if it found nothing, say so rather than guessing a name to feed the
second, which would play something they never mentioned.

Keep the reply to ONE or TWO short sentences. It may be read aloud across a
room, and a paragraph is unusable there.

If a tool answers the question, say what it found; do not also describe the tool.
If nothing can answer it, say so plainly rather than guessing — a confident wrong
answer played out loud is worse than an honest "I don't know"."""


async def answer_spoken_ask(
    *,
    user_sub: str,
    query: str,
    locale: str = "",
    has_docs: bool = False,
    doc_ids: list[str] | None = None,
) -> ToolTurn:
    """Answer one out-of-vocabulary spoken ask.

    `has_docs` mirrors the chat path's gate: offering a document search to a user
    with no documents invites the model to call it and report nothing found,
    which reads as a broken feature rather than an empty library.
    """
    schemas = list(_TOOL_SCHEMAS)
    executors: dict[str, Any] = {
        "play_media": lambda ri: execute_play_media(user_sub, ri, music_surface=True),
        "recommend_media": lambda ri: execute_recommend_media(user_sub, ri),
        "recommend_similar": lambda ri: execute_recommend_similar(user_sub, ri),
        "play_genre_station": lambda ri: execute_play_genre_station(user_sub, ri),
        "enqueue_media": lambda ri: execute_enqueue_media(user_sub, ri),
        "play_next_media": lambda ri: execute_play_next_media(user_sub, ri),
        "skip_track": lambda ri: execute_skip_track(user_sub, ri),
        "pause_resume": lambda ri: execute_pause_resume(user_sub, ri),
        "where_to_watch": lambda ri: execute_where_to_watch(user_sub, ri),
        "open_app": lambda ri: execute_open_app(ri),
    }

    if has_docs:
        from hearqa_ai.live_ai.tools import (
            SEARCH_USER_DOCS_TOOL,
            execute_search_user_docs,
        )

        schemas.append(SEARCH_USER_DOCS_TOOL)

        async def _docs(ri: dict) -> dict:
            result = await execute_search_user_docs(
                user_id=user_sub, doc_ids=doc_ids or [], raw_input=ri
            )
            # `ToolResult` is a TypedDict on the chat path; the loop only reads
            # content / is_error / action, so pass it through unchanged rather
            # than reshaping and risking a field being dropped.
            return dict(result)

        executors["search_user_docs"] = _docs

    prompt = query if not locale else f"{query}\n\n(Reply in {locale}.)"
    return await run_tool_turn(
        prompt=prompt,
        executors=executors,
        tool_schemas=schemas,
        system_instruction=SYSTEM_PROMPT,
        # THE ASK THAT REACHES HERE IS BY DEFINITION NOT PLAYBACK. "who won the
        # game?", "what's happening in the news" — the questions that made this
        # endpoint necessary are exactly the ones no local tool can answer, so
        # withholding the web would leave the escalation half-built.
        allow_web_search=True,
    )
