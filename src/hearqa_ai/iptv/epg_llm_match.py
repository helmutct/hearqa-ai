"""LLM long-tail EPG matcher — the OPTIONAL last tier after exact/norm/fuzzy.

When deterministic tiers (``epg_match.EpgIndex``) leave a real coverage gap, a
single cheap Nova-Micro call maps the residual playlist channels to EPG channel
ids by *semantic* similarity (e.g. "Globo RJ" ↔ "Globo Rio de Janeiro" when even
fuzzy missed). Mirrors ``chats/titler.py``: cheapest model, low temperature,
structured output, and the CALLER gates + caches so this runs at most once per
source — cost is a fraction of a microcent and only on the hard tail.

Safety:
- **Caller gates it** (only when fuzzy leaves a gap; capped candidate list).
- Output is **validated against the real EPG id set** — hallucinated ids dropped.
- Best-effort: any failure returns ``{}`` so live-TV/EPG never breaks.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Hard caps so one call stays cheap + within the model's context.
MAX_UNMATCHED = 40
MAX_CANDIDATES = 200

_MATCH_PROMPT = """\
You match IPTV playlist channels to TV-guide (EPG) channels.

You are given GUIDE channels (each "id | name") and PLAYLIST channels (each
"key | name"). For each PLAYLIST channel, choose the single GUIDE id that is the
SAME real-world channel (same broadcaster/feed), even if the names differ
(abbreviations, region spelled out, language). Rules:
  - Use ONLY ids that appear in the GUIDE list.
  - Be CONSERVATIVE: only match when you are confident it's the same channel.
    Omit a playlist channel entirely if there is no confident match.
  - Never invent ids.
Return the confident matches as pairs of {key, epg_id}."""


class _Pair(BaseModel):
    key: str = Field(description="the playlist channel key, copied verbatim")
    epg_id: str = Field(description="the chosen GUIDE id (must be from the list)")


class _Result(BaseModel):
    pairs: list[_Pair] = Field(default_factory=list)


@lru_cache(maxsize=1)
def _agent() -> Agent:
    settings = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_tier1_model_id),
        system_prompt=_MATCH_PROMPT,
        output_type=_Result,
        model_settings={"temperature": 0.0},
    )


async def llm_match(
    unmatched: list[tuple[str, str]],
    candidates: list[tuple[str, str]],
    valid_ids: set[str],
) -> dict[str, str]:
    """Map residual playlist channels → EPG channel ids via one LLM call.

    ``unmatched``: list of (key, name) for channels exact/norm/fuzzy missed
      (key = the playlist tvg-id, used to apply the result back).
    ``candidates``: list of (epg_id, display_name) the EPG offers.
    ``valid_ids``: the authoritative EPG id set — results outside it are dropped.

    Returns ``{key: epg_id}`` for confident matches only. Best-effort: returns
    ``{}`` on any error or empty input."""
    if not unmatched or not candidates:
        return {}
    unmatched = unmatched[:MAX_UNMATCHED]
    candidates = candidates[:MAX_CANDIDATES]

    guide_block = "\n".join(f"{cid} | {name}" for cid, name in candidates)
    playlist_block = "\n".join(f"{key} | {name}" for key, name in unmatched)
    prompt = f"GUIDE channels:\n{guide_block}\n\nPLAYLIST channels:\n{playlist_block}"

    try:
        result = await _agent().run(prompt)
        out: _Result = result.output
    except Exception:
        log.warning("epg_llm_match_failed", exc_info=True)
        return {}

    valid_keys = {k for k, _ in unmatched}
    mapping: dict[str, str] = {}
    for pair in out.pairs:
        # Drop hallucinated ids + keys we didn't ask about.
        if pair.epg_id in valid_ids and pair.key in valid_keys:
            mapping.setdefault(pair.key, pair.epg_id)
    log.info(
        "epg_llm_match_done",
        asked=len(unmatched), candidates=len(candidates), matched=len(mapping),
    )
    return mapping


__all__ = ["llm_match"]
