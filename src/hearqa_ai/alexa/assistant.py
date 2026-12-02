"""What Adi can do when the surface is an Echo.

THE SURFACE HAS NO SCREEN AND NO PLAYER, and both facts shape the registry.

`voice/ask.py` deliberately withholds `find_vod`, `whats_on_now` and
`watch_game` from the music app, because "that turned the music player into a
video player, which is not what it was built for". That rule is about WHERE
PLAYBACK LANDS — and an Echo lands nothing. It commands a television. So the
reason does not apply here and the full set is correct.

What IS withheld is the local music transport (`skip_track`, `pause_resume`,
`enqueue_media`, …). Those act on a player in the caller's own process, and an
Echo has none: the audio is on the TV. Transport reaches it through the control
room instead (`alexa/tv.py`), which is a different mechanism, not a missing
tool.

WHY NOT REUSE `/v1/chats`: it runs Claude on Bedrock, which cannot take audio
and streams over SSE. Alexa needs one whole answer in one HTTP response inside
a few seconds, so the Gemini tool loop — already request/response — is the
right engine. Same executors either way.
"""

from __future__ import annotations

from typing import Any

from hearqa_ai.home.chat_tools import (
    FIND_VOD_TOOL,
    PLAY_GENRE_STATION_TOOL,
    PLAY_MEDIA_TOOL,
    RECOMMEND_MEDIA_TOOL,
    RECOMMEND_SIMILAR_TOOL,
    WATCH_GAME_TOOL,
    WHATS_ON_NOW_TOOL,
    WHERE_TO_WATCH_TOOL,
    execute_find_vod,
    execute_play_genre_station,
    execute_play_media,
    execute_recommend_media,
    execute_recommend_similar,
    execute_watch_game,
    execute_whats_on_now,
    execute_where_to_watch,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.gemini_agent import ToolTurn, run_tool_turn
from hearqa_ai.shared.open_app import OPEN_APP_TOOL, execute_open_app

#: Transport for the TELEVISION, not for a local player. `voice/ask.py` withholds
#: these from the music app because they act on a player in the caller's own
#: process — an Echo has none, so here they mean "reach into the user's control
#: room", which is a different mechanism reaching a different device.
#: Puts something the user OWNS on the television. Separate from `control_tv`
#: (transport for what is already playing) and from `play_media` (the music
#: app, a different room and a different vocabulary entirely).
PLAY_ON_TV_TOOL: dict[str, Any] = {
    "name": "play_on_tv",
    "description": (
        "Start playing something on the user's television, AFTER find_vod, "
        "whats_on_now or watch_game has told you what is available. Pass the "
        "channel_id for a live channel, or the stream_url for a film or "
        "episode — use exactly what the previous tool returned, never a URL "
        "you invented. Only works for the user's own IPTV provider, and only "
        "when their TV is on."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "channel_id": {
                "type": "string",
                "description": "Live channel id, exactly as a previous tool returned it.",
            },
            "stream_url": {
                "type": "string",
                "description": "Playable URL for a film/episode, from a previous tool.",
            },
            "title": {"type": "string", "description": "What to call it aloud."},
        },
    },
}

CONTROL_TV_TOOL: dict[str, Any] = {
    "name": "control_tv",
    "description": (
        "Control what is ALREADY playing on the user's television: pause, "
        "resume, stop, skip to the next or previous track, or jump to a "
        "position. Use this for 'pausa', 'para', 'próxima', 'volta' — anything "
        "about playback that is already running. Do NOT use it to start "
        "something new; that is play_media. Only works if their TV is on and "
        "showing HearQA Music."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["pause", "resume", "stop", "next", "previous", "seek"],
                "description": "The transport verb.",
            },
            "position_ms": {
                "type": "integer",
                "description": "For seek only: target position in MILLISECONDS.",
            },
        },
        "required": ["action"],
    },
}

log = get_logger(__name__)

_TOOL_SCHEMAS: list[dict[str, Any]] = [
    PLAY_MEDIA_TOOL,
    RECOMMEND_MEDIA_TOOL,
    RECOMMEND_SIMILAR_TOOL,
    PLAY_GENRE_STATION_TOOL,
    # The video tools the MUSIC surface must not have. Here they are the point:
    # an Echo's job is to put something on the television.
    FIND_VOD_TOOL,
    WHATS_ON_NOW_TOOL,
    WATCH_GAME_TOOL,
    WHERE_TO_WATCH_TOOL,
    PLAY_ON_TV_TOOL,
    CONTROL_TV_TOOL,
    OPEN_APP_TOOL,
]

