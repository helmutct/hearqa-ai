"""Amazon Polly Neural TTS client.

Wraps the boto3 SynthesizeSpeech call into an async stream that the
FastAPI endpoint chunks back to the browser. The user's locale picks a
Polly Neural voice via LOCALE_TO_POLLY_VOICE; an explicit voice can
override (e.g., when the user picks a male alt in Settings → Your Adi).

Why sync boto3 instead of aioboto3 here
---------------------------------------
Polly's SynthesizeSpeech response is a binary stream that's already
small (≤ 100 KB for a 3-sentence reply). We chunk it back via
``StreamingResponse`` so the browser starts playback while the rest
arrives. aioboto3 wraps the same call asynchronously but doesn't change
the wire latency (Polly is fast). We use the synchronous client in a
threadpool so the Lambda event loop isn't blocked.

Voice mapping (per .research/findings.md §5)
--------------------------------------------
- en → Joanna   (Matthew = male alt; NewsCaster style available)
- pt → Camila   (Thiago = male alt)
- es → Lupe     (Pedro = male alt)
- fr → Lea      (Mathieu = male alt)
- de → Vicki    (Daniel = male alt)
- ja → Kazuha   (Tomoko = alt)
- ko → Seoyeon  (only neural voice)
- hi → Kajal    (only neural voice)
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final

import boto3
from botocore.exceptions import ClientError

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class PollyVoice:
    """A Polly Neural voice. ``voice_id`` is the boto3 VoiceId; ``language_code``
    is the locale token Polly expects (e.g., ``pt-BR``)."""

    voice_id: str
    language_code: str
    engine: str = "neural"


LOCALE_TO_POLLY_VOICE: Final[dict[str, PollyVoice]] = {
    "en": PollyVoice(voice_id="Joanna", language_code="en-US"),
    "pt": PollyVoice(voice_id="Camila", language_code="pt-BR"),
    "es": PollyVoice(voice_id="Lupe", language_code="es-US"),
    "fr": PollyVoice(voice_id="Lea", language_code="fr-FR"),
    "de": PollyVoice(voice_id="Vicki", language_code="de-DE"),
    "ja": PollyVoice(voice_id="Kazuha", language_code="ja-JP"),
    "ko": PollyVoice(voice_id="Seoyeon", language_code="ko-KR"),
    "hi": PollyVoice(voice_id="Kajal", language_code="hi-IN"),
}

DEFAULT_VOICE: Final[PollyVoice] = LOCALE_TO_POLLY_VOICE["en"]
DEFAULT_OUTPUT_FORMAT: Final[str] = "mp3"
DEFAULT_SAMPLE_RATE: Final[str] = "24000"  # neural voices support 8000/16000/22050/24000


class SynthesisError(RuntimeError):
    """Raised when Polly returns an error or the response can't be read."""


def _client():
    # The Lambda execution role already has polly:SynthesizeSpeech granted
    # via Terraform (Wave 6.2). No explicit credentials needed.
    return boto3.client("polly")


def voice_for_locale(locale: str | None, override: str | None = None) -> PollyVoice:
    """Pick a Polly Neural voice for the user's locale, with an optional override.

    Locale is expected as a 2-letter code (``en`` / ``pt`` / etc.) — we don't
    distinguish ``pt-BR`` from ``pt-PT`` at the call site. Override is the
    raw Polly VoiceId; we look up its language_code from the registry or
    fall back to the locale's default language_code.
    """
    base = LOCALE_TO_POLLY_VOICE.get((locale or "en").split("-")[0].lower(), DEFAULT_VOICE)
    if not override or override == base.voice_id:
        return base
    # Override means caller picked a specific Polly VoiceId. Keep the
    # locale's language_code (Polly maps VoiceId → language internally too,
    # but we set it explicitly so the SSML lexicon resolves correctly).
    return PollyVoice(voice_id=override, language_code=base.language_code, engine="neural")


def _synthesize_blocking(text: str, voice: PollyVoice, ssml: bool) -> bytes:
    try:
        client = _client()
        response = client.synthesize_speech(
            Text=text,
            TextType="ssml" if ssml else "text",
            OutputFormat=DEFAULT_OUTPUT_FORMAT,
            SampleRate=DEFAULT_SAMPLE_RATE,
            VoiceId=voice.voice_id,
            LanguageCode=voice.language_code,
            Engine=voice.engine,
        )
    except ClientError as exc:
        raise SynthesisError(f"Polly SynthesizeSpeech failed: {exc}") from exc
    stream = response.get("AudioStream")
    if stream is None:
        raise SynthesisError("Polly response had no AudioStream")
    buf = io.BytesIO()
    while True:
        chunk = stream.read(4096)
        if not chunk:
            break
        buf.write(chunk)
    return buf.getvalue()


async def synthesize_speech_stream(
    text: str,
    voice: PollyVoice,
    *,
    ssml: bool = False,
    chunk_size: int = 16 * 1024,
) -> AsyncIterator[bytes]:
    """Synthesize ``text`` via Polly and yield mp3 chunks asynchronously.

    Polly's response is small enough that we synthesize fully in a
    threadpool then re-chunk. Keeps the Lambda event loop responsive and
    matches FastAPI's StreamingResponse expectations.
    """
    if not text.strip():
        return
    audio = await asyncio.to_thread(_synthesize_blocking, text, voice, ssml)
    log.info(
        "polly_synthesized",
        voice=voice.voice_id,
        chars=len(text),
        bytes=len(audio),
        ssml=ssml,
    )
    # Re-chunk into 16 KB segments so playback starts fast.
    view = memoryview(audio)
    for offset in range(0, len(view), chunk_size):
        yield bytes(view[offset:offset + chunk_size])
