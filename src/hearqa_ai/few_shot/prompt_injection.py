"""D2 / D8 — Format an ExampleSet into a system-prompt block.

The block is prepended to the existing template prefix in the
system prompt. The B3 prompt cache treats the SYSTEM prompt as the
cached prefix, so adding examples here gets the cache treatment
across every turn of the session - no per-call cost overhead after
turn 1.

Format choice
=============

XML-ish tag wrapping. Reasons:

  * Claude is trained on Anthropic's reference shape which uses
    <example> tags. The model is more responsive when examples
    appear in this exact shape than when they appear as plain
    "Example 1: ..." text.

  * Tags create a clear in-prompt boundary that prompt-injection
    payloads can't easily escape. A user question can't
    accidentally look like an "answer" inside an existing example
    because the wrapping tag is closed.

  * The same tags work for downstream caching - the cache hashes
    the bytes of the system prompt, so changing format here
    invalidates the cache. The XML shape is stable.

The block also includes a short instruction line BEFORE the
examples telling the model exactly how to use them ("emulate the
structure and tone of these examples - do not quote them
verbatim"). Without this instruction the model occasionally cites
the example questions back to the user.
"""

from __future__ import annotations

from hearqa_ai.few_shot.schemas import ExampleSet

_INTRO = (
    "Below are example exchanges showing the structure and tone "
    "you should match. Emulate the shape of these answers — the "
    "header phrasing, the level of detail, the way sources are "
    "cited. Do not quote the example questions or answers "
    "verbatim; they're a style reference, not content to repeat."
)


def format_block(example_set: ExampleSet) -> str:
    """Render the ExampleSet as a system-prompt block ready to
    prepend.

    Each example becomes one <example> block with nested <question>
    and <answer> children. The intro line precedes all examples.
    A blank line separates the block from whatever the caller
    prepends to.

    Returns an empty string when the set has no examples (defensive
    — the registry rejects empty sets at registration time, but a
    runtime mutation could in principle reach here).
    """
    if not example_set.examples:
        return ""

    parts: list[str] = [_INTRO, ""]
    for i, ex in enumerate(example_set.examples, start=1):
        parts.append(f"<example index=\"{i}\">")
        parts.append("<question>")
        parts.append(ex.question)
        parts.append("</question>")
        parts.append("<answer>")
        parts.append(ex.answer)
        parts.append("</answer>")
        parts.append("</example>")
        parts.append("")  # blank between examples
    parts.append("")
    return "\n".join(parts)


def prepend_to_system_prompt(
    *,
    system_prompt: str,
    example_set: ExampleSet,
) -> str:
    """Combine the example block with the existing system prompt.

    The example block goes BEFORE the template prefix because:

      * The model reads system prompts top-down and weights early
        content more heavily. Examples-first sets the "what good
        looks like" baseline before the prompt explains the
        persona / task.
      * Prompt caching: the block goes at a STABLE position. As
        long as the example set doesn't change, the prepended
        block is cache-stable across every turn of the session.
        Bedrock-Anthropic's cache_control breakpoint is at the END
        of the system block (B3); adding content at the beginning
        is inside the cached region.

    Returns the combined string. Idempotent only by convention —
    calling twice with the same example_set yields the block
    twice.
    """
    block = format_block(example_set)
    if not block:
        return system_prompt
    return f"{block}\n{system_prompt}"


__all__ = ["format_block", "prepend_to_system_prompt"]