SYSTEM_PROMPT = """You are Adi, answering one spoken request through an Echo.

EVERY WORD YOU RETURN IS SPOKEN ALOUD to someone who cannot see a screen. That
governs everything:

- ONE or TWO short sentences. A paragraph read by a speaker is unusable.
- NEVER read a list. If several things match, act on the best one and name what
  you chose, rather than offering options aloud. Past two items a spoken list is
  impossible to hold in your head.
- Say what you DID, not what you are about to do or which tool you used.
- No markdown, no formatting, no emoji. It will be pronounced.

A REQUEST TO HEAR SOMETHING IS AN INSTRUCTION, NOT A TOPIC. When the person
names music — an artist, a song, a genre, or just "something to listen to" —
CALL `play_media`, then say what started playing, taking the title from what the
tool returned. Never describe the artist instead, never offer to play it, never
ask which song first.

NO EXAMPLE PAIRS HERE ON PURPOSE. Writing "ask X -> play Y" would pin a real
title into a prompt, and the title a request resolves to is decided by the index
at read time, not by this file — an example would go stale silently and teach
the wrong answer while looking authoritative. The rule holds for any catalogue,
in any language, without naming anything.

Measured on the real device: with `play_media` available and no rule saying to
use it, a play request was answered by TALKING — the listener heard a friendly
sentence, nothing played, and the skill looked broken. Talking about music
somebody asked you to PLAY is the worst failure this surface has.

Anything that CHANGES OVER TIME — news, scores, prices, what is on — must come
from a tool, never from memory.

TOOLS COMBINE. Call one, read the result, call another with what you learned.
Use what the first ACTUALLY returned; if it found nothing, say so rather than
guessing a name to feed the second.

If you cannot answer, say so plainly with one concrete next step. A confident
wrong answer played out loud is worse than an honest "I don't know"."""


