"""LLM chat-titler — a concise conversation title from the first user message.

Runs on Nova Micro (the same cheapest-tier model as the live gate): a title
call is ~200 input + ~15 output tokens, a fraction of a microcent — negligible
even at scale. Best-practice constraints: cheap model, low temperature,
topic-not-phrasing, hard length cap, and the CALLER falls back to a plain
truncation if this raises, so a title is always set.
"""

from __future__ import annotations

import re
from functools import lru_cache

from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_TITLE_PROMPT = """\
You name chat conversations. Given the user's first message, reply with a
SHORT title that captures the TOPIC (not the phrasing):
  - 2 to 6 words
  - plain text, Title Case-ish
  - NO surrounding quotes, NO trailing punctuation
  - e.g. message "Explain the difference between TCP and UDP" -> "TCP vs UDP"
Reply with ONLY the title — nothing else."""


@lru_cache(maxsize=1)
def _agent() -> Agent:
    settings = get_settings()
    # Nova Micro (the Tier-1 gate model) — the cheapest constrained model, now
    # that its inference profile is in the Lambda role's invoke policy. A title
    # is ~215 tokens, a fraction of a microcent.
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_tier1_model_id),
        system_prompt=_TITLE_PROMPT,
        # Deterministic-ish; we're classifying a topic, not being creative.
        model_settings={"temperature": 0.3},
    )


def _sanitize(raw: str) -> str:
    t = (raw or "").strip().strip('"').strip("'").strip()
    t = re.sub(r"\s+", " ", t)
    t = t.rstrip(".!?,;:")
    if len(t) > 60:
        t = t[:57].rstrip() + "…"
    return t


async def generate_title(first_message: str) -> str:
    """Generate a concise title. Returns "" if the message is empty.
    Raises on Bedrock failure — the caller falls back to truncation."""
    msg = (first_message or "").strip()[:600]
    if not msg:
        return ""
    result = await _agent().run(msg)
    return _sanitize(str(result.output))


__all__ = ["generate_title"]
