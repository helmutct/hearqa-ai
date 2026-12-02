"""POST /v1/alexa — the Echo's front door.

ONE ENDPOINT, NOT A FAMILY. Alexa posts every interaction to the same URL and
distinguishes them by `request.type`, so there is nothing to route on the path.

THE SHAPE OF AN ALEXA REPLY IS SPOKEN, and two fields carry the whole
interaction design:

  outputSpeech      what is said. One or two sentences, because it is heard.
  shouldEndSession  FALSE keeps the microphone open, so a follow-up needs no
                    invocation name. Since Amazon gives no way to remove the
                    invocation name from a custom skill (the Name-free
                    Interaction toolkit requires an already-published,
                    already-popular skill AND Alexa Smart Properties), holding
                    the session open is the ONLY lever we have on "do I have to
                    say it again". It is the difference between saying "adi
                    casa" once per conversation and once per sentence.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from hearqa_ai.alexa.assistant import answer_alexa_ask
from hearqa_ai.alexa.memory import FAMILIAR_AFTER, NAGGED_ENOUGH_AFTER
from hearqa_ai.config import get_settings
from hearqa_ai.alexa.verify import AlexaVerificationError, verify_alexa_request
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

router = APIRouter(prefix="/v1/alexa", tags=["alexa"])

#: Alexa gives a skill ~8 seconds before it gives up and says the skill is not
#: responding. Answering LATE is worse than answering briefly: the user hears an
#: error and our work is discarded anyway. 6.5s leaves room for the response to
#: travel back.
ANSWER_BUDGET_S = 6.5

#: A search run inside the unlinked path. Small on purpose: it is a bonus on a
#: reply that must land regardless, so a slow provider degrades to "procurei X"
#: rather than costing the whole turn.
_SEARCH_BUDGET_S = 3.0

#: How long a device diagnosis may take. It runs on the failure path only, so
#: it must be quick enough to leave room for the spoken reply.
_DIAGNOSE_BUDGET_S = 2.0

#: Turning an access token into an email address. One extra hop on the linked
#: path, so it must be small — losing it costs the room, not the turn.
_USERINFO_TIMEOUT_S = 2.0

#: Spoken, so they are written to be heard rather than read.
#:
#: THE GREETING LEADS WITH A COMMAND, NOT A QUESTION. It used to ask "o que
#: você quer saber?" — which invites a QUESTION, so a listener who wanted music
#: never learned they could simply say "toca Metallica" and asked Alexa
#: instead. "Alexa, toca X" is Amazon's reserved phrase: it routes to the
#: default music provider and NEVER reaches this skill, so that one wrong hint
#: sent the whole household to an Amazon Music paywall.
#:
#: IT ALSO TEACHES THE ONE RULE THAT MAKES THE SKILL USABLE — do not say the
#: wake word again. Amazon gives a custom skill no way to own "Alexa, toca X",
#: so speaking into the OPEN session is the only fluent path that exists, and
#: the launch turn is the one moment a listener is guaranteed to be listening.
_GREETING = (
    "Oi! Pode pedir, por exemplo: toca Metallica. "
    "E não precisa falar Alexa de novo — é só falar comigo."
)
_HELP = (
    "Fale sem repetir Alexa. Pode pedir uma música, perguntar qualquer coisa, "
    "ou pedir para ver algo na TV."
)

#: The launch turn when nothing is connected. Never opens with a cheerful
#: prompt the skill cannot honour.
#: NEVER SAYS "HearQA" ALOUD. The pt-BR voice reads it as one word — a
#: listener heard "sua conta iraca", which maps to nothing they can see, so the
#: single instruction in the sentence was unusable. The skill's own spoken name
#: is "adi casa", and that is what a listener will recognise on their screen.
#:
#: It also POINTS AT THE CARD, because a tappable button is the real fix and it
#: is already attached to this reply — telling somebody to navigate a menu by
#: voice is worse guidance than "tap the message I just sent you".
#: OPENING A SKILL IS NOT ASKING FOR MUSIC. This used to answer "abre adi
#: casa" by announcing that it could not play music — a limitation the listener
#: had not asked about, in the first sentence they ever heard. It also promised
#: a card: the founder checked the Alexa app twice and nothing had arrived, so
#: the one instruction sent them looking for something that was not there.
#:
#: NEVER PROMISE THE CARD. Amazon renders it only under conditions we cannot
#: observe from here, and a promise the user can disprove in five seconds costs
#: more trust than saying nothing. The card is still attached — if it shows up,
#: it is a bonus; the spoken words stand on their own.
#:
#: So this greets, and OFFERS WHAT WORKS. Questions need no account at all.
_GREETING_UNLINKED = (
    "Oi! Pode me perguntar qualquer coisa: notícias, resultados, o que quiser. "
    "Para eu tocar música também, é só conectar sua conta no aplicativo Alexa."
)
_FALLBACK = "Não entendi. Pode repetir?"
#: NAMES WHAT IS BLOCKED AND WHERE TO FIX IT. The old wording — "para eu usar
#: suas coisas" — said neither, so someone who had just asked for a song heard
#: an abstraction about "your things" and no reason to act on it.
_LINK_PROMPT = (
    "Para eu tocar música, conecte sua conta no aplicativo Alexa, "
    "em Skills, adi casa."
)
_TOO_SLOW = "Isso está demorando. Tenta de novo?"

#: A play request that resolved but could not be delivered. NAMES THE FIX and
#: never claims the music started — the failure this exists to prevent is
#: exactly a confident "tocando" over silence.
_PLAY_NOT_OPEN = (
    "Achei, mas o aplicativo não está aberto. "
    "Abre o adi casa no celular e pede de novo."
)

#: The delivery itself broke. Deliberately vaguer than the one above, because
#: guessing a cause we did not measure is how one wrong sentence answered four
#: different problems.
_PLAY_UNREACHABLE = "Não consegui falar com o aplicativo agora. Tenta de novo?"

#: Transport that could not land. SHORTER than the play-time equivalent on
#: purpose: somebody saying "pausa" is mid-listening and already knows what the
#: app is — they do not need to be told what to open, only that it is not there.
_CONTROL_NOT_OPEN = "O aplicativo não está aberto. Abre e tenta de novo."

#: When Alexa matched no intent at all. TEACHES BY EXAMPLE, because the most
#: likely utterance here is a bare name — somebody said "metallica" and no
#: sample can match a bare noun, since a single-slot `AMAZON.SearchQuery`
#: pattern needs a carrier phrase.
#:
#: A plain "não entendi" leaves that person with no idea what to change, and
#: the measured consequence of a dead end on this skill is a retry into
#: "Alexa, toca X" — Amazon's reserved phrase, which lands on a paywall.
#: Showing the working phrasing costs one extra clause and fixes the next turn.
_DIDNT_CATCH = (
    "Não peguei. Diz assim: toca Metallica. "
    "Ou me pergunta qualquer coisa."
)

#: Help for someone who cannot play anything. SAYS WHAT STILL WORKS FIRST,
#: because it is a lot — an unlinked listener still gets real answers, news,
#: scores and facts through web search. Leading with the broken half would
#: make a working assistant sound useless.
#: The greeting ladder, LINKED. Measured before it existed: 19 words / 7.6s on
#: every single launch, and 12 launches in 14 days from one account — 91
#: seconds of a lesson learned by the second time, against sessions that live
#: about 40 seconds.
#:
#: The example comes FIRST on the first launch, because people repeat what they
#: just heard far more readily than they follow a described rule.
_GREETING_FIRST = "Oi! Diz assim: toca Metallica. E não precisa falar Alexa de novo."
_GREETING_LEARNING = "Oi! Pode pedir. Não precisa falar Alexa de novo."
_GREETING_FAMILIAR = "Oi!"

#: Same ladder without an account. The link prompt cannot vanish immediately —
#: it is the blocker — but after enough launches it stops being spoken and
#: survives only on the card. Somebody who has opened the skill five times
#: without connecting has decided.
_GREETING_UNLINKED_FIRST = (
    "Oi! Pode me perguntar qualquer coisa. "
    "Para tocar música, conecte sua conta no aplicativo Alexa."
)
_GREETING_UNLINKED_AGAIN = "Oi! Conecte sua conta no app Alexa pra tocar música."


def _greeting_for(launches: int) -> str:
    """What to say on launch, given how often this listener has been here.

    THE REPROMPT IS WHAT MAKES "Oi!" SAFE. It stays `_HELP` at every tier, so a
    listener who freezes still gets told what to say — it costs nothing unless
    they go silent, which is exactly when it is wanted.
    """
    if launches <= 0:
        return _GREETING_FIRST
    if launches <= FAMILIAR_AFTER:
        return _GREETING_LEARNING
    return _GREETING_FAMILIAR


def _greeting_unlinked_for(launches: int) -> str:
    if launches <= 0:
        return _GREETING_UNLINKED_FIRST
    if launches <= NAGGED_ENOUGH_AFTER:
        return _GREETING_UNLINKED_AGAIN
    # Stop asking. The card still carries the link, so nothing is lost except
    # the nagging.
    return _GREETING_FAMILIAR


_HELP_UNLINKED = (
    "Eu respondo qualquer pergunta: notícias, resultados, o que você quiser "
    "saber. Para tocar música, conecte sua conta no aplicativo Alexa."
)

#: Words that mean "make a sound". Lifted from the PlayAdi / ControlAdi samples
#: in `alexa-skill/interaction-model.pt-BR.json` so the endpoint and the
#: interaction model cannot disagree about what a playback ask looks like; a
#: test asserts they stay in step.
#: The intents the interaction model files under "make a sound". THE NAME IS
#: THE RELIABLE SIGNAL, and the verb list below is only a fallback.
#:
#: A sample reads `"toca {query}"`, so the VERB IS OUTSIDE THE SLOT and Alexa
#: hands us just "zombie". Measured on the live skill: the founder said "toca
#: zombie", the log recorded `chars: 6`, and every verb test failed on a word
#: Alexa had already stripped — so a plain play request was routed to the
#: general assistant, which spent the entire 6.5s budget and answered "isso
#: está demorando".
#:
#: Asserted against `alexa-skill/interaction-model.pt-BR.json` by test, so a
#: renamed intent cannot silently stop being playback.
PLAYBACK_INTENTS = frozenset({"PlayAdi", "ControlAdi"})

#: STARTING something is not CONTROLLING something already playing, and one
#: frozenset answering both questions produced a wrong answer, not a slow one.
#:
#: `ControlAdi` was in the set the dispatcher reads, so "pausa" went to
#: `_play_directly` and was SEARCHED as if it were a song title. Traced live:
#: the reply was "Não achei pausa."
#:
#: `PLAYBACK_INTENTS` above keeps both, because "is this about making a sound?"
#: — which decides whether an account is needed — is true for either.
START_INTENTS = frozenset({"PlayAdi"})

#: Transport. `ControlAdi` is here, but it is the WEAK member: its samples read
#: `"pausa {query}"`, so the verb sits outside the slot and arrives
#: inconsistently — measured:
#:
#:     "pausa"           -> slot ''          verb lost
#:     "continua"        -> slot ''          verb lost
#:     "proxima"         -> slot 'proxima'   verb survives
#:
#: Inconsistent is worse than absent: it invites code that works for one verb
#: and silently guesses the rest. The `AMAZON.*` intents below carry the verb in
#: the INTENT NAME, which is why they are the primary path and `ControlAdi` is
#: the fallback.
_AMAZON_TRANSPORT = {
    "AMAZON.PauseIntent": "pause",
    "AMAZON.ResumeIntent": "resume",
    "AMAZON.NextIntent": "next",
    "AMAZON.PreviousIntent": "previous",
}
TRANSPORT_INTENTS = frozenset({"ControlAdi", *_AMAZON_TRANSPORT})

#: What a verb-less `ControlAdi` becomes. PAUSE, because it is the only
#: transport verb that is non-destructive and undone by one word ("continua"),
#: and it is by far the most common thing anyone says mid-song. Guessing "next"
#: from silence would skip a track the listener chose.
_CONTROL_DEFAULT = "pause"

_PLAYBACK_VERBS = frozenset({
    "bota",
    "coloca",
    "continua",
    "para",
    "passa",
    "pausa",
    "poe",
    "próxima",
    "põe",
    "quero",
    "toca",
    "tocar",
    "volta",
})


def _speak(
    text: str,
    *,
    end: bool = False,
    reprompt: str | None = None,
    card: dict[str, Any] | None = None,
    attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One spoken reply.

    `end=False` by default and that is the load-bearing default: every answer
    leaves the microphone open so the next question needs no invocation name.

    `attributes` rides at the TOP LEVEL, sibling to `response` — NOT inside it.
    Alexa silently drops a nested one, and the symptom is only that the skill
    forgets the answer it was just given, which reads as the model being stupid
    rather than as a misplaced key.
    """
    body: dict[str, Any] = {
        "version": "1.0",
        "response": {
            "outputSpeech": {"type": "PlainText", "text": text},
            "shouldEndSession": end,
        },
    }
    if card:
        body["response"]["card"] = card
    if attributes:
        body["sessionAttributes"] = attributes
    if reprompt and not end:
        # Without a reprompt Alexa closes the session silently after a pause,
        # which reads as the skill having crashed.
        body["response"]["reprompt"] = {
            "outputSpeech": {"type": "PlainText", "text": reprompt}
        }
    return body