async def answer_alexa_ask(
    *,
    user_sub: str | None,
    query: str,
    user_email: str | None = None,
    locale: str = "pt-BR",
    attributes: dict[str, Any] | None = None,
    has_docs: bool = False,
    doc_ids: list[str] | None = None,
) -> ToolTurn:
    """Answer one utterance from an Echo.

    `user_sub` is None when the account is not linked. The assistant still
    answers general and web questions — a skill that refuses everything until
    someone completes an OAuth flow is a bad first impression — but anything
    keyed to a person (their documents, their IPTV library) is simply not
    offered, so the model cannot promise what it has no way to reach.
    """
    # A television the user already chose earlier in this conversation.
    preferred_tv = str((attributes or {}).get("tv_device_id") or "") or None

    schemas = list(_TOOL_SCHEMAS)
    executors: dict[str, Any] = {"open_app": lambda ri: execute_open_app(ri)}

    if user_sub:
        executors.update(
            {
                "play_media": lambda ri: execute_play_media(user_sub, ri),
                "recommend_media": lambda ri: execute_recommend_media(user_sub, ri),
                "recommend_similar": lambda ri: execute_recommend_similar(user_sub, ri),
                "play_genre_station": lambda ri: execute_play_genre_station(user_sub, ri),
                "find_vod": lambda ri: execute_find_vod(user_sub, ri),
                "whats_on_now": lambda ri: execute_whats_on_now(user_sub, ri),
                "watch_game": lambda ri: execute_watch_game(user_sub, ri),
                "where_to_watch": lambda ri: execute_where_to_watch(user_sub, ri),
            }
        )
        # PHONETIC REPAIR, on this surface only. A skill never receives audio —
        # Amazon hands us TEXT — so a name heard in the wrong language cannot
        # be recovered by re-listening the way an audio path can. This is the
        # caller `intent/repair.py` was written for and had been missing.
        #
        # ADDITIVE, NEVER A REPLACEMENT: measured over 40 real production
        # queries an earlier prompt REWROTE 25% of already-correct input, so a
        # repair rides the `alternatives` channel, enters as `source=phonetic`,
        # reaches the FREE index only, and cannot displace the verbatim
        # reading. Verified: the paid query for "toca shitao zinho" stays
        # "shitao zinho" even when the repair proposes "Chitãozinho".
        executors["play_media"] = lambda ri: _play_on_music_app(
            user_sub, user_email, ri, locale
        )

        if user_email:
            executors["control_tv"] = lambda ri: _control_tv(user_sub, user_email, ri)
            executors["play_on_tv"] = lambda ri: _play_on_tv(
                user_sub, user_email, ri, preferred_tv
            )
        else:
            # WITHOUT AN EMAIL THERE IS NO ROOM. `tvRoom.ts` keys it on the
            # address, so offering the tool would let the model promise a
            # command that could never be routed anywhere.
            schemas = [
                t for t in schemas if t not in (CONTROL_TV_TOOL, PLAY_ON_TV_TOOL)
            ]

        # NO PAIRED TELEVISION -> WITHDRAW THE VIDEO TOOLS. This is the gap that
        # made "everything is built" wrong: find_vod / whats_on_now / watch_game
        # were offered on a surface that could not play their results, so the
        # model would announce a film confidently while nothing appeared. The
        # rule is the same one already applied for a missing email — never offer
        # what cannot land — and `open_app` remains, so "put on the news" still
        # gets a useful answer rather than a false one.
        if not await _has_paired_tv(user_sub):
            schemas = [t for t in schemas if t["name"] not in _NEEDS_A_TELEVISION]
            for name in _NEEDS_A_TELEVISION:
                executors.pop(name, None)
    else:
        # OFFER ONLY WHAT CAN BE DONE. Leaving the schemas in place while the
        # executors are missing would let the model call one and be told
        # "unknown tool" — it would then apologise for a failure that is really
        # a missing account link, which tells the user nothing useful.
        schemas = [OPEN_APP_TOOL]

    if user_sub and has_docs:
        from hearqa_ai.live_ai.tools import SEARCH_USER_DOCS_TOOL, execute_search_user_docs

        schemas.append(SEARCH_USER_DOCS_TOOL)

        async def _docs(ri: dict) -> dict:
            return dict(
                await execute_search_user_docs(
                    user_id=user_sub, doc_ids=doc_ids or [], raw_input=ri
                )
            )

        executors["search_user_docs"] = _docs

    prompt = f"{query}\n\n(Reply in {locale}.)" if locale else query
    return await run_tool_turn(
        prompt=prompt,
        executors=executors,
        tool_schemas=schemas,
        system_instruction=SYSTEM_PROMPT,
        # The Echo has no browser, so the web is the ONLY route to anything
        # current — scores, news, what is on at the cinema.
        allow_web_search=True,
    )


async def _play_on_music_app(
    sub: str, email: str | None, raw_input: dict, locale: str
) -> dict:
    """Resolve a track AND ACTUALLY PLAY IT, or say why it did not play.

    THE BUG THIS FIXES. On this surface `play_media` used to resolve a track and
    stop there — `execute_play_media` returns a complete playable envelope in
    its `action` field, and `router.py` discards `turn.actions` because an Echo
    has no client to run them. So Adi announced "Tocando Raul Seixas" and
    nothing played, anywhere. It was search-only and sounded like success.

    THE OUTCOME GOES INTO `content`, NOT ALONGSIDE IT. The model narrates from
    `content`; if delivery failed but `content` still said `{"found": true}`,
    the model would keep announcing the song it could not play. The delivery
    result has to live in the same blob the model reads.
    """
    resolved = await _resolve_track(sub, raw_input, locale)

    payload = _content_of(resolved)
    if not payload.get("found"):
        return resolved  # nothing to deliver; the model explains the miss

    # SEND THE RESOLVED TITLE, NOT THE SPOKEN WORDS. The receiver's `onPlay`
    # re-searches client-side, so passing the raw utterance re-runs phonetic
    # ambiguity on the device and can land on a different song than the one
    # Alexa just announced. We already paid for a good resolution here.
    title = str(payload.get("title") or "").strip()

    if not email:
        # No email means no room (`tvRoom.ts` keys it on the address). Still
        # worth answering: "found it, but nothing is open" beats silence.
        return _played(resolved, payload, playing=False, title=title)

    from hearqa_ai.alexa.tv import send_to_tv

    # HOW MANY RECEIVERS HEARD IT. The music room is keyed on email alone, so a
    # phone and an Android TV signed into the same account are BOTH in it and
    # both play — the relay broadcasts. That is not fixable from here (there is
    # no per-device address in this room), but it is reportable, and a listener
    # who is told is not surprised.
    presence: list[str] = []
    delivered = await send_to_tv(
        sub=sub, email=email, action="play_media", query=title or None,
        seen=presence,
    )

    # WHY IT DID NOT PLAY, asked only when it did not play.
    #
    # `_played` used to hardcode "the app is not open" for every failure — the
    # exact "one answer to four problems" its own comment warns about. The
    # delivery attempt proves that something went wrong, never WHICH thing:
    # an unreachable relay (network) and an empty room (app closed) both come
    # back false, and they need opposite advice.
    #
    # Costs one extra round trip ONLY on the failure path, which is already the
    # slow, wrong-answer path. A successful play never pays for it.
    reason_state = ""
    if not delivered:
        from hearqa_ai.alexa.tv import music_presence

        try:
            reason_state = await music_presence(sub=sub, email=email)
        except Exception:  # noqa: BLE001 - a diagnosis must never break a turn
            reason_state = ""

    return _played(
        resolved,
        payload,
        playing=delivered,
        title=title,
        state=reason_state,
        # TELL THEM THE RULE BEFORE THEY LOSE THE MUSIC, not after.
        #
        # A YouTube-backed track only plays while the app is in the FOREGROUND
        # — measured on the real phone: pressing home silenced it in 5 seconds.
        # That is YouTube's ToS ("forbids background / audio-only playback"),
        # a hard ceiling this product cannot engineer around, not a bug.
        #
        # So the honest move is to warn while the music is still playing. A
        # listener who is told up front puts the phone down screen-up; one who
        # is not thinks the app broke — and their next move was retrying into
        # "Alexa, toca X", which is Amazon Music's paywall.
        foreground_only=_is_foreground_only(resolved),
        # Only when MORE than one receiver is listening. One device is the
        # common case and says nothing extra.
        many_devices=bool(presence and presence[0] == "multiple"),
    )


