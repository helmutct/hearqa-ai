"""Amazon Polly TTS integration for Adi voice conversation mode (Wave 6.2).

Per .research/findings.md voice-AI best practices:
  - ≤ 20 words per sentence, 1–3 sentences per turn
  - Contractions; written-the-way-you'd-say-it
  - No URLs, code blocks, markdown
  - SSML <break/> for pauses, prosody rate="slow" for phone numbers
  - "send full to chat" handoff for long content

The TTS router exposes a single endpoint, ``POST /v1/tts/synthesize``,
that streams audio (mp3 chunks) back to the browser. Voice selection is
locale-driven via LOCALE_TO_POLLY_VOICE; the user can override per call.

Cost guard: hooks into the existing AI budget guard (50k chars / user /
month for voice synthesis). Exact cap finalised post-launch.
"""

from hearqa_ai.tts.polly import (
    LOCALE_TO_POLLY_VOICE,
    PollyVoice,
    SynthesisError,
    synthesize_speech_stream,
)
from hearqa_ai.tts.voice_prompt import VOICE_OUTPUT_GUIDANCE_BLOCK

__all__ = [
    "LOCALE_TO_POLLY_VOICE",
    "VOICE_OUTPUT_GUIDANCE_BLOCK",
    "PollyVoice",
    "SynthesisError",
    "synthesize_speech_stream",
]
