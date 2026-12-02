"""FastAPI router for `/v1/tts/*` — Adi voice conversation mode (Wave 6.2).

The browser plays the streamed mp3 from `useVoiceOutput` /
`VoiceOutputPlayer` as soon as the first bytes arrive. Keeps perceived
latency to ~300-500 ms for a 3-sentence reply (Polly synthesis + chunked
HTTP delivery dominate).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.usage import report_audio_usage
from hearqa_ai.tts.polly import (
    LOCALE_TO_POLLY_VOICE,
    SynthesisError,
    synthesize_speech_stream,
    voice_for_locale,
)

router = APIRouter(prefix="/v1/tts", tags=["tts"])
log = get_logger(__name__)

# Reasonable upper bound — keeps a misbehaving client from synthesising
# whole-essay text by mistake. Voice replies are designed to be ≤ ~400
# chars per the voice prompt block; allow 2 KB headroom for unusual
# locales (Hindi devanagari can be 1.5–2× the byte count of Latin).
MAX_INPUT_CHARS: int = 2000


class SynthesizeRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=MAX_INPUT_CHARS)
    """The text to synthesize. Plain text by default; set ssml=True if the
    input already contains SSML tags."""
    locale: str | None = Field(default=None, max_length=8)
    """ISO 639-1 (2-letter) locale code, lowercased. Drives voice selection
    via LOCALE_TO_POLLY_VOICE. Defaults to English when None."""
    voice: str | None = Field(default=None, max_length=64)
    """Optional Polly VoiceId override (e.g., "Matthew", "Thiago"). When
    None we use the locale's default voice."""
    ssml: bool = False
    """When True, ``text`` is treated as SSML. The voice prompt block
    encourages SSML pauses for clarity; the frontend voiceShortener
    decides whether to send plain text or wrapped SSML."""


@router.get("/voices")
async def list_voices(user_sub: str = Depends(get_user_sub)) -> dict[str, list[dict[str, str]]]:
    """List the locale → default-voice mapping for Settings → Your Adi.

    Auth-required so anonymous traffic can't sniff the supported voice
    set. Returns voice_id + language_code so the frontend doesn't need
    to hardcode Polly's catalog.
    """
    _ = user_sub
    return {
        "locale_voices": [
            {"locale": k, "voice_id": v.voice_id, "language_code": v.language_code}
            for k, v in LOCALE_TO_POLLY_VOICE.items()
        ],
    }


@router.post("/synthesize")
async def synthesize(
    req: SynthesizeRequest,
    user_sub: str = Depends(get_user_sub),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> StreamingResponse:
    """Stream synthesized audio chunks for ``req.text``.

    Auth: requires a valid Cognito JWT (matches /v1/chats/* pattern).
    Cost guard: Polly is char-priced, so each synth bills the profit-guard
    via report_audio_usage (Java's recordAudioSpend → daily/monthly $
    ceilings). Per-call chars are bounded by MAX_INPUT_CHARS; this closes
    the frequency gap so voice-heavy use can't escape the budget.
    """
    voice = voice_for_locale(req.locale, req.voice)
    log.info(
        "tts_synthesize_request",
        user_sub=user_sub[:8],  # truncated for log privacy
        locale=req.locale,
        voice=voice.voice_id,
        chars=len(req.text),
        ssml=req.ssml,
    )
    # Bill the char spend up front (Polly charges on submitted text). Done
    # before streaming so it can't be skipped by a client disconnect mid-audio;
    # best-effort + a single ~Java round-trip, negligible vs synthesis latency.
    await report_audio_usage(authorization, len(req.text))

    async def stream():
        try:
            async for chunk in synthesize_speech_stream(req.text, voice, ssml=req.ssml):
                yield chunk
        except SynthesisError as exc:
            log.error("tts_synthesize_failed", error=str(exc))
            # Once the stream has started we can't return a JSON error;
            # the chunked body just ends short. The browser side surfaces
            # a friendly toast.
            return

    return StreamingResponse(
        stream(),
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "no-store",
            "X-TTS-Voice": voice.voice_id,
            "X-TTS-Locale": voice.language_code,
        },
    )
