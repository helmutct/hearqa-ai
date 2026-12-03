"""Understand a spoken music command — straight from the audio.

WHY THERE IS NO TRANSCRIPT IN THE MIDDLE
========================================
This path used to be: microphone → Whisper → text → wake-phrase match →
verb table → search. It failed on a real device in a way that no amount of
tuning could fix.

    "Adi, toca Raul Seixas"
      language pinned to the device locale (en-US) -> "Okay, so there's no change."
      language auto-detected                       -> "Адже то ка Раул Сейшас"

The second one is the diagnosis. Whisper heard every phoneme correctly and
then decided the language was Russian, writing Portuguese in Cyrillic. The
audio was clean (RMS -22 dBFS, peak 0.89) — nothing was wrong with the
microphone.

The cause is structural, and visible in Whisper's own source: every clip is
padded to a 30-second window (`CHUNK_LENGTH = 30`) and the language is chosen
by `max(probs, key=probs.get)` — an argmax over ~99 languages with NO
confidence floor. A 3.3-second command is ~11 % signal and ~89 % zeros. Groq's
model card puts the usable floor at 10 seconds; we run at a third of it.

But the deeper problem is that a transcript cannot REPRESENT what was said.
An utterance has two linguistic natures: the verb is language-bound ("toca"
is Portuguese, "play" is English) while the proper noun is not — "Pink Floyd"
is "Pink Floyd" in every language, and a Brazilian listener does not only
listen to Brazilian music. Whisper emits ONE language token per window and
decodes everything in that script, so it must get one of the two wrong.

A multimodal model has no such constraint. It reads the audio and returns the
verb and the name separately, each in its own script.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import time

from google.genai.types import Content, GenerateContentConfig, Part

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable, ValidationError
from hearqa_ai.video.vertex_client import get_vertex_client
from hearqa_ai.voice.schemas import (
    VoiceIntent,
    VoiceUnderstandRequest,
    VoiceUnderstandResponse,
)

log = get_logger(__name__)


# The instruction that carries this entire design. Every other line is
# scaffolding; this one is the reason the endpoint exists.
_PROMPT = """You are the voice front-end of a music player. The user speaks one short command.

CRITICAL RULE — PROPER NOUNS HAVE NO LANGUAGE.
Write artist and song names in the script and spelling NATIVE TO THE NAME ITSELF.
Never transliterate a name into the language of the sentence around it.
  - "toca pink floyd"      (Portuguese verb, British band)  -> artist "Pink Floyd", never "Pinque Floid"
  - "play chitaozinho"     (English verb, Brazilian artist) -> artist "Chitãozinho", with its real diacritics
  - a Russian speaker asking for Pink Floyd still gets "Pink Floyd", never "Пинк Флойд"

THE VERB AND THE NAME MAY BE IN DIFFERENT LANGUAGES. Never assume they match.
Understand the command in whatever language it was spoken; leave the name alone.

THERE IS NO WAKE WORD. The user pressed a button to talk to you, so the tap IS
the addressing. Set addressed=true whenever the audio contains a request you
can act on, whether or not any name was spoken.
  - "toca Raul Seixas"      -> addressed=true   (no name needed)
  - "Adi, toca Raul Seixas" -> addressed=true, artist "Raul Seixas"

"ADI" IS NEVER PART OF A NAME. Users say it out of habit, and it may sound like
Ady, Addy, Ade, Ardy or run into the next word. Wherever it appears, DROP it —
it must never reach artist, title or query.
  - "Adi, play Zemfira"  -> artist "Zemfira",  NEVER "Ardy Zemfira"
  - "Ady toca Pink Floyd" -> artist "Pink Floyd", NEVER "Ady Pink Floyd"
Set addressed=false only when the audio contains no request at all — see NOT
EVERY CAPTURE below. That case still matters: a pocket tap, a silent room, or a
television all reach this endpoint.

VERBS: use pause / next / previous / stop for transport control. Use "search"
when the user names music to put on. Use "play" only for resuming what is
already loaded, never for "play <name>" — that is a search.

Use "favorite" when the user wants to KEEP what is playing — "like this",
"save this song", "I love this one", "add this to my favourites". It acts on
the current track, so artist, title and query stay EMPTY.

query = EXACTLY the artist and title fields joined by a space, and nothing
else. If artist is "Chitãozinho" and title is empty, query is "Chitãozinho" —
never "Chitãozinho In Hell", never a genre, never a word the speaker did not
say. If both are empty, query is empty.

NOT EVERY CAPTURE IS A COMMAND. The button can be pressed by accident, and the
microphone hears the whole room. Ordinary conversation, a television, someone
reading aloud — none of it is a request. When the audio contains no request at
all, return addressed=false, verb="none", and EMPTY artist, title and query.
  - "I think the weather is nice today" -> addressed=false, verb "none", ALL fields empty