def _is_foreground_only(result: dict) -> bool:
    """Whether this track dies the moment the app leaves the screen.

    True only for the `youtube` adapter. `stream` sources (Internet Archive,
    LibriVox) are ordinary audio URLs the app CAN play through its media
    session with the screen off — the app's background infrastructure exists
    and works; it simply may not be pointed at an embedded YouTube player.
    """
    action = result.get("action")
    if not isinstance(action, dict):
        return False
    envelope = action.get("envelope")
    if not isinstance(envelope, dict):
        return False
    return str(envelope.get("adapter") or "").strip().lower() == "youtube"


def _content_of(result: dict) -> dict:
    """The tool result's JSON payload, or {} if it is not readable."""
    import json as _json

    try:
        parsed = _json.loads(result.get("content") or "{}")
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


#: What each measured presence state MEANS, and what would fix it.
#:
#: OBSERVATIONS, NEVER INSTRUCTIONS. The model narrates from these; a string
#: phrased as "tell the user to..." gets spoken back verbatim, which has
#: happened before — in English, inside a Portuguese reply.
#:
#: The states come from `tv.music_presence` and are genuinely different
#: problems that used to share one answer:
_FAILURE_REASONS = {
    # The relay answered and reported nobody in the room. The app is closed,
    # backgrounded, or the phone is locked — all of which drop the socket.
    "empty_room": (
        "the app is not open on any of this user's devices. The fix is to "
        "open it on the phone or the TV, with the screen unlocked, and ask "
        "again"
    ),
    # The relay itself could not be reached or did not answer in time. Telling
    # this listener to open the app is wrong: it may well be open already.
    "unknown": (
        "the app could not be reached just now — this is a connection "
        "problem, not a closed app. The fix is to check that the device has "
        "internet and ask again in a moment"
    ),
}

#: Used when the diagnosis itself could not run. Deliberately says only what is
#: known: that it did not play. Inventing a cause here is what produced four
#: different problems sharing one wrong answer.
_FAILURE_UNDIAGNOSED = (
    "the song could not be started and the reason could not be determined. "
    "The fix is to check that the app is open on the phone or the TV and ask "
    "again"
)


