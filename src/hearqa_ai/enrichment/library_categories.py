"""AI-curated home-page CATEGORIES for a user's VOD library — organic, no fixed list.

The problem with a pre-defined category vocabulary: it presumes what categories should
exist, is English-biased, and can't fit an arbitrary source. So instead the categories
EMERGE from the enrichment we already computed. Every owned title already carries an AI
cinematic profile (`TITLE#{id}/CINE`: movement / moods / themes) derived from its actual
content, in any source/language. We aggregate those tags across the user's library and ask
a cheap LLM to CURATE a handful of rich, Netflix-style category rows that genuinely fit
THIS library — grouping related tags into evocative categories with labels written IN THE
USER'S LANGUAGE. A 70s-erotica library surfaces its own kind of row; a Turkish-crime
library surfaces its own — no hardcoded categories, no hardcoded English.

The LLM only DESIGNS the categories (tags → grouped labels); the backend then assigns
titles to them by cheap tag-intersection. One curation call per (library tag-signature,
language), cached — same shape as the genre classifier this codebase had (Nova
Micro, global-ish cache, best-effort).
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Bump when the prompt/shape changes → libraries re-curate on next home load.
CATEGORY_SCHEMA_VERSION = 3  # v3: theme/movement basis (moods dropped), fewer + distinct rows
_MIN_TAG_COUNT = 2        # a tag must recur across ≥ this many titles to inform curation
_MAX_TAGS_IN = 60         # cap the tag list handed to the LLM (the top recurring ones)

_PROMPT = """\
You curate the home page of a movies & series app, like Netflix or Prime. You are given
the recurring SUBJECT TAGS across ONE user's owned library — the concrete THEMES and
cinematic MOVEMENTS/traditions the library's films actually have, each with a count — and
a target LANGUAGE.

Propose 3 to 5 appealing, clearly DISTINCT category rows that genuinely fit THIS library.
Group related tags into rich, SPECIFIC categories (the kind a great streaming service
shows), not broad genres like "Drama" or "Comedy".

Rules:
- Write each `label` IN THE TARGET LANGUAGE as a real streaming ROW TITLE — evocative and
  specific, usually 2-5 words (the English IDEAS "Revenge-fueled thrillers", "Coming-of-age
  stories", "Erotic Italian comedies", "Dark fantasy epics"). NEVER a bare single word,
  NEVER a broad genre. Do NOT output English when the target language isn't English.
- Each category lists the `tags` from the input that belong to it (use ONLY input tags);
  group related tags where you can.
- Make the rows DISTINCT — each must cover a DIFFERENT part of the library; never two
  near-identical rows. Prefer specific + distinctive over generic. FEWER, sharper rows beat
  many overlapping ones.
- Only propose a category the library clearly supports. Do not invent tags. Return 3-5."""


class _Cat(BaseModel):
    label: str = Field(description="category row title, in the TARGET LANGUAGE")
    tags: list[str] = Field(default_factory=list, description="input tags that define this category")


class _Result(BaseModel):
    categories: list[_Cat]


@lru_cache(maxsize=1)
def _agent() -> Agent:
    settings = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_tier1_model_id),
        system_prompt=_PROMPT,
        # A little warmth for natural category naming; still grounded in the given tags.
        model_settings={"temperature": 0.4},
        output_type=_Result,
    )


def tag_signature(tag_counts: dict[str, int]) -> str:
    """A stable, coarse signature of a library's recurring tags → the curation cache key.
    Only tags recurring across ≥ _MIN_TAG_COUNT titles, sorted, so small day-to-day churn
    (one new title) doesn't invalidate the cache but a real shift in the library does."""
    tags = sorted(t for t, n in tag_counts.items() if n >= _MIN_TAG_COUNT)
    return "|".join(tags)


async def curate(tag_counts: dict[str, int], locale: str) -> list[dict]:
    """One LLM curation → `[{label, tags}]` (label localized to `locale`). Best-effort:
    returns [] on any failure (the home just shows genre/top-rated/decade rails instead).
    The caller caches by (tag_signature, locale) so this fires ~once per library+language."""
    # The most-recurring tags first, capped — the signal the curator reasons over.
    ranked = sorted(
        ((t, n) for t, n in tag_counts.items() if n >= _MIN_TAG_COUNT),
        key=lambda kv: kv[1], reverse=True,
    )[:_MAX_TAGS_IN]
    if len(ranked) < 3:
        return []  # too little signal to curate honestly
    tag_lines = "\n".join(f"{t} ({n})" for t, n in ranked)
    prompt = f"TARGET LANGUAGE (BCP-47 locale): {locale}\n\nLIBRARY STYLE TAGS (tag (count)):\n{tag_lines}"
    try:
        result = await _agent().run(prompt)
    except Exception:
        log.warning("library_curate_failed", exc_info=True)
        return []

    valid_tags = {t for t, _ in ranked}
    out: list[dict] = []
    seen_labels: set[str] = set()
    for c in result.output.categories:
        label = (c.label or "").strip()
        tags = [t.strip().lower() for t in (c.tags or []) if t.strip().lower() in valid_tags]
        key = label.lower()
        if label and tags and key not in seen_labels:
            seen_labels.add(key)
            out.append({"label": label[:60], "tags": tags})
        if len(out) >= 5:
            break
    return out


__all__ = ["CATEGORY_SCHEMA_VERSION", "curate", "tag_signature"]
