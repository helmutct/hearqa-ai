"""L4 — a one-line "what this channel shows" description for NO-EPG channels, so a
guide-less channel is never just a bare name (the worse-than-a-glance case).

A channel BRAND / network name ("Telecine Pipoca", "TNT", "BBC News", "Cartoon Network")
implies the same content for everyone, so we LLM each DISTINCT normalized name ONCE per
language and cache it GLOBALLY forever — exactly the size-aware lever as the genre
classifier. Cost scales with distinct channel-NAMES × languages, not channels × users ×
refreshes; and because it's served LAZILY (only the channel the user RESTS on), it's
bounded by what someone actually looks at. INTERNATIONAL: the sentence is generated in the
user's app language (the founder's concern — never one hardcoded market).
"""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.iptv.charset import fold_text
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_items, put_items, ttl_attrs

log = get_logger(__name__)

DESC_VERSION = 1            # bump to re-generate all descriptions (prompt/logic change)
_PK = "IPTV#CHANDESC"
_TTL = 180 * 86400
_BATCH = 40

# App-locale → the language NAME the model writes in. Covers all 8 product locales.
_LANGS = {
    "en": "English", "pt": "Portuguese", "es": "Spanish", "hi": "Hindi",
    "ja": "Japanese", "ko": "Korean", "fr": "French", "de": "German",
}

_PROMPT = """\
You write ONE short sentence (max ~12 words) describing what a TV channel shows, from its
NAME alone. Channel names arrive in ANY language — judge by the brand / network / genre the
name implies, not the spelling. WRITE THE SENTENCE IN {LANG}. If the name is too generic or
opaque to tell (a bare number, random letters), return an EMPTY description rather than guess.
Illustrative:
  "Telecine Pipoca" -> blockbuster & feel-good movies
  "BBC News" -> UK and world news, live
  "Cartoon Network" -> kids' cartoons and animation
  "ESPN" / "Premiere" -> live sports and highlights
  "Discovery" -> documentaries on science, nature and people
For each input return {name, description}, preserving the name EXACTLY."""


class _One(BaseModel):
    name: str = Field(description="the input channel name, verbatim")
    description: str = ""


class _Result(BaseModel):
    items: list[_One]


@lru_cache(maxsize=8)
def _agent(lang_name: str) -> Agent:
    s = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=s.bedrock_tier1_model_id),
        system_prompt=_PROMPT.replace("{LANG}", lang_name),
        output_type=_Result,
        model_settings={"temperature": 0.2},
    )


def _key(folded: str, loc: str) -> str:
    return f"{DESC_VERSION}#{loc}#{folded}"


async def describe_channels(names: list[str], locale: str | None) -> dict[str, str]:
    """``{channel_name: one_line_description}`` in the user's language. Global-cache first
    (keyed folded-name + locale), LLM only the uncached residual, persist forever — empty
    descriptions are cached too (negative), so an opaque name isn't re-asked. Best-effort:
    never raises; on LLM failure a name simply has no description (the card shows name+genre)."""
    loc = (locale or "en").strip().lower()[:2]
    lang_name = _LANGS.get(loc, "English")
    distinct = [n for n in dict.fromkeys((n or "").strip() for n in names) if n]
    if not distinct:
        return {}
    folded = {n: fold_text(n) for n in distinct}
    try:
        cached = await get_items([(_PK, _key(folded[n], loc)) for n in distinct])
    except Exception:
        cached = {}

    out: dict[str, str] = {}
    todo: list[str] = []
    for n in distinct:
        row = cached.get((_PK, _key(folded[n], loc)))
        if row is not None:
            d = str(row.get("desc") or "")
            if d:
                out[n] = d
        else:
            todo.append(n)

    if todo:
        writes: list[dict[str, Any]] = []
        for i in range(0, len(todo), _BATCH):
            chunk = todo[i:i + _BATCH]
            try:
                r = await _agent(lang_name).run("CHANNELS:\n" + "\n".join(chunk))
                by = {o.name: (o.description or "").strip() for o in r.output.items}
            except Exception:
                log.warning("chandesc_llm_failed", exc_info=True)
                by = {}
            for n in chunk:
                d = by.get(n, "")
                if d:
                    out[n] = d
                # Cache the result (incl. empty → negative) so we never re-ask this name+locale.
                writes.append({"PK": _PK, "SK": _key(folded[n], loc),
                               "desc": d,
                               # The ONLY attribute DynamoDB evicts on.
                               **ttl_attrs(int(time.time()) + _TTL)})
        try:
            await put_items(writes)
        except Exception:
            log.warning("chandesc_cache_write_failed", exc_info=True)
    return out