#: Where a user is sent when nothing is open. The WEB app deliberately — it
#: needs no install and works on the phone already in their hand, which is the
#: shortest path from "nothing happened" to "something is playing". There is no
#: APK or store URL anywhere in this codebase to offer instead.
_APP_LINKS = {
    "music": ("Abra o HearQA Music", "music.hearqa.com"),
    "tv": ("Abra o HearQA TV", "tv.hearqa.com"),
}


def _card_for(actions: list[Any]) -> dict[str, Any] | None:
    """An Alexa card when a failure has a concrete fix, else None.

    A CARD IS THE ONLY CHANNEL FROM A VOICE TURN TO A SCREEN. Nothing can wake
    a closed app — no push, no background service, anywhere in the monorepo —
    so Adi can only ask the user to open it, and asking by voice alone gives
    them nothing to tap. The card lands in the Alexa app's activity feed on the
    phone.

    `Simple`, not `Standard`: Standard requires HTTPS image URLs we do not have.
    """
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        # EXACT MATCH, never truthiness. `turn.actions` also carries `play`
        # actions from `chat_tools`, which mean nothing on this surface — a
        # truthy test would card every successful playback.
        if action.get("type") != "needs_app":
            continue
        title, url = _APP_LINKS.get(str(action.get("app") or ""), (None, None))
        if not title:
            continue
        what = str(action.get("title") or "").strip()
        found = f'Achei "{what}", mas o app não estava aberto. ' if what else ""
        return {
            "type": "Simple",
            "title": title,
            # The URL goes in the body: a Simple card renders no buttons, and a
            # bare URL is tappable in the Alexa app.
            "content": f"{found}Abra {url} e peça de novo para a Alexa.",
        }
    return None