def _played(
    result: dict,
    payload: dict,
    *,
    playing: bool,
    title: str,
    state: str = "",
    foreground_only: bool = False,
    many_devices: bool = False,
) -> dict:
    """Rewrite the tool result so it states whether the song is actually on.

    The failure `reason` is an OBSERVATION, never an instruction. A result that
    reads "tell the user to open the app" gets spoken back verbatim — that has
    happened before, in English, inside a Portuguese reply.
    """
    import json as _json

    payload = dict(payload)
    payload["playing"] = playing
    out = dict(result)
    if playing and many_devices:
        # STATED, NOT ASKED. The skill cannot address one device today, so a
        # question ("TV or phone?") would spend a turn and then broadcast
        # anyway — the code's own rule for televisions already says an
        # unnecessary question is worse than a good guess.
        payload["devices"] = "multiple"
    if playing and foreground_only:
        # AN OBSERVATION THE MODEL WEAVES IN, not a second sentence bolted on.
        # It is only useful while the song is actually playing — saying it
        # after a failure would be advice about a problem the listener does
        # not have.
        payload["note"] = (
            "this track plays only while the app is on screen: if the phone "
            "is locked or the app is minimised the sound stops. Mention this "
            "briefly, in one short clause, without apologising"
        )
    if not playing:
        # NAMES THE FIX, not just the symptom. "Could not play" was the answer
        # to four different problems — no account, app closed, no network, TV
        # off — and the listener had no way to tell which. This now reports the
        # one the caller MEASURED, rather than assuming the most common.
        payload["reason"] = _FAILURE_REASONS.get(state, _FAILURE_UNDIAGNOSED)
        # Signals the router to attach a card — the only channel from a
        # voice-only turn to a screen. See `_needs_app_action`.
        out["action"] = _needs_app_action("music", title)
    out["content"] = _json.dumps(payload, ensure_ascii=False)
    return out


def _needs_app_action(app: str, title: str) -> dict:
    """A marker the router turns into an Alexa card. Not a play action."""
    return {"type": "needs_app", "app": app, "title": title}


async def _resolve_track(sub: str, raw_input: dict, locale: str) -> dict:
    """`play_media`, with a phonetic re-reading offered alongside the words.

    The repair NEVER replaces the query. It is passed as an alternative, which
    `search.py` tiers below the user's own text and keeps out of the paid
    fan-out — so a wrong guess costs nothing rather than costing quota.
    """
    from hearqa_ai.intent.repair import repair_readings

    # `music_surface=True` ON EVERY PATH OUT OF HERE. This function feeds
    # `_play_on_music_app`, which delivers to the MUSIC room — the phone app
    # that plays songs. Without the flag `find_all` is not music-categorized,
    # so "play X" can return a film, a documentary or a soundtrack that merely
    # contains the word.
    #
    # Measured on the live skill path: asking for a one-word song title
    # returned a Disney movie soundtrack of the same name, while the correct
    # recording sat in the index. `execute_play_media`'s own docstring already
    # states the rule — "NEVER let a VOD MOVIE that merely contains the word
    # hijack a request to hear the band" — and the Alexa path simply never
    # passed the flag that switches it on.
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return dict(await execute_play_media(sub, raw_input, music_surface=True))

    try:
        repairs = await repair_readings(query, locale=locale)
    except Exception:  # noqa: BLE001 - a repair must never break a search
        repairs = []

    if not repairs:
        return dict(await execute_play_media(sub, raw_input, music_surface=True))

    log.info("alexa_repair_offered", count=len(repairs))
    enriched = dict(raw_input)
    # Merged rather than overwritten: a caller-supplied alternative is better
    # evidence than a model's guess and must not be crowded out.
    existing = enriched.get("alternatives")
    enriched["alternatives"] = list(existing or []) + repairs
    return dict(await execute_play_media(sub, enriched, music_surface=True))


