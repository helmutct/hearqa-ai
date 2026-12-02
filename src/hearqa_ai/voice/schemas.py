"""Wire shapes for POST /v1/voice/understand.

The response is the whole point of this endpoint, so it is worth being
precise about what each field is for:

- `addressed` replaces the client's wake-phrase matcher. That matcher compared
  a TRANSCRIPT against a hand-written list of spellings ("adi", "ady", "ide",
  and eventually Cyrillic "адже"), which only worked while the transcriber
  happened to pick the right language.

  THERE IS NO WAKE WORD ANY MORE. On a phone the user presses a button to
  talk, and that tap IS the addressing — requiring a name adds a word to every
  sentence for no benefit, and forgetting it meant the command was silently
  discarded. (`hearqa-website` reached the same conclusion independently: its
  `requireName` option has always defaulted to false for tap-started sessions.)
  A wake word is for devices with no buttons, not a screen you just touched.
  `addressed` now means "this capture contains a request" — still needed,
  because a pocket tap or a television reaches this endpoint too.
- `artist` / `title` are the reason this endpoint exists. They must come back
  in the script native to the NAME, not to the sentence around it.
- `query` is what actually goes to search — verb stripped, ready to use.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

# ~12 s of 16 kHz mono PCM16 wrapped as WAV is ~384 KB; base64 inflates by a
# third. 800_000 covers the client's own `MAX_UTTERANCE_MS` ceiling with room
# to spare, and rejects an accidental file dump before any bytes leave the
# Lambda. The video path uses the same guard shape at 25 MB.
MAX_AUDIO_BASE64_LEN = 800_000


class VoiceUnderstandRequest(BaseModel):
    """One captured utterance."""

    audio_base64: str = Field(
        ...,
        min_length=1,
        max_length=MAX_AUDIO_BASE64_LEN,
        description="WAV (16 kHz mono PCM16), base64. A `data:` prefix is tolerated.",
    )
    media_type: str = Field(
        default="audio/wav",
        max_length=40,
        description="MIME type of the clip. Gemini also accepts mp3/ogg/flac/aac.",
    )
    locale: str = Field(
        default="",
        max_length=16,
        description=(
            "The user's APP language, BCP-47. A HINT ONLY, and never applied to "
            "names: it helps disambiguate a command verb, and must not decide "
            "how a proper noun is spelled. Empty is fine."
        ),
    )


class VoiceIntent(BaseModel):
    """What the model understood. Also the Gemini `response_schema`.

    Field descriptions are load-bearing — Gemini reads them as part of the
    schema, so they are written for the model as much as for us.
    """

    addressed: bool = Field(
        default=False,
        description=(
            "True when the audio contains a request we can act on. There is no "
            "wake word: the user pressed a button to talk, so the tap is the "
            "addressing. False only when the capture holds no request at all — "
            "a pocket tap, a silent room, a television."
        ),
    )
    verb: str = Field(
        default="none",
        description=(
            # KEEP THIS SHORT. Gemini reads every field description as part of
            # the schema, so words here compete for attention with the ones
            # that decide how a NAME is transcribed. Measured: a four-line
            # version of this verb description — spelling out when to use
            # 'favorite' and that artist/title/query stay empty — turned
            # "Caetano Veloso" into "Kaitano Veloso" on the corpus, every run.
            # Detailed guidance belongs in the agent prompt; this field
            # enumerates the verbs and stops.
            "The transport action: play, pause, next, previous, stop, "
            "search, favorite, or none. Use 'search' when the user names music "
            "to put on. Use 'favorite' to save the song already playing."
        ),
    )
    artist: str = Field(
        default="",
        max_length=120,
        description=(
            "Performer or band, written in the script and spelling NATIVE TO "
            "THE NAME — never transliterated into the language being spoken. "
            "Empty if no artist was named."
        ),
    )
    title: str = Field(
        default="",
        max_length=200,
        description="Song or album title, in its own native script. Empty if none.",
    )
    query: str = Field(
        default="",
        max_length=250,
        description=(
            "What to search for: the artist and/or title only, with the command "
            "verb removed. Empty if nothing was named."
        ),
    )
    spoken_language: str = Field(
        default="",
        max_length=16,
        description=(
            "BCP-47 language of the SENTENCE (not the names). Telemetry only, "
            "and DO NOT build on it: measured against a Japanese clip with a "
            "pt-BR locale hint, the model reported 'pt-BR'. It echoes the hint "
            "rather than detecting the audio. Harmless because nothing reads "
            "it, and the artist came back correct in the same response — but a "
            "future feature that trusted this field would be wrong roughly "
            "whenever the user's app language differs from what they speak, "
            "which is exactly the case this whole endpoint exists to serve."
        ),
    )
    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="0-1. Low when the audio was unclear or the request truncated.",
    )
    # TWO DIFFERENT SILENCES USED TO LOOK THE SAME.
    #
    # `addressed=false` meant BOTH "a pocket tap, a television, nobody talking
    # to us" AND "a real request this six-verb vocabulary cannot express" — the
    # prompt says "no request at all" in one place and "no MUSIC request" in
    # another, which is the ambiguity itself. Collapsing them is why asking the
    # music app "what does my contract say?" fell through to a music search and
    # looked for the words on YouTube.
    #
    # This field separates them so the caller can escalate the second case to
    # the tool loop and stay silent on the first. It is deliberately NOT a new
    # verb: the verb list is the transport vocabulary, and adding a non-verb to
    # it would invite the model to return it for ordinary playback asks.
    #
    # SHORT ON PURPOSE. This file already records that a four-line field
    # description turned "Caetano Veloso" into "Kaitano Veloso" — every word
    # here competes for attention with the ones that decide how a NAME is
    # transcribed.
    other_request: bool = Field(
        default=False,
        description=(
            "True when the speaker asked for something real that is not music "
            "playback — a question, their documents, TV, the news. Keep "
            "addressed=false for a room that was not talking to us."
        ),
    )


class VoiceUnderstandResponse(BaseModel):
    """The intent plus timing, mirroring the video path's latency reporting."""

    intent: VoiceIntent
    gemini_latency_ms: int = Field(default=0, ge=0)
    understood: bool = Field(
        default=True,
        description=(
            "False when the model's reply could not be parsed at all, so the "
            "intent below is an empty default rather than a real reading. "
            "WITHOUT THIS THE TWO ARE INDISTINGUISHABLE: an unparseable "
            "response degrades to `addressed=false`, which is exactly what "
            "genuinely overheard speech produces, so the client silently "
            "discards a command the user really did speak. A truncated reply, "
            "a safety block, or a misconfigured model all land here."
        ),
    )


class VoiceAskRequest(BaseModel):
    """A spoken ask the six transport verbs cannot express.

    Reached only when `/v1/voice/understand` returned `other_request=true` — so
    the fast path keeps answering "next", "pause" and "play X" at its current
    latency and cost, and this pays for a tool loop only when there is something
    a tool could actually do.

    TEXT, NOT AUDIO, and deliberately: the utterance has ALREADY been read once,
    by the model that set `other_request`. Re-uploading the WAV would pay for the
    same audio twice and risk two different readings of one sentence — the
    client sends the `query` that model returned, in the speaker's own words.
    """

    query: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="What the speaker asked, as `/v1/voice/understand` read it.",
    )
    locale: str = Field(
        default="",
        max_length=16,
        description="The app's UI language, so the reply comes back in it.",
    )


class VoiceAskResponse(BaseModel):
    """What Adi answered, and anything the client must now do.

    `actions` is a LIST because one ask can legitimately drive more than one —
    look something up, then play what was found. The music client already knows
    how to render these envelopes; they are the same shapes the chat surface
    receives over SSE.
    """

    reply: str = Field(default="", description="Spoken/displayed answer. May be empty.")
    actions: list[dict] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)
    latency_ms: int = Field(default=0, ge=0)