async def _diagnose(sub: str, email: str | None) -> tuple[str, str]:
    """Which of the failure states this listener is actually in.

    A SKILL THAT CANNOT SAY WHAT IS WRONG IS UNUSABLE — the founder's words,
    after two days in which "não consigo tocar" was the answer to four
    completely different problems:

        no account   -> connect it
        app closed   -> open it
        app open     -> nothing is wrong, play
        no network   -> the phone cannot be reached

    Every one of these is measurable and none of them was ever spoken.
    `music_presence` has existed since the first Alexa commit and no reply has
    ever used it.

    Returns `(state, spoken)`. Never raises: a diagnosis that fails becomes
    "unknown", which is treated as playable rather than blocking a request we
    could have served.
    """
    if not email:
        return "no_account", _LINK_PROMPT

    try:
        from hearqa_ai.alexa.tv import music_presence

        presence = await asyncio.wait_for(
            music_presence(sub=sub, email=email), timeout=_DIAGNOSE_BUDGET_S
        )
    except Exception:  # noqa: BLE001 - never block on a diagnosis
        presence = "unknown"

    if presence == "empty_room":
        return "app_closed", (
            # NÃO FALA "HearQA": a voz pt-BR lê como "iraca". O app se chama
            # adi casa para quem ouve.
            "O aplicativo não está aberto em nenhum aparelho. "
            "Abra o adi casa no celular ou na TV e peça de novo."
        )
    return "ready", ""


async def _offer_without_account(query: str) -> dict[str, Any]:
    """Answer a play request from someone with no linked account.

    NOBODY BUILDS AN APP TO HEAR AN HONEST EXCUSE. The previous reply named the
    song and then explained why it could not play it, which is a polite way of
    doing nothing — and the listener, having got nothing, retried into "Alexa,
    toca X" and hit Amazon Music's paywall.

    SEARCH NEEDS NO ACCOUNT. `find_all(user_sub=None)` resolves the track for
    anybody — measured: "metallica" returns "For Whom The Bell Tolls" with no
    user at all. Only DELIVERY to a private room needs the link. So Adi can do
    the useful half right now: find the song, say what it found, and send a
    card that opens the web player on that exact track. One tap, no install,
    no account.

    Linking still gets offered — but as the way to skip the tap next time,
    not as a toll gate in front of a request we could already answer.
    """
    wanted = _wanted_title(query)
    if not wanted:
        return _speak(_LINK_PROMPT, reprompt=_HELP, card={"type": "LinkAccount"})

    title = ""
    try:
        from hearqa_ai.home.discovery.search import find_all

        winner, _ = await asyncio.wait_for(
            find_all(wanted, hinted_kind="music", limit=1, user_sub=None),
            timeout=_SEARCH_BUDGET_S,
        )
        title = (winner.title if winner else "") or ""
    except Exception:  # noqa: BLE001 - a slow search must not cost the turn
        title = ""

    from urllib.parse import quote

    link = f"music.hearqa.com/search?q={quote(wanted)}"
    if title:
        spoken = (
            f"Achei {title}. Abra music ponto hearqa ponto com no celular "
            "para ouvir."
        )
    else:
        spoken = (
            f"Procurei {wanted}. Abra music ponto hearqa ponto com no celular "
            "para ouvir."
        )
    return _speak(
        spoken,
        reprompt=_HELP,
        card={
            "type": "Simple",
            "title": f"Ouvir {wanted}",
            "content": (
                f"{title or wanted}\n\nAbra: {link}\n\n"
                "Dica: conecte sua conta em adi casa e eu toco direto, sem tocar no celular."
            ),
        },
    )


def _wanted_title(query: str) -> str:
    """What the listener asked to hear, with the command verb removed.

    Spoken back so a refusal PROVES the request was heard. A bare "não consigo
    tocar" throws the ask away and invites a retry — and in the household
    failure the retry went to Amazon Music's paywall. "Você pediu Metallica"
    tells the person the problem is the connection, not their pronunciation.

    Returns "" when nothing usable is left, so the caller falls back to the
    plain prompt rather than saying "você pediu" followed by silence.
    """
    words = (query or "").strip().split()
    while words and words[0].lower().strip(",.!?") in _PLAYBACK_VERBS:
        words = words[1:]
    # Drop a leading filler the verb-strip leaves behind ("quero OUVIR x").
    if words and words[0].lower() in {"ouvir", "ver", "escutar"}:
        words = words[1:]
    return _without_device_suffix(" ".join(words))[:60].strip()


#: Trailing phrases that name WHERE to play rather than WHAT to play.
#:
#: `AMAZON.SearchQuery` is greedy, so "toca metallica na tv" arrives as
#: `query = "metallica na tv"` and the whole string is searched. Measured live
#: on production:
#:
#:     "metallica"        -> For Whom The Bell Tolls (Remastered)
#:     "metallica na tv"  -> METALLICA - TV APPEARANCES '96-97 (LOAD BOX SET DVD)
#:
#: and the second one SPENT A YOUTUBE SEARCH — one of 100 per day for the whole
#: product — to fetch a DVD nobody asked for.
#:
#: THIS IS QUERY HYGIENE, NOT A FEATURE. Nothing Adi says will ever suggest
#: saying "na TV": the founder rejected that as verbosity nobody would
#: remember, and he is right — but people will occasionally say it anyway, and
#: when they do it must not corrupt the search.
# THE LIST LIVES IN `intent/parse.py`, and this used to be a second copy that
# had already drifted: the shared one covers Portuguese, English and Spanish
# while this held Portuguese only, so "play metallica on tv" from an
# English-locale Echo searched the literal words "metallica on tv".
#
# `intent/parse.py`'s own comment records why: "every surface that cleans an
# utterance ITSELF is a surface that can clean it differently" — written after
# the first fix went into THIS file, fixed the Echo, and left the app still
# returning a DVD.


