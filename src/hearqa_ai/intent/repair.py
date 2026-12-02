"""Recover a name a speech recogniser heard in the wrong language.

WHAT THIS IS FOR
================
Every non-audio voice path hands us TEXT, not sound — Alexa most of all, since
a skill never receives the audio. A recogniser tuned to one language writes a
foreign name as whatever it resembled in its own: "põe Chitãozinho" becomes
"poi shitao zinho". `voice/agent.py` documents the extreme case, where Whisper
heard Portuguese correctly and wrote it in Cyrillic.

This reads the text back PHONETICALLY and proposes the real name.

WHY IT IS ADDITIVE AND NEVER A REPLACEMENT — the measurement that decides the
whole design. Run over 40 REAL production queries from the resolution index,
all of them already correct, an earlier prompt:

    left unchanged   55%
    REWRITTEN        25%      "sufoco alcione" -> "Sufjan Stevens"
    emptied          20%

A quarter of working input broken. So a repair may only ever be OFFERED
alongside the user's own words, never substituted for them.

WHY IT RIDES THE `alternatives` CHANNEL RATHER THAN A NEW ONE
=============================================================
`search.py` already has a field for precisely this shape of guess — "a
recogniser's other guesses at the same sound" — and treats it with the right
suspicion. Delivered there, a repair:

  * becomes `source="phonetic"` in `build_parse_set`, so it reaches the FREE
    index lookup (one BatchGet regardless of width) and is EXCLUDED from the
    paid fan-out, where "letting one win the PAID slot is how 100 YouTube units
    get spent on 'pinque floid'";
  * cannot displace the verbatim reading, which `parse.py` guarantees is
    always a candidate: "a model can only ADD readings here; it can never
    remove the safe one".

Verified: `build_parse_set("toca shitao zinho", alternatives=["Chitãozinho"])`
yields the repair as `phonetic`, and the paid query stays "shitao zinho".

So this module needs no new `ParseSource` and no change to the trust filter —
the existing tiering is exactly right, and reusing it means a wrong repair
costs nothing rather than costing quota.
"""

from __future__ import annotations

import json

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.agents import ProviderUnavailable

log = get_logger(__name__)

#: Wire cap on `alternatives` is 5 and a recogniser may already have filled
#: some. Two repairs is enough to carry a first and second reading without
#: crowding out the recogniser's own hypotheses, which are better evidence.
MAX_REPAIRS = 2

#: Below this a "name" is too short to sound like anything in particular, and
#: the model's guess is closer to a coin flip than a reading.
MIN_INPUT_LEN = 4

_PROMPT = """A speech recogniser tuned to ONE language heard a MUSIC ARTIST or
SONG name from ANOTHER language, and wrote what the sound resembled in its own
language. Read the text PHONETICALLY — sound it out — and return the real name.

RULES:
- The result MUST sound like the input when spoken. "Poison" does not sound
  like "shitao zinho". Returning nothing is better than a wrong guess.
- Write it in the name's OWN native spelling, with its diacritics.
- If the text ALREADY looks like a real name, return it unchanged as the first
  guess.
- If nothing plausibly sounds like it, return an empty list.

Reply with ONLY this JSON, no preamble: {"guesses":["most likely","second"]}"""


def _parse_guesses(raw: str) -> list[str]:
    """Read the model's JSON, tolerating the fences it sometimes adds."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1] if "```" in text[3:] else text[3:]
        text = text.removeprefix("json").strip()
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return []
    guesses = parsed.get("guesses") if isinstance(parsed, dict) else None
    if not isinstance(guesses, list):
        return []
    out: list[str] = []
    for g in guesses:
        if isinstance(g, str) and g.strip():
            out.append(g.strip()[:120])
    return out


async def repair_readings(text: str, *, locale: str = "") -> list[str]:
    """Phonetic re-readings of `text`, most likely first. Never raises.

    Returns [] on anything unusual — an empty input, a model error, a rate
    limit. A repair is an OPTIONAL extra reading, so failing to produce one
    must cost the caller nothing: the user's own words are already the primary
    reading and always survive.
    """
    cleaned = (text or "").strip()
    if len(cleaned) < MIN_INPUT_LEN:
        return []

    try:
        # Imported lazily: callers that never repair should not pay the model
        # client's import cost, and this path is the exception rather than the
        # rule on every surface except a transcript-only one.
        import asyncio

        from google.genai import types

        from hearqa_ai.config import get_settings
        from hearqa_ai.video.vertex_client import get_vertex_client

        settings = get_settings()
        client = get_vertex_client()
        prompt = f"{_PROMPT}\n\nLocale: {locale or 'unknown'}\nRecogniser wrote: {cleaned!r}"
        response = await asyncio.wait_for(
            asyncio.to_thread(
                client.models.generate_content,
                model=settings.vertex_voice_model_id,
                contents=[types.Content(role="user", parts=[types.Part.from_text(text=prompt)])],
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    # 800, not 200: at 200 the model spent its budget on "Here
                    # is the JSON requested:" and returned an empty body, which
                    # measured as "the model found nothing" and was really a
                    # truncation. Measured, not guessed.
                    max_output_tokens=800,
                    response_mime_type="application/json",
                ),
            ),
            timeout=6.0,
        )
    except (TimeoutError, ProviderUnavailable):
        return []
    except Exception as exc:  # noqa: BLE001 - a repair must never break a search
        log.warning("repair_failed", error=f"{type(exc).__name__}")
        return []

    guesses = _parse_guesses(getattr(response, "text", "") or "")

    # DROP AN ECHO OF THE INPUT. When the text is already a real name the model
    # is told to return it unchanged — correct, and useless as an alternative,
    # because `build_parse_set` already has the verbatim reading. Passing it
    # again would only consume one of the five wire slots.
    folded = cleaned.casefold()
    out = [g for g in guesses if g.casefold() != folded]

    log.info("repair", chars=len(cleaned), proposed=len(out))
    return out[:MAX_REPAIRS]
