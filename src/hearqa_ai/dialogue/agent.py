"""PydanticAI agent for two-person dialogue generation.

Why PydanticAI tool_use over raw aioboto3
==========================================

The legacy Java path called Claude with a free-text prompt that
described the JSON shape, parsed the response with substring magic
(``indexOf('[')`` + ``lastIndexOf(']')``), and silently degraded on
malformed output. That's the exact failure mode the plan's B8
called out: free-text-then-regex parsing creates silent drift —
every model version bump or temperature flicker risked breaking
the parser without an error trail.

PydanticAI wires Anthropic tool_use so the model is FORCED to call
a ``return_dialogue`` tool whose arguments validate against
``DialogueGenerateResponse``. Schema violations raise before any
data reaches the caller — no JSON-from-prose path can drift.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.dialogue.schemas import DialogueGenerateResponse
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


_SYSTEM_PROMPT = """\
You generate realistic two-person dialogues. Output via the
``return_dialogue`` tool with exactly the requested number of
lines.

Rules:
  - Exactly 2 speakers: "A" and "B".
  - Each line has speaker and text fields.
  - Alternate speakers naturally - A may speak multiple lines
    before B responds when it makes conversational sense.
  - Generate exactly the requested line count.
  - Use the requested language for all spoken text.
  - No stage directions. No speaker-name prefixes in text. No
    surrounding quote marks. Just the spoken words.
  - The dialogue should feel natural - speakers reference what
    the other person just said.
"""


@lru_cache(maxsize=1)
def _build_agent() -> Agent[None, DialogueGenerateResponse]:
    """Lazily build the PydanticAI agent. Cached because
    instantiation constructs the underlying boto3 bedrock-runtime
    client. Reusing it across requests reuses the HTTP connection
    pool inside boto3."""
    settings = get_settings()
    model = BedrockConverseModel(
        model_name=settings.bedrock_primary_model_id,
    )
    return Agent(
        model=model,
        output_type=DialogueGenerateResponse,
        system_prompt=_SYSTEM_PROMPT,
        # Mid-temperature - we want SOME variation between
        # generations (so users can re-roll an unsatisfying
        # dialogue) but not so much that the speakers drift off
        # the prompt scenario.
        model_settings={"temperature": 0.7},
    )


async def generate_dialogue(
    *,
    prompt: str,
    language: str,
    line_count: int,
) -> DialogueGenerateResponse:
    """Generate a dialogue. Returns the structured response with
    exactly ``line_count`` lines, alternating speakers, in the
    requested language."""
    agent = _build_agent()
    user_prompt = (
        f"Generate a dialogue with exactly {line_count} lines in "
        f"{language}.\n\nScenario: {prompt}"
    )
    log.debug(
        "dialogue_generate_invoke",
        prompt_chars=len(prompt),
        language=language,
        line_count=line_count,
    )
    result = await agent.run(user_prompt)
    log.info(
        "dialogue_generate_complete",
        prompt_chars=len(prompt),
        language=language,
        requested_lines=line_count,
        actual_lines=len(result.output.lines),
    )
    return result.output


__all__ = ["generate_dialogue"]