def _without_device_suffix(text: str) -> str:
    """Strip a trailing "na tv" / "no celular" from a search query.

    Accent-folded on the vowels that actually differ, the same way
    `_transport_verb` folds — Alexa's transcription is not stable about them
    and a missed accent must not decide whether a search is corrupted.

    ONLY AT THE END, so a title with "tv" inside it survives ("TV on the Radio"
    is untouched).

    THE FALSE POSITIVE IS REAL BUT RARE, and it was measured rather than
    argued. Rita Lee has a song called "Uma Noite na TV", and this strips it to
    "uma noite" — a different track. So the question is how often that shape
    occurs against how often the corruption does. Counted on the live index:

        titles ending in one of these suffixes:  0 of 5,263

    Against a corruption that is certain whenever somebody says where they want
    to listen, and that COSTS A YOUTUBE SEARCH each time (1 of 100/day for the
    whole product) to return a DVD. Zero measured false positives against a
    measured, quota-burning true positive is not a close call.

    If a listener ever does lose such a title, the fix is to name the artist —
    "toca rita lee uma noite na tv" keeps the artist and the search still lands.
    """
    from hearqa_ai.intent.parse import strip_destination

    return strip_destination(text)


def _spoken_query(req: dict[str, Any]) -> str:
    """The free-form text out of whichever slot carried it.

    Read from ANY slot rather than one name, because `AMAZON.SearchQuery`
    cannot share an utterance with another custom slot — so the interaction
    model needs several single-slot intents, and pinning to one slot name would
    silently drop every other one.
    """
    slots = ((req.get("intent") or {}).get("slots")) or {}
    for slot in slots.values():
        value = (slot or {}).get("value")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


