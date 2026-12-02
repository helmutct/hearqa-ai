"""PydanticAI agent that generates a structured session summary.

Why PydanticAI here
===================

The deleted Java path expected the model to emit a JSON blob with four
top-level array fields, then ``ObjectMapper.readTree`` it back into a
Java map. Drift surface: the model occasionally returned the JSON
wrapped in markdown fences, or with an extra "Here's your summary:"
preamble, or with one of the four arrays missing — and the Java code
hand-rolled a tolerant parser to cope. PydanticAI's tool_use protocol
forces the model to emit a structured call whose arguments are
validated against ``AgentSummaryOutput``; the JSON-from-prose path
no longer exists.

Model
=====

Pinned to the same Bedrock Haiku inference profile the rest of the
service uses. Summary generation is bursty (typically fires at session
terminate) but each call is cheap relative to a live-AI stream — Haiku
is the right default. The multi-model router (D3) can route to Sonnet
later for high-stakes sessions without changing this agent.

Latency budget
==============

~1.5–3 s p50 on a warm container for a typical 90-minute session
(8 KB transcript, 5–10 Q&A pairs, 2–3 photos). Caller (Java
FrontendController) treats this as a synchronous wait — the user just
ended their session and is staring at a spinner.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable
from hearqa_ai.summary.prompt import build_summary_prompt
from hearqa_ai.summary.schemas import AgentSummaryInput, AgentSummaryOutput

log = get_logger(__name__)


_SYSTEM_PROMPT = """\
You are HearQA's session-summary writer. You receive a structured
transcript + Q&A + photo OCR from a single user session and must
produce a structured summary tailored to the session's template
(interview, exam, certification, presentation, conversation, practice).

Hard rules:

- Ground every claim in the supplied content. Do not invent facts,
  names, dates, or assessments the data does not support.
- Match the persona prefix at the top of the user message. An interview
  session gets an interview coach's voice; a sales conversation gets a
  sales coach's voice. The persona is set, not chosen.
- Leave a section empty (an empty array) when the session genuinely
  has nothing to report for it. Filler bullets like "Continue learning"
  or "Be more engaged" are forbidden — they signal noise, not signal.
- Action items are concrete next steps with a verb. "Schedule a follow-
  up call with Alice by Friday" is good; "Improve communication" is
  not.
- Highlights are standout moments, not summaries-of-summaries. A
  surprising answer, an unresolved tension, a missed opportunity, a
  notably strong / weak performance — those are highlights.
- The questions_and_answers section reports what was actually
  discussed in the session, rendered as 'Q: ... — A: ...' strings. It
  is NOT comprehension-questions about the discussion.
- Always emit the result by calling the structured response tool. Do
  not add commentary or markdown around the call.
"""


@lru_cache(maxsize=1)
def _build_agent() -> Agent[None, AgentSummaryOutput]:
    """Lazily build the PydanticAI summary agent.

    Cached because building the agent constructs the underlying boto3
    bedrock-runtime client (PydanticAI uses sync boto3 internally for
    non-streaming calls). Reusing across requests reuses the HTTP
    connection pool inside boto3.
    """
    settings = get_settings()
    model = BedrockConverseModel(model_name=settings.bedrock_primary_model_id)
    return Agent(
        model=model,
        output_type=AgentSummaryOutput,
        system_prompt=_SYSTEM_PROMPT,
        # Mild temperature — we want some lexical variation in the
        # rendered bullets (deterministic summaries read robotic across
        # repeat sessions on the same template) without letting the
        # model stray off the supplied facts.
        model_settings={"temperature": 0.3},
    )


async def generate_summary(req: AgentSummaryInput) -> AgentSummaryOutput:
    """Run the summary agent for one session request.

    The prompt is assembled here from the structured data the caller
    passed in (transcripts, Q&A, photos, doc count). The agent itself
    is template-agnostic — every template-specific behaviour lives in
    the prompt builder (persona prefix, summary focus, locale hints).
    """
    user_prompt = build_summary_prompt(req)

    log.debug(
        "summary_invoke",
        template=req.template.value,
        language=req.language,
        transcripts=len(req.transcripts),
        qa_pairs=len(req.qa_pairs),
        photos=len(req.photos),
        doc_count=req.doc_count,
        prompt_chars=len(user_prompt),
    )

    agent = _build_agent()
    try:
        result = await agent.run(user_prompt)
    except Exception as exc:
        log.exception("summary_agent_failed")
        raise UpstreamUnavailable(
            f"Summary agent failed: {type(exc).__name__}",
        ) from exc

    out = result.output
    log.info(
        "summary_decided",
        template=req.template.value,
        key_points=len(out.key_points),
        action_items=len(out.action_items),
        qa_items=len(out.questions_and_answers),
        highlights=len(out.highlights),
    )
    return out
