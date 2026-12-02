"""PydanticAI agent that classifies a session subject into a SessionCategory.

Why PydanticAI here (instead of raw aioboto3 like topic-classify)
==================================================================

The topic-classifier emits a single normalised word (`same` / `shifted`),
so reading the first `content[0].text` block from Bedrock and doing a
substring check is fine. The category classifier needs a STRUCTURED
output — category + confidence + reasoning — and there are 14 valid
buckets. Free-text-then-regex is the failure mode the plan explicitly
calls out: every drift becomes silent data corruption.

PydanticAI wires Anthropic's `tool_use` protocol so the model is forced
to call a `classify_session` tool whose arguments are validated against
the Pydantic `CategoryClassifyResponse` schema. If Claude returns a
field that isn't a valid enum value or is missing a required field,
PydanticAI raises before any data reaches the caller — there is no
"parse JSON from prose" path to drift away from.

Model
=====

Pinned to the Haiku inference profile from the global settings. The
multi-model router (D3) will route here too once it lands — for now
every category-classify call goes to Haiku, which is the right level
of capability for a 14-class single-label decision.

Latency budget
==============

~150-300 ms p50 on a warm container. Higher than topic-classify
(50 ms) because the tool_use round-trip is a slightly heavier protocol,
and because we're asking for 3 fields not 1 word. Still cheap; the
caller fires this in the background, never blocking the live-AI stream.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.category.schemas import CategoryClassifyResponse, SessionCategory
from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


_SYSTEM_PROMPT = """\
You are a session-topic classifier for HearQA. You receive a short
user-entered subject line and must place it into exactly one of the
following analytics buckets:

- TECHNICAL_INTERVIEW: coding interviews, system design rounds, behavioural
  rounds for software/engineering roles, take-home reviews.
- CODING_ASSESSMENT: standalone coding challenges, algorithm practice, leetcode-
  style problem sessions, code reviews not tied to a formal interview.
- EXAM_PREPARATION: school/college coursework, university finals prep, practice
  tests, problem sets, textbook study sessions.
- ACADEMIC_LECTURE: live or recorded lectures, seminars, university or college
  courses being attended.
- BUSINESS_MEETING: client meetings, internal team meetings, consultations,
  status reviews, 1:1s, project meetings.
- SALES_CONVERSATION: sales calls, prospect discovery, demos, negotiation,
  contract renewal, account expansion.
- LANGUAGE_LEARNING: practicing or learning a foreign language, conversation
  practice, vocabulary drills.
- MEDICAL_LEGAL: medical board prep, clinical exam study, USMLE/MCAT, bar exam,
  legal case research, deposition prep.
- CREATIVE: writing workshops, creative-writing prep, design crits, art-related
  sessions, music study.
- CONFERENCE: attending an industry conference, presenting at a conference,
  panel discussions, keynote prep.
- ACCESSIBILITY: sessions where the user explicitly indicates they're using
  HearQA as an accessibility aid (hearing impairment, real-time captioning).
- PERSONAL: family conversations, therapy, journaling, personal coaching that
  doesn't fit a professional bucket.
- OTHER: a legitimate topic that doesn't fit any other bucket.
- UNCATEGORIZED: the subject is blank, gibberish, or genuinely ambiguous.

Choose the single best bucket. Report your confidence honestly: high
confidence means the subject explicitly names something in one of the
above categories; low confidence means you had to guess. If you guess
below 0.4, still pick the most likely bucket — the caller decides what
to do with low-confidence outputs.
"""


@lru_cache(maxsize=1)
def _build_agent() -> Agent[None, CategoryClassifyResponse]:
    """Lazily build the PydanticAI agent.

    Cached because building the agent constructs the underlying boto3
    bedrock-runtime client (PydanticAI uses sync boto3 internally for
    these non-streaming calls). Reusing across requests reuses the
    HTTP connection pool inside boto3.
    """
    settings = get_settings()
    model = BedrockConverseModel(
        model_name=settings.bedrock_primary_model_id,
    )
    return Agent(
        model=model,
        output_type=CategoryClassifyResponse,
        system_prompt=_SYSTEM_PROMPT,
        # Temperature is intentionally non-zero. The classifier needs to
        # distinguish UNCATEGORIZED from low-confidence guesses; with
        # temperature 0 the model would never report sub-1.0 confidence.
        model_settings={"temperature": 0.2},
    )


async def classify_subject(subject: str) -> CategoryClassifyResponse:
    """Classify one subject line into a SessionCategory.

    Short-circuits blank/whitespace input to UNCATEGORIZED with full
    confidence — no Bedrock call.
    """
    cleaned = (subject or "").strip()
    if not cleaned:
        return CategoryClassifyResponse(
            category=SessionCategory.UNCATEGORIZED,
            confidence=1.0,
            reasoning="Subject is empty.",
        )

    agent = _build_agent()
    user_prompt = f'Classify this session subject: "{cleaned}"'
    log.debug("category_classify_invoke", subject_chars=len(cleaned))
    result = await agent.run(user_prompt)
    log.info(
        "category_classify_decided",
        subject_chars=len(cleaned),
        category=result.output.category.value,
        confidence=round(result.output.confidence, 3),
    )
    return result.output