@router.post("")
async def alexa_endpoint(
    request: Request,
    signature_cert_chain_url: str | None = Header(
        default=None, alias="SignatureCertChainUrl"
    ),
    signature: str | None = Header(default=None, alias="Signature"),
) -> JSONResponse:
    """Answer one Alexa request.

    ALWAYS RETURNS 200 WITH SPEECH once verified. A 4xx/5xx makes Alexa say
    "there was a problem with the requested skill's response", which tells the
    user nothing. Every failure we can describe is described out loud instead.
    """
    # RAW BYTES, read ONCE and before any parsing. Re-serialising the parsed
    # JSON changes whitespace and key order, and the signature then fails for a
    # request that was perfectly valid.
    body_bytes = await request.body()

    try:
        import json

        body = json.loads(body_bytes)
    except Exception:
        log.warning("alexa_branch", branch="unparseable_body")
        return JSONResponse({"error": "bad request"}, status_code=400)

    try:
        await verify_alexa_request(
            body_bytes=body_bytes,
            body=body,
            signature_b64=signature or "",
            cert_url=signature_cert_chain_url or "",
        )
    except AlexaVerificationError as exc:
        # 401 WITHOUT SPEECH, deliberately: this request is not from Alexa, so
        # there is nobody to speak to. Saying something would be answering an
        # attacker.
        log.warning("alexa_verification_failed", error=str(exc)[:120])
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    # WHAT THE SKILL WAS TOLD EARLIER IN THIS CONVERSATION. Alexa round-trips
    # whatever we put in `sessionAttributes`, so a device the user already
    # picked survives the turn without any storage of our own.
    attributes = ((body.get("session") or {}).get("attributes")) or {}

    req = body.get("request") or {}
    kind = req.get("type") or ""

    # EVERY TURN SAYS WHAT IT WAS AND WHICH BRANCH ANSWERED IT.
    #
    # Eight of this function's fourteen exits used to log NOTHING, so a live
    # skill could be answering 200 OK all day and leave no trace of WHAT it
    # answered. Debugging a real household failure came down to reading
    # response LATENCY (57ms vs 4.5ms) to infer which branch ran — that is not
    # diagnosis, it is guesswork, and it cost several rounds of asking the
    # founder to re-check settings that were already correct.
    _system = ((body.get("context") or {}).get("System") or {})
    log.info(
        "alexa_turn",
        kind=kind or "?",
        intent=(((req.get("intent") or {}).get("name")) or "-")[:40],
        linked=bool((_system.get("user") or {}).get("accessToken")),
        # WHICH AMAZON ACCOUNT AND WHICH PERSON SPOKE.
        #
        # A household has one Amazon account and several Alexa PROFILES —
        # `userId` identifies the account, `person.personId` the individual
        # voice when Voice ID recognises them. Account linking is per USERID,
        # so a family member speaking on the owner's Echo inherits the owner's
        # link, and the two are indistinguishable in the logs without this.
        #
        # Only the tails are kept: these are stable Amazon identifiers, and a
        # log line is not the place to store one in full. The tail is enough to
        # answer "is this the same account as last time" and "was that a
        # different person", which is what the question actually is.
        user_tail=str((_system.get("user") or {}).get("userId") or "-")[-12:],
        person_tail=str((_system.get("person") or {}).get("personId") or "-")[-12:],
    )
    locale = req.get("locale") or "pt-BR"

    # The linked HearQA account, if the user completed account linking. None is
    # a normal state, not an error — see `answer_alexa_ask`.
    access_token = (
        ((body.get("context") or {}).get("System") or {}).get("user") or {}
    ).get("accessToken")

    if kind == "SessionEndedRequest":
        # Amazon requires a 200 and forbids a response body with speech here.
        #
        # THE REASON IS THE ONLY PLACE AMAZON SAYS WHY A CONVERSATION DIED, and
        # it was being thrown away. Measured over a week of real use: 7 launches
        # and 6 session-ends against ONE actual request — so almost every
        # conversation opened and then ended with nobody being understood, and
        # the logs could not distinguish "the user walked away"
        # (USER_INITIATED), "nobody spoke" (EXCEEDED_MAX_REPROMPTS) and "our
        # reply was malformed" (ERROR). Those need completely different fixes,
        # and without this field the difference is invisible.
        request_error = (req.get("error") or {}) if isinstance(req.get("error"), dict) else {}
        log.info(
            "alexa_branch",
            branch="session_ended",
            reason=str(req.get("reason") or "-")[:40],
            error_type=str(request_error.get("type") or "-")[:40],
            error_message=str(request_error.get("message") or "-")[:120],
        )
        return JSONResponse({"version": "1.0", "response": {}})

    if kind == "LaunchRequest":
        # THE TURN THAT SETS EVERY EXPECTATION, and it used to ignore whether
        # the skill could do anything at all. A listener heard a cheerful "what
        # do you want to know?" from a skill with ZERO tools, asked for a song,
        # and got a non-sequitur about apps. Measured live: one launch,
        # `linked: false, tools: 0`, and the household concluded the app was
        # broken.
        from hearqa_ai.alexa import memory

        alexa_user = str((_system.get("user") or {}).get("userId") or "")
        launches = await memory.launches_for(alexa_user)
        # Counted AFTER reading, so the first launch reads 0 and gets the
        # lesson. Fire-and-forget: the greeting never waits on a counter.
        memory.remember_launch(alexa_user)

        if not access_token:
            log.info(
                "alexa_branch", branch="launch_unlinked", launches=launches
            )
            return JSONResponse(
                _speak(
                    _greeting_unlinked_for(launches),
                    reprompt=_LINK_PROMPT,
                    card={"type": "LinkAccount"},
                )
            )
        log.info("alexa_branch", branch="launch_linked", launches=launches)
        return JSONResponse(
            _speak(_greeting_for(launches), reprompt=_HELP)
        )

    intent_name = ((req.get("intent") or {}).get("name")) or ""

    if intent_name in ("AMAZON.StopIntent", "AMAZON.CancelIntent"):
        # PAUSE THE MUSIC BEFORE CLOSING, and the ambiguity that forces this is
        # Amazon's, not ours: in pt-BR "para" maps to `AMAZON.StopIntent`, and
        # somebody saying "para" over a playing song means STOP THE SOUND, not
        # "end the conversation".
        #
        # Certification expects StopIntent to end the session, so it still
        # does. But ending it while audio keeps playing is the worse of the two
        # possible errors — the listener is left with no open session and music
        # they just asked to stop. Pausing first is undone by one word.
        #
        # Fire-and-forget: `_control_tv` reaches a room over the network, and
        # the goodbye must not wait on it.
        # Resolves the user INSIDE the task: at this point in the function
        # `_resolve_user` has not run yet (it is ~80 lines below), and moving it
        # up would put a token exchange plus a userInfo hop in front of every
        # goodbye — the one reply that should be instant.
        if access_token:
            asyncio.create_task(_quietly_pause(access_token))
        log.info("alexa_branch", branch="stop")
        return JSONResponse(_speak("Até logo.", end=True))
    # "O QUE ESTÁ ACONTECENDO?" DESERVES A REAL ANSWER. Help used to recite
    # features; a listener whose music will not play does not need a feature
    # list, they need to know WHICH of four different problems they have. All
    # four are measurable and none was ever spoken.
    if intent_name == "AMAZON.HelpIntent" and access_token:
        sub, email = await _resolve_user(access_token)
        state, spoken = await _diagnose(sub or "", email)
        log.info("alexa_branch", branch=f"help_{state}")
        if spoken:
            return JSONResponse(_speak(spoken, reprompt=_HELP))
        return JSONResponse(
            _speak(
                "Está tudo certo: sua conta está conectada e o aplicativo está "
                "aberto. Pode pedir uma música.",
                reprompt=_HELP,
            )
        )

    if intent_name == "AMAZON.HelpIntent":
        # HELP ANSWERS THE QUESTION THE LISTENER ACTUALLY HAS, which differs
        # entirely by state. Someone who cannot play anything does not need a
        # list of features; they need to know why nothing works and what to
        # tap. Diagnosing that took hours of reading CloudWatch, which is not
        # something a user can do.
        log.info("alexa_branch", branch="help_linked" if access_token else "help_unlinked")
        if not access_token:
            return JSONResponse(
                _speak(_HELP_UNLINKED, reprompt=_LINK_PROMPT, card={"type": "LinkAccount"})
            )
        return JSONResponse(_speak(_HELP, reprompt=_HELP))
    if intent_name == "AMAZON.NavigateHomeIntent":
        # REQUIRED IN EVERY CUSTOM MODEL by Amazon, so it WILL arrive even
        # though this skill has no screen to navigate. Answered as "still here,
        # ask me something" rather than left to fall through to the empty-slot
        # path, which would say "não entendi" to a request that was understood
        # perfectly.
        return JSONResponse(_speak(_HELP, reprompt=_HELP))
    if intent_name == "AMAZON.FallbackIntent":
        # ALEXA MATCHED NOTHING, AND DOES NOT TELL US WHAT WAS SAID.
        #
        # `AMAZON.FallbackIntent` carries no slot — it is a signal, not an
        # utterance — so there is nothing here to search. Guessing is not an
        # option this branch has.
        #
        # But "não entendi" alone is the wrong reply, because the most likely
        # thing that lands here is a BARE NAME. Nobody says "toca" every time;
        # people say "metallica". No sample can match a bare noun (a
        # single-slot `AMAZON.SearchQuery` pattern needs a carrier phrase), so
        # that utterance can only arrive as a fallback.
        #
        # So this teaches the one word that turns the next attempt into a hit,
        # and does it by EXAMPLE rather than instruction — a listener repeats
        # what they just heard far more readily than they follow a rule.
        # Amazon's own guidance is to reflect real speech; this is the cheapest
        # way to move the listener's phrasing one word closer to a match.
        log.info("alexa_fallback")
        return JSONResponse(_speak(_DIDNT_CATCH, reprompt=_HELP))

    query = _spoken_query(req)

    # TRANSPORT CARRIES NO SLOT, and the empty-slot guard below would swallow
    # it. `AMAZON.PauseIntent` and its siblings are slot-less by construction —
    # the verb is the intent NAME — so "Alexa, pausa" arrives with nothing to
    # read and would be answered "não entendi", which is what shipped.
    #
    # Checked before the guard rather than exempted inside it: the guard's job
    # is "somebody spoke and we heard nothing", and a slot-less intent is not
    # that case at all.
    if intent_name in TRANSPORT_INTENTS:
        user_sub, user_email = await _resolve_user(access_token)
        log.info("alexa_branch", branch="control_direct")
        return JSONResponse(
            await _control_directly(user_sub, user_email, intent_name, query)
        )

    if not query:
        return JSONResponse(_speak(_FALLBACK, reprompt=_HELP))

    user_sub, user_email = await _resolve_user(access_token)
    if not user_sub and _needs_account(query, intent_name):
        # ACKNOWLEDGE WHAT THEY ASKED FOR. A bare "I cannot play" throws the
        # request away and makes the listener repeat themselves — which is what
        # happened in the household failure: the ask was refused, retried, and
        # the second attempt went to Amazon Music's paywall.
        #
        # Naming the song proves it was HEARD, so the person knows the problem
        # is the connection and not their pronunciation, and knows the request
        # will work the moment they tap the card.
        # TWO DIFFERENT REASONS, TWO DIFFERENT ANSWERS. A PLAYBACK ask can be
        # served without an account — search needs no user, so Adi finds the
        # song and offers it. A PERSONAL ask ("o que diz meu contrato") cannot:
        # those documents ARE the account, and searching that sentence as a
        # song title would answer a contract question with a pop record.
        if _is_playback(query, intent_name):
            log.info("alexa_branch", branch="play_unlinked")
            return JSONResponse(await _offer_without_account(query))
        log.info("alexa_branch", branch="personal_unlinked")
        return JSONResponse(
            _speak(_LINK_PROMPT, reprompt=_HELP, card={"type": "LinkAccount"})
        )

    # A PLAY REQUEST PLAYS. NO MODEL IN THE WAY.
    #
    # Alexa has ALREADY classified this utterance as PlayAdi/ControlAdi — that
    # is what the interaction model is for. Handing it to a language model to
    # decide again adds a second, weaker classifier on top of a decision that
    # was already made, and the model can decline to act.
    #
    # It did, twice, on the real device. First it answered a play request by
    # talking about the artist. A prompt rule was added telling it to call the
    # tool; the next turn it announced "Tocando Pink Floyd" and STILL called no
    # tool — `tools: 0`, nothing playing. A confident lie is worse than the
    # original silence, and it is the one outcome this surface must never
    # produce: the listener believes it worked and blames the speaker.
    #
    # So the prompt rule stays (it governs play requests that arrive as free
    # text through AskAdi), but it is no longer what the common path DEPENDS
    # on. When Alexa says this is playback, we play — and the reply is built
    # from what the delivery actually returned, so it cannot claim success that
    # did not happen.
    if intent_name in START_INTENTS:
        log.info("alexa_branch", branch="play_direct")
        return JSONResponse(
            await _play_directly(
                user_sub,
                user_email,
                query,
                locale,
                str((_system.get("user") or {}).get("userId") or ""),
            )
        )

    started = time.monotonic()
    try:
        import asyncio

        turn = await asyncio.wait_for(
            answer_alexa_ask(
                user_sub=user_sub,
                user_email=user_email,
                query=query,
                locale=locale,
                attributes=attributes,
            ),
            timeout=ANSWER_BUDGET_S,
        )
    except TimeoutError:
        log.warning("alexa_timeout", chars=len(query))
        return JSONResponse(_speak(_TOO_SLOW, reprompt=_HELP))
    except Exception:
        log.exception("alexa_answer_failed")
        return JSONResponse(_speak(_FALLBACK, reprompt=_HELP))

    log.info(
        "alexa_answer",
        linked=bool(user_sub),
        tools=len(turn.tool_names),
        ms=int((time.monotonic() - started) * 1000),
    )

    # `getattr`, not `turn.actions`: other surfaces build their own turn objects
    # and the existing test stubs carry only `text`/`tool_names`. A missing
    # attribute must mean "no card", not a 500.
    card = _card_for(getattr(turn, "actions", []) or [])
    if card:
        log.info("alexa_card", title=card.get("title"))

    text = (turn.text or "").strip() or _FALLBACK
    # ECHOED BACK UNCHANGED unless a tool updated them. Dropping them here is
    # silent: the skill simply forgets, one turn later, what it was just told.
    return JSONResponse(
        _speak(
            text,
            reprompt=_HELP,
            card=card,
            attributes=getattr(turn, "attributes", None) or attributes or None,
        )
    )


