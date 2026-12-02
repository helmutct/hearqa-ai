"""PydanticAI agent for high-intent post classification.

Replaces the legacy Java prompt-and-parse-JSON path on
``HighIntentPoller.classifyOrFallback``. The Java code prompted
Claude with a JSON-shape description, stripped markdown fences,
and parsed with substring magic. Every model bump risked silent
breakage.

PydanticAI tool_use forces the model to call ``return_classification``
whose arguments are validated against ``IntentClassifyResponse``.
Wrong urgency tier → validation fails before the data reaches the
poller.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.intent_classify.schemas import (
    IntentClassifyResponse,
)
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


_SYSTEM_PROMPT = """\
You classify online posts for HearQA — an AI copilot for
high-stakes interviews, exams, and certifications. Use the
``return_classification`` tool with these fields:

  urgency_tier:
    1 = critical (within 7 days, e.g. "interview tomorrow",
        "exam this weekend")
    2 = soon (2-4 weeks out)
    3 = eventual (more than a month away or vague timing)
    4 = not urgent OR off-topic for HearQA

  topic_match: which HearQA scenario the post fits:
    "interview" — job interview prep / live interview help
    "exam" — academic exams, university coursework
    "cert" — professional certifications (AWS, PMP, CFA, etc.)
    "presentation" — slide presentations, public speaking
    "sales" — sales calls, negotiation, client meetings
    "none" — no clear match

  tool_recommendation_signal: true iff the post explicitly asks
    for tool / app / service recommendations (vs sharing tips,
    venting frustration, etc.).

  suggested_response: a 100-200 character helpful reply. Mention
    HearQA ONLY if the post genuinely fits the scenario. No
    pitchy / spammy phrasing. Write as a real person would in
    Reddit / forum tone.
"""


@lru_cache(maxsize=1)
def _build_agent() -> Agent[None, IntentClassifyResponse]:
    """Lazily build the PydanticAI agent. Cached to reuse boto3
    bedrock-runtime client + HTTP pool across requests."""
    settings = get_settings()
    model = BedrockConverseModel(
        model_name=settings.bedrock_primary_model_id,
    )
    return Agent(
        model=model,
        output_type=IntentClassifyResponse,
        system_prompt=_SYSTEM_PROMPT,
        # Lower temperature — classification should be
        # deterministic for the same input. The suggested_response
        # field gets some variance but the structured decisions
        # (tier, topic, signal) should be stable.
        model_settings={"temperature": 0.2},
    )


async def classify_intent(
    *,
    title: str,
    snippet: str,
    source: str,
) -> IntentClassifyResponse:
    """Classify one post. Returns the structured decision with
    every field populated; the schema guarantees no None / missing
    fields reach the caller."""
    agent = _build_agent()
    user_prompt = (
        f"POST TITLE: {title}\n"
        f"POST BODY: {snippet}\n"
        f"SOURCE: {source}"
    )
    log.debug(
        "intent_classify_invoke",
        title_chars=len(title),
        snippet_chars=len(snippet),
        source=source,
    )
    result = await agent.run(user_prompt)
    log.info(
        "intent_classify_complete",
        source=source,
        urgency_tier=result.output.urgency_tier,
        topic_match=result.output.topic_match,
        tool_recommendation_signal=result.output.tool_recommendation_signal,
    )
    return result.output


__all__ = ["classify_intent"]
