"""Nova-Micro "play X" extractor — the LLM residual behind the heuristic gate.

Only called for the AMBIGUOUS tail the regex heuristic can't read (natural or
non-English phrasing: "coloca um pagode", "pon algo de jazz", "Beatles please").
Same shape as the genre classifier this codebase already had — a cached-forever,
temperature-0, structured-output
Nova-Micro agent — so cost is one tiny call per NEW distinct phrasing and $0 after
(the intent_cache dedups by folded utterance). Judges by MEANING, any language.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_VALID_KINDS = {"music", "movie", "live_tv", "sports", "podcast", "audiobook"}

_PROMPT = """\
You read ONE short thing a user said to a media assistant and decide if it's a
request to PLAY something, in ANY language (English, Portuguese, Spanish, French,
German, Japanese, Korean, Hindi…). Judge by MEANING, not exact words.

Return:
  - is_play: true if the user wants to START playing/listening/watching something
    now (e.g. "coloca um pagode", "pon algo de jazz", "Beatles please", "put the
    game on", "流して"). false for a general question, chit-chat, or a request for
    SUGGESTIONS.
  - query: the thing to play, cleaned of the command verb — "coloca um pagode" →
    "pagode", "play Bohemian Rhapsody" → "Bohemian Rhapsody", "watch the Lakers
    game" → "Lakers". Empty if is_play is false.
  - kind: one of music | movie | live_tv | sports | podcast | audiobook — or "" if
    unclear.
  - continuous: true ONLY for an open-ended music STATION / "some music" / a bare
    genre or mood ("play some jazz", "coloca um pagode"); false for a specific song,
    show, film, or game ("play Bohemian Rhapsody", "watch the Lakers game").
  - is_recommendation: true if they're asking for SUGGESTIONS ("recommend a horror
    movie", "que filme eu assisto?") rather than commanding playback. When true,
    is_play must be false."""


class _PlayExtract(BaseModel):
    is_play: bool = False
    query: str = Field(default="")
    kind: str = Field(default="")
    continuous: bool = False
    is_recommendation: bool = False


def _agent() -> Agent:
    """The intent model, on whatever provider `AI_PROVIDER` selects.

    WAS PINNED TO BEDROCK, and that is not a detail: production runs
    `AI_PROVIDER=groq`, so every call raised and `extract_play_llm` returned
    `None`. Nothing broke loudly — the caller falls back to a heuristic — so
    the model half of intent detection had simply stopped existing. Found by
    deploying the station router and watching "samba" still answer like a
    title, with no error in the logs.

    `tier1_agent` caches per (provider, model, prompt, output type), so the
    `lru_cache` this replaces is not lost — and the cache is now keyed on the
    provider, which the old one was not.
    """
    from hearqa_ai.shared.agents import tier1_agent

    return tier1_agent(system_prompt=_PROMPT, output_type=_PlayExtract)


async def extract_play_llm(utterance: str) -> dict | None:
    """``{is_play, query, kind, continuous, is_recommendation}`` or None on any error
    (caller falls back to the heuristic — voice never wedges on an LLM blip)."""
    try:
        res = await _agent().run(utterance)
        o = res.output
    except Exception:
        log.warning("intent_llm_extract_failed", exc_info=True)
        return None
    kind = o.kind if o.kind in _VALID_KINDS else ""
    return {
        "is_play": bool(o.is_play),
        "query": (o.query or "").strip(),
        "kind": kind or None,
        "continuous": bool(o.continuous),
        "is_recommendation": bool(o.is_recommendation),
    }