def _needs_account(query: str, intent: str = "") -> bool:
    """Whether this ask is meaningless without a linked account.

    Kept deliberately narrow. Most questions — the news, a score, a fact — are
    answerable for anybody, and demanding an OAuth flow before the first answer
    is the fastest way to lose someone. Only asks about the user's OWN things
    need the link.
    """
    lowered = f" {query.lower().strip()} "
    personal = ("meu ", "minha ", "my ", "documento", "document", "contrato", "contract")
    if any(word in lowered for word in personal):
        return True

    # PLAYING IS ALSO MEANINGLESS UNLINKED, and missing that produced the worst
    # turn this skill has had. Without a link the whole registry collapses to
    # `open_app` — there is no `play_media`, no `control_tv`, nothing that can
    # make a sound. Measured live: three real turns, all `linked: false`.
    #
    # So "toca clube da esquina" reached a model whose ONLY tool was "open an
    # app", and it did the only thing it could: talked about apps. Asked twice,
    # it improvised differently the second time and announced it was switching
    # to something unrelated. The user heard a confident non-sequitur instead of
    # "connect your account", because this gate never fired.
    #
    # A VERB LIST, NOT AN INTENT MODEL. These are the words the interaction
    # model's own PlayAdi/ControlAdi samples are built from, so the two cannot
    # drift apart, and a false positive costs one sentence asking the user to
    # link — not a wrong answer.
    return _is_playback(query, intent)


def _is_playback(query: str, intent: str = "") -> bool:
    """Whether this ask is about making a sound.

    Separate from `_needs_account` because the two answers differ: a playback
    ask is SERVED without an account (search needs no user), while a personal
    ask cannot be — the documents are the account.
    """
    # THE INTENT FIRST. Alexa has already classified the utterance, and it
    # strips the verb into the sample pattern — so the text we receive often
    # has no verb left to find. Trusting the classification is both cheaper and
    # correct; the verb scan stays as a fallback for utterances that arrive
    # through `AskAdi` or with no intent at all.
    if intent and intent in PLAYBACK_INTENTS:
        return True
    lowered = f" {(query or '').lower().strip()} "
    return any(f" {verb} " in lowered for verb in _PLAYBACK_VERBS)


async def _quietly_pause(access_token: str) -> None:
    """Best-effort pause on the way out. Never raises, never speaks.

    Reached only from the goodbye path, where the reply has ALREADY been sent —
    so a failure here costs nothing that could be reported, and must not
    surface. It resolves the user itself for the same reason: the goodbye must
    not wait on a token exchange.
    """
    try:
        sub, email = await _resolve_user(access_token)
        if not sub or not email:
            return
        from hearqa_ai.alexa.assistant import _control_tv

        await _control_tv(sub, email, {"action": "pause"})
    except Exception as exc:  # noqa: BLE001
        log.info("alexa_stop_pause_failed", error=str(exc)[:120])


def _transport_verb(intent_name: str, query: str) -> str:
    """Which transport action this utterance means.

    THE INTENT NAME FIRST, always — an `AMAZON.*` transport intent carries the
    verb in its name, which is the only place it survives reliably.

    `ControlAdi` is the fallback, and it is genuinely lossy: its samples put the
    verb OUTSIDE the slot, so "pausa" arrives with an empty slot and "proxima"
    arrives with the word intact. The scan below recovers what it can from
    whatever text did arrive, and anything unrecoverable becomes
    `_CONTROL_DEFAULT`.
    """
    mapped = _AMAZON_TRANSPORT.get(intent_name)
    if mapped:
        return mapped

    # Whatever text survived. Accent-insensitive on the vowels that actually
    # differ here ("próxima"), because Alexa's transcription is not stable
    # about them and a missed accent must not change the action.
    lowered = f" {(query or '').lower().strip()} "
    lowered = lowered.replace("ó", "o").replace("á", "a").replace("í", "i")
    for word, action in (
        ("pausa", "pause"),
        ("pausar", "pause"),
        ("continua", "resume"),
        ("continuar", "resume"),
        ("volta", "previous"),
        ("voltar", "previous"),
        ("proxima", "next"),
        ("proximo", "next"),
        ("pula", "next"),
        ("para", "stop"),
        ("parar", "stop"),
    ):
        if f" {word} " in lowered:
            return action
    return _CONTROL_DEFAULT