An empty answer for overheard speech is the CORRECT answer, not a failure.

A REQUEST THAT IS NOT MUSIC IS STILL A REQUEST. Someone may ask this microphone
something these verbs cannot express — a question, their own documents, what is
on television, the news. That is NOT overheard speech, and answering it with
silence is wrong: it is handled elsewhere. Set addressed=true, verb="none",
other_request=true, and put what they asked, in their own words, in query.
  - "what does my contract say?"     -> addressed=true, verb "none", other_request=true
  - "what's on TV tonight?"          -> addressed=true, verb "none", other_request=true
  - "who won the game yesterday?"    -> addressed=true, verb "none", other_request=true
The line is whether someone was TALKING TO THE APP, not whether we can serve it.

TRANSCRIBE ONLY. NEVER COMPLETE, SUGGEST OR GUESS.
Return only words the speaker actually said. Do NOT add a song title just
because the artist is famous for it. Do NOT fill an empty field to be helpful.
  - "toca Raul Seixas"  -> artist "Raul Seixas", title "" (NOT "Ouro de Tolo")
  - "play Pink Floyd"   -> artist "Pink Floyd",  title "" (NOT "Wish You Were Here")
An invented title plays the WRONG SONG loudly across the room, and the listener
has to walk to the device to stop it. An empty field costs nothing.

If the audio is unclear, or the sentence is cut off before the name, return
empty strings and a low confidence."""


def _decode_audio(payload: str) -> bytes:
    """Base64 → bytes, with a 422 rather than a confusing upstream 5xx.

    Mirrors `video/agent.py::_decode_video`, including the `data:` prefix
    tolerance — browsers produce that shape readily and it is not an error.
    """
    cleaned = payload.strip()
    if cleaned.startswith("data:") and ";base64," in cleaned:
        cleaned = cleaned.split(";base64,", 1)[1]
    try:
        decoded = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(f"audio_base64 is not valid base64: {exc}") from exc
    if not decoded:
        raise ValidationError("audio_base64 decoded to zero bytes")
    return decoded


async def understand_voice(req: VoiceUnderstandRequest) -> VoiceUnderstandResponse:
    """One utterance in, one structured intent out."""
    settings = get_settings()
    # ⚠️ A REGIÃO VEM JUNTO COM O MODELO. `vertex_voice_model_id` é 3.x, e os
    # 3.x só respondem em `global` — sem esta location o cliente cairia em
    # `google_region` (us-central1) e daria 404 em TODA chamada de voz.
    client = get_vertex_client(settings.vertex_voice_location or None)
    audio = _decode_audio(req.audio_base64)

    config = GenerateContentConfig(
        # Zero temperature: this is extraction, not generation. A creative
        # reading of "toca raul seixas" is never what anyone wants.
        temperature=0.0,
        max_output_tokens=512,
        response_mime_type="application/json",
        response_schema=VoiceIntent,
    )

    prompt = _PROMPT
    if req.locale:
        # A HINT for the verb, explicitly fenced off from the names. Without
        # the second sentence a locale hint is exactly the bug this endpoint
        # was built to remove.
        prompt = (
            f"{_PROMPT}\n\nThe user's app language is {req.locale}. Use that only to "
            "help interpret the command VERB. It must NOT influence how any "
            "artist or title is spelled."
        )

    content = Content(
        # Gemini requires an explicit role; omitting it returns 400. Learned
        # the hard way on the video path (see its comment).
        role="user",
        parts=[
            Part.from_bytes(data=audio, mime_type=req.media_type),
            Part.from_text(text=prompt),
        ],
    )

    start = time.monotonic()
    try:
        # google-genai 2.x is synchronous; keep it off the event loop.
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=settings.vertex_voice_model_id,
            contents=content,
            config=config,
        )
    except Exception as exc:
        log.exception("voice_understand_failed")
        raise UpstreamUnavailable(
            f"Voice understanding failed: {type(exc).__name__}",
        ) from exc
    latency_ms = int((time.monotonic() - start) * 1000)

    raw = response.text or ""
    understood = True
    try:
        intent = VoiceIntent.model_validate_json(raw)
    except Exception:
        understood = False
        # DEGRADE, DO NOT 5xx. A schema violation means we did not understand
        # this utterance — which is a normal outcome for a cough or a
        # half-sentence, not a server fault. `addressed=false` is the honest
        # answer and the client already treats it as "not for us".
        log.warning("voice_intent_unparseable", raw=raw[:200])
        intent = VoiceIntent()

    log.info(
        "voice_understand",
        addressed=intent.addressed,
        verb=intent.verb,
        spoken_language=intent.spoken_language,
        has_query=bool(intent.query),
        understood=understood,
        latency_ms=latency_ms,
    )
    return VoiceUnderstandResponse(
        intent=intent, gemini_latency_ms=latency_ms, understood=understood
    )
