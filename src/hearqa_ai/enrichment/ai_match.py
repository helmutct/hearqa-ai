"""AI tail-matcher — the OPTIONAL Tier-2 after deterministic normalize+search.

When a messy title defeats the cheap path (release groups, transliteration,
weird punctuation), ONE Nova-Micro call extracts a clean {title, year} to retry
the TMDB search. Same shape as `chats/titler.py` (and as the EPG matcher this
codebase had before 2026-12): cheapest
model, temperature 0, structured output, best-effort. Platform budget, NOT user
quota (it's a shared, globally-cached enrichment task — not a chat turn). The
CALLER gates it (only on low deterministic confidence) and the GLOBAL cache means
a title is ever cleaned at most once across the whole user base.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# --- Tier-2: LLM-as-JUDGE over TMDB candidates -------------------------------
# Far more robust than regex+threshold for the hard tail: an LLM knows
# "O Poderoso Chefão" = The Godfather, ignores taglines/quality tags, handles
# sequels, and rejects junk — picking from a SHORTLIST so it can't hallucinate a
# title that doesn't exist. One cheap Nova-Micro call, globally cached.

_JUDGE_PROMPT = """\
You match a messy VOD provider title to the correct entry from a SHORTLIST of
TMDB candidates. The provider title may be in another language (e.g. Portuguese
"O Poderoso Chefão" = "The Godfather"), carry a subtitle/tagline, a sequel number,
or quality/audio tags (LEG, DUB, 1080p).
Each candidate line is:  <id> | <title> | <original_title> | <year> | <overview>
Return the `id` of the candidate that is the SAME film/series as the provider
title — judge by MEANING + year + plot, not surface spelling. Return 0 if NONE of
them is the title (it's junk, a live channel, or the right one isn't listed).
A wrong match is worse than 0 — be conservative."""


class _Judge(BaseModel):
    tmdb_id: int = Field(description="id of the matching candidate, or 0 if none match")


@lru_cache(maxsize=1)
def _judge_agent() -> Agent:
    settings = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_tier1_model_id),
        system_prompt=_JUDGE_PROMPT,
        output_type=_Judge,
        model_settings={"temperature": 0.0},
    )


async def ai_judge(raw_title: str, candidates: list[dict]) -> int | None:
    """Pick the candidate tmdb_id that matches ``raw_title``, or None. The chosen
    id is validated against the shortlist (anti-hallucination). Best-effort."""
    if not raw_title or not candidates:
        return None
    lines: list[str] = []
    allowed: set[int] = set()
    for c in candidates[:8]:
        cid = int(c.get("id") or 0)
        if not cid:
            continue
        allowed.add(cid)
        title = c.get("title") or c.get("name") or ""
        orig = c.get("original_title") or c.get("original_name") or ""
        date = str(c.get("release_date") or c.get("first_air_date") or "")
        overview = (c.get("overview") or "").replace("\n", " ")[:160]
        lines.append(f"{cid} | {title} | {orig} | {date[:4]} | {overview}")
    if not allowed:
        return None
    try:
        result = await _judge_agent().run(
            f"PROVIDER TITLE: {raw_title[:200]}\nCANDIDATES:\n" + "\n".join(lines)
        )
        out: _Judge = result.output
    except Exception:
        log.warning("enrich_ai_judge_failed", exc_info=True)
        return None
    cid = int(out.tmdb_id or 0)
    return cid if cid in allowed else None


__all__ = ["ai_judge"]