async def _offer_instead(wanted: str, user_sub: str | None) -> dict[str, Any]:
    """A miss, with something to say yes to. Never a bare dead end.

    ONE OPTION SPOKEN, and that is Amazon's guidance rather than a preference.
    Their design guide allows five list items only when they are "distinctive,
    one-word" — a song title is neither — and otherwise says to give "one to a
    few, depending on the length or complexity". Their own worked example for
    an ambiguous match offers two and keeps the session open. Three songs read
    aloud means the listener has forgotten the first before the third arrives.

    So the screen and the speaker deliberately differ: `/v1/home/play` returns
    three cards from the same ladder, because a screen can be scanned.

    OFFERED, NEVER PLAYED. Amazon names the alternative as an error outright —
    "don't make an assumption and select for them when there's more than one
    plausible match" — and it is the same rule the app path follows by
    withholding a winner. A near-miss is a question.

    THE SESSION STAYS OPEN (`reprompt`), because a miss is exactly when the
    listener's next word matters. Ending here is what makes a skill feel
    broken: their answer falls into the void and they must re-summon the skill,
    paying the 7.6s greeting this codebase already complains about.
    """
    try:
        from hearqa_ai.home.fallback_ladder import SPOKEN_OPTIONS, offers_for

        offers, why = await offers_for(wanted, user_sub=user_sub, limit=SPOKEN_OPTIONS)
    except Exception as exc:  # noqa: BLE001 - a miss must never 500 into a speaker
        log.info("alexa_fallback_failed", error=str(exc)[:120])
        offers, why = [], ""

    if not offers:
        # Genuinely nothing. Still ask rather than closing: naming the ARTIST
        # is the repair most likely to succeed, because an artist name is
        # shorter than a title and the recogniser handles it better. This is
        # the one place `ElicitSlot`'s shape is right — the slot really is
        # missing now, rather than merely having failed to match.
        return _speak(
            f"Não achei {wanted}. Qual é o artista?", reprompt=_HELP
        )

    first = offers[0]
    name = (first.title or "").strip()
    if why == "recent":
        spoken = f"Não achei {wanted}. Quer continuar de onde parou?"
    else:
        spoken = f"Não achei {wanted}. Quer ouvir {name}?"

    log.info("alexa_fallback_offered", rung=why, offers=len(offers))
    return _speak(spoken, reprompt=_HELP)


async def _control_directly(
    user_sub: str | None, user_email: str | None, intent_name: str, query: str
) -> dict[str, Any]:
    """Pause / resume / skip, without a model in the way.

    Same reasoning as `_play_directly`: Alexa already classified this, and a
    language model on top of that decision can only agree or decline. Here the
    stakes are higher — a model that "helpfully" searched for the word "pausa"
    is exactly what shipped, and it answered "Não achei pausa."

    REUSES `_control_tv` (`assistant.py`), which already tries the music room
    first and the paired television second, and already reports honestly
    whether the command landed. Re-implementing that here would be a second
    copy of a rule that took device testing to get right.

    TERSE ON SUCCESS BY DESIGN. The listener hears the result on their own
    speaker — the music stopping IS the confirmation, so "Pausei a música" is
    a sentence spoken over silence that already said it.
    """
    if not user_sub or not user_email:
        return _speak(_LINK_PROMPT, reprompt=_HELP, card={"type": "LinkAccount"})

    action = _transport_verb(intent_name, query)
    try:
        from hearqa_ai.alexa.assistant import _control_tv

        out = await _control_tv(user_sub, user_email, {"action": action})
    except Exception as exc:  # noqa: BLE001 - never 500 into a speaker
        log.warning("alexa_control_failed", action=action, error=str(exc)[:160])
        return _speak(_PLAY_UNREACHABLE, reprompt=_HELP)

    # `_control_tv` returns a PLAIN DICT with `ok`, not a tool envelope with a
    # JSON `content` string — unlike `_play_on_music_app`. Reading it the other
    # way silently yields `{}` and reports every success as a failure.
    ok = bool((out or {}).get("ok"))
    log.info("alexa_control", action=action, ok=ok)
    if ok:
        return _speak(_control_reply(action, out or {}), reprompt=_HELP)
    return _speak(_CONTROL_NOT_OPEN, reprompt=_HELP)


#: Said when the command was DELIVERED but there was nothing for it to act on.
#: "Ok." was the old answer to all of these, and it was true about the delivery
#: while silent about the effect — the listener heard a confirmation and nothing
#: changed.
_NOTHING_PLAYING = "Não tem nada tocando."


def _control_reply(action: str, out: dict[str, Any]) -> str:
    """What to say once a transport command has landed.

    ONLY CORRECTS A CONTRADICTION. The state frame is an extra, not a gate: an
    app that did not report one, or reported one we could not read, produces no
    keys here and the answer stays exactly what it was. Turning a missing frame
    into "nothing is playing" would invent a failure out of a slow network,
    which is a worse lie than the terse "Ok." this replaces.

    THE TWO SIGNALS MEAN DIFFERENT THINGS, and using the wrong one is the trap
    (`tv.py:_read_state`):

        had_track=False   nothing is loaded. Every transport verb is a no-op.
        was_playing=False with a track — PAUSED. "pausa" is a no-op, but
                          "continua" is exactly what the user wants and works.
    """
    if "had_track" not in out:
        return "Ok."
    if not out["had_track"]:
        return _NOTHING_PLAYING
    # A track is loaded, so only the verb that asks for what is ALREADY true
    # is a no-op. Resume while playing and pause while paused are both
    # harmless, but answering "Ok." to them is the same silent lie.
    if action == "pause" and not out.get("was_playing"):
        return "Já estava pausado."
    if action == "resume" and out.get("was_playing"):
        return "Já está tocando."
    return "Ok."