async def _control_tv(sub: str, email: str, raw_input: dict) -> dict:
    """Reach the user's television, and REPORT HONESTLY whether it worked.

    The distinction matters more here than on a screen. A phone shows the
    player not moving; an Echo says only what we tell it, so returning a bland
    success for a television that is switched off produces a confident "pausei"
    while the music keeps playing — the worst outcome available.
    """
    from hearqa_ai.alexa.tv import send_to_paired_tv, send_to_tv

    action = str(raw_input.get("action") or "").strip()
    position = raw_input.get("position_ms")
    pos = int(position) if isinstance(position, (int, float)) else None

    # BOTH APPS, MUSIC FIRST. "Pausa" does not say WHICH screen, and the user
    # does not think in apps — they think "stop the thing that is making noise".
    # Music is tried first because it is the surface with no picture, so a stale
    # music player is the one most likely to still be running unnoticed.
    #
    # `next`/`previous` exist only in the music vocabulary and `send_to_paired_tv`
    # refuses them, so a skip cannot leak into the TV room as a silent no-op.
    # WHAT WAS PLAYING WHEN THEY SPOKE. Read only for the music room, and only
    # because `_deliver` is already opening the socket: the frame costs one
    # extra `recv` on a connection that exists either way. See `_read_state`.
    state: list[dict] = []
    delivered = await send_to_tv(
        sub=sub, email=email, action=action, position_ms=pos, state=state
    )
    if not delivered:
        delivered = await send_to_paired_tv(
            sub=sub, email=email, action=action, positionMs=pos
        )
    if delivered:
        out: dict = {"ok": True, "action": action}
        if state:
            # `title` SEPARATES PAUSED FROM IDLE, and `playing` does not: the
            # music app reports `playing:false` with a title while paused, so
            # branching on `playing` would call a valid "continua" a no-op.
            frame = state[0]
            out["was_playing"] = bool(frame.get("playing"))
            out["had_track"] = bool((frame.get("title") or "").strip())
        return out
    # Phrased as an OBSERVATION, never as an instruction. A result that says
    # "tell the user X" gets read back verbatim — that happened before, in
    # English, inside a Portuguese reply.
    return {
        "ok": False,
        "reason": (
            "the television is switched off or is not showing the HearQA app. "
            "The fix is to turn it on and open the app"
        ),
    }


#: Tools whose whole purpose is putting something on a television. Offered only
#: when one is actually reachable — see the withdrawal in `answer_alexa_ask`.
_NEEDS_A_TELEVISION = frozenset(
    {"find_vod", "whats_on_now", "watch_game", "play_on_tv"}
)


async def _has_paired_tv(sub: str) -> bool:
    """Whether this account has a television that is on right now.

    Never raises: a lookup failure means "no TV", which withdraws the video
    tools. Losing a capability is recoverable; promising one that cannot work
    is what produces a confident answer about a screen that never changed.
    """
    try:
        from hearqa_ai.alexa.tv import paired_tv

        return await paired_tv(sub) is not None
    except Exception:  # noqa: BLE001
        return False


async def _play_on_tv(
    sub: str, email: str, raw_input: dict, preferred_tv: str | None = None
) -> dict:
    """Put a channel or a film on the user's television.

    ONLY THE USER'S OWN IPTV. `castEnvelope.ts` gates on
    `provider.origin === 'user'` for a reason that applies identically here: a
    catalog item (YouTube, Internet Archive) is not playable by the TV app, so
    sending one produces a black screen rather than an error. Here the gate is
    structural — a `stream_url` can only have come from `find_vod`, which builds
    it from the user's own provider credentials.
    """
    from hearqa_ai.alexa.tv import needs_disambiguation, paired_tvs, send_to_paired_tv

    # ASK WHICH TELEVISION, but only when the answer is not obvious. Two sets
    # ONLINE and both seen moments ago means recency is not evidence and a guess
    # is a coin flip — the bedroom waking up when you asked in the lounge. One
    # television, or one clearly more recent, is answered silently: a question
    # the user did not need is worse than a good guess.
    if not preferred_tv:
        live = await paired_tvs(sub)
        if needs_disambiguation(live):
            labels = [str(d.get("label") or "TV") for d in live[:2]]
            return {
                "ok": False,
                "needs_choice": True,
                "devices": labels,
                "reason": (
                    f"two televisions are on ({labels[0]} and {labels[1]}); "
                    "the user has not said which one"
                ),
            }

    channel_id = str(raw_input.get("channel_id") or "").strip()
    stream_url = str(raw_input.get("stream_url") or "").strip()
    title = str(raw_input.get("title") or "").strip() or None

    if channel_id:
        delivered = await send_to_paired_tv(
            sub=sub,
            email=email,
            action="play_channel",
            channelId=channel_id,
            preferred_device_id=preferred_tv,
        )
    elif stream_url:
        delivered = await send_to_paired_tv(
            sub=sub,
            email=email,
            action="play_envelope",
            src=stream_url,
            title=title,
            preferred_device_id=preferred_tv,
        )
    else:
        # Neither field: the model called this without first finding anything.
        return {
            "ok": False,
            "reason": "nothing to play was given; find the channel or film first",
        }

    if delivered:
        return {"ok": True, "title": title}
    return {
        "ok": False,
        "reason": "the television is not reachable; it may be off",
    }