async def _play_directly(
    user_sub: str | None,
    user_email: str | None,
    query: str,
    locale: str,
    alexa_user_id: str = "",
) -> dict[str, Any]:
    """Resolve and play, and say ONLY what actually happened.

    REUSES `_play_on_music_app`, which already resolves the track, delivers it
    to the room, diagnoses a failure by measured device state, and decides
    whether the foreground warning applies. Re-implementing any of that here
    would be a second copy of the rules that took a week of device testing to
    get right.

    The difference is who speaks. There the payload is narrated by a model,
    which can decline to call the tool and then describe success anyway
    (measured: `tools: 0` with "Tocando Pink Floyd" spoken aloud). Here the
    sentence is BUILT FROM THE RESULT, so "tocando" is only ever said when
    delivery returned true.

    Never raises: a failure becomes the honest "could not reach your app"
    rather than a 500, which Alexa reads aloud as a generic skill error.
    """
    import json as _json

    from hearqa_ai.alexa.assistant import _play_on_music_app

    if not user_sub:
        return await _offer_without_account(query)

    try:
        out = await _play_on_music_app(
            user_sub, user_email, {"query": _wanted_title(query) or query}, locale
        )
        payload = _json.loads(out.get("content") or "{}")
    except Exception as exc:  # noqa: BLE001 - never 500 into a speaker
        log.warning("alexa_play_direct_failed", error=str(exc)[:160])
        return _speak(_PLAY_UNREACHABLE, reprompt=_HELP)

    # NAMES WHAT WAS NOT FOUND, so the listener knows it was heard correctly.
    #
    # Removing this check is SAFE but worse, and mutation testing proved it:
    # a not-found payload also has no `playing`, so the guard below catches it
    # and the reply becomes "achei, mas o app não está aberto" — which is a
    # WRONG diagnosis (nothing was found; the app has nothing to do with it)
    # while still never claiming playback. Two independent guards stand between
    # a miss and the word "tocando"; this one exists to make the miss honest.
    if not payload.get("found"):
        wanted = _wanted_title(query) or query
        return await _offer_instead(wanted, user_sub)

    title = str(payload.get("title") or "").strip()
    if not payload.get("playing"):
        # The reason came from a real presence probe, so the advice differs
        # between "the app is closed" and "the app could not be reached".
        return _speak(_PLAY_NOT_OPEN, reprompt=_HELP,
                      card={"type": "Simple", "title": title or "Adi",
                            "content": "Abra o adi casa e peça de novo."})

    # ONLY NOW may the word "tocando" be spoken.
    spoken = f"Tocando {title}." if title else "Tocando."
    # TEACH THE ONE-SHOT ON THE CARD, WHERE IT COSTS ZERO SECONDS.
    #
    # `"Alexa, pergunta pra adi casa toca X"` already works — the 38 PlayAdi
    # samples cover it — and it skips the launch turn entirely, which is the
    # 7.6s greeting AND a round trip. Nobody is ever told.
    #
    # NOT IN THE GREETING: by the time you hear a greeting you have already
    # paid the cost the one-shot avoids, so teaching it there is pure added
    # verbosity — the exact complaint. The card is the only channel that is
    # free, and until now it was used only for failures.
    card = {
        "type": "Simple",
        "title": title or "Adi",
        "content": (
            f"{title}\n\n"
            "Dica: dá pra pedir de uma vez só —\n"
            "\"Alexa, pergunta pra adi casa toca Metallica\""
        ) if title else "Tocando.",
    }
    if payload.get("note"):
        # The YouTube foreground ceiling, said while the music is still on.
        spoken += " Deixa o app aberto na tela que eu continuo."

    # TWO DEVICES ARE PLAYING. Said ONCE per listener, ever.
    #
    # The music room is keyed on email, so a phone and an Android TV on the
    # same account both receive the command and both play. The skill cannot
    # address one of them today — there is no per-device field in the control
    # message — so this is stated, never asked: a question it cannot honour
    # would spend a turn and broadcast anyway.
    #
    # Once, because it is a property of the listener's setup, not of this
    # request. Repeating it every time is exactly the verbosity this whole
    # pass exists to remove.
    from hearqa_ai.alexa import memory

    if payload.get("devices") == "multiple" and not await memory.has_been_taught(
        alexa_user_id, "twoDevices"
    ):
        spoken += " Tá tocando nos dois aparelhos."
        memory.mark_taught(alexa_user_id, "twoDevices")

    return _speak(spoken, reprompt=_HELP, card=card)


async def _resolve_user(access_token: str | None) -> tuple[str | None, str | None]:
    """The HearQA `sub` AND `email` behind an Alexa account-linking token.

    Both, because they do different jobs: `sub` keys every per-user partition,
    while `email` is what pins the TV control room (`alexa/tv.py`). Returning
    only the sub would leave TV commands unroutable.

    The token is a Cognito access token issued through the same OAuth2 flow the
    apps use — Login with Amazon is NOT required, verified against the live
    hosted UI (`/oauth2/authorize` 302s, `/oauth2/token` exists).

    TWO THINGS MAKE AN ALEXA TOKEN DIFFERENT FROM A PORTAL ONE, and both were
    rejecting a perfectly good link. Measured live on 2026-08-18: the founder
    completed account linking, the turn arrived `linked: true`, and the skill
    still answered as if nobody was signed in.

    1. IT COMES FROM A DIFFERENT APP CLIENT. Amazon exchanges the OAuth code on
       its own servers, so linking needs a client with a SECRET — a fourth one,
       separate from the deliberately secret-less portal client. `validate_jwt`
       is audience-locked to the portal, so an Alexa token failed the
       `client_id` check and looked identical to no token at all. It is passed
       as an explicit extra audience here, and ONLY here.

    2. IT IS AN ACCESS TOKEN, SO IT CARRIES NO `email`. That is not a detail,
       and it bites TWICE:

         * email is what pins the music room (`music_room_id`), so a sub with
           no email identifies the user and still reaches no device; and
         * `validate_jwt` enforces the PRE-LAUNCH ALLOWLIST on the token's own
           email, and `_maintenance_allowed` returns False for a missing one.

       So the email must be resolved BEFORE validation, not after. Measured
       live on 2026-08-18: the founder's account is on the allowlist
       (`AccessAllowed: true`), the turn arrived correctly linked, and the gate
       still refused it — `user_email: <no-email>` — because the address it
       needed was one HTTP call away and nobody had made it yet. Fetching it
       afterwards, as this function first did, is too late by construction.

       Cognito's `/oauth2/userInfo` returns it, and the Alexa client already
       requests the `email` scope.
    """
    if not access_token:
        return None, None

    settings = get_settings()

    # FIRST, because the allowlist check inside `validate_jwt` reads it.
    email = await _email_from_userinfo(access_token)

    try:
        from hearqa_ai.shared.auth import validate_jwt

        claims = validate_jwt(
            f"Bearer {access_token}",
            extra_audiences=(settings.cognito_alexa_client_id,),
            known_email=email,
        )
    except Exception as exc:
        # An expired or malformed link is the same as no link from here: answer
        # what can be answered anonymously rather than failing the whole turn.
        #
        # THE REASON IS LOGGED. This used to swallow the exception entirely, so
        # a rejected-but-valid token was indistinguishable from an expired one,
        # and the actual cause (a client_id the validator had never been told
        # about) could only be found by reading the validator's source.
        log.info("alexa_token_unusable", error=str(exc)[:160])
        return None, None

    # `claims.email` wins when the token carried one (an id token does); the
    # userInfo answer is the fallback for the access-token case.
    return claims.sub, (claims.email or email)


async def _email_from_userinfo(access_token: str) -> str | None:
    """The signed-in address behind an access token, from Cognito's OIDC
    endpoint.

    `/oauth2/userInfo` is the standard way to turn an access token into profile
    claims, and it is the only way from here: the email is simply not in the
    token. Requires the `email` scope, which the Alexa client already requests.

    Never raises. A failure here costs the ROOM (so playback degrades to the
    "open the app" answer) but must not cost the turn.
    """
    settings = get_settings()
    domain = (settings.cognito_domain or "").strip()
    if not domain:
        return None
    try:
        import httpx

        async with httpx.AsyncClient(timeout=_USERINFO_TIMEOUT_S) as client:
            resp = await client.get(
                f"https://{domain}/oauth2/userInfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            resp.raise_for_status()
            email = (resp.json() or {}).get("email")
    except Exception as exc:  # noqa: BLE001 - never break a turn on this
        log.info("alexa_userinfo_failed", error=str(exc)[:120])
        return None

    if not email:
        log.info("alexa_userinfo_no_email")
        return None
    return str(email)
