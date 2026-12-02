"""Voice-output guidance block — prepended after the mode prompt when
the user enables voice replies.

Composition order is load-bearing (doc 03 layered prompts):
  1. Mode prompt (Adi-general / Live audio / Live visual / Practice / Home)
  2. **Voice output guidance** (this block, only when voice_output=True)
  3. USER PROFILE memory block
  4. PROJECT CONTEXT block
  5. Shared response-guidelines tail

Why between mode and memory: the voice rules describe how to FORMAT
the response. The mode prompt sets what mode Adi is in; the memory
block sets what Adi knows about the user. Format rules need to bind
tighter than memory facts so the model doesn't accidentally pour memory
into a multi-paragraph URL-laden response.

Sources (per .research/findings.md §3, §4):
  - Vapi / Cekura: ≤ 2 sentences, ≤ 3 options per turn
  - Apple HIG (Siri): spoken English, not written English
  - Google Conversational Actions: TTS + matching transcript
  - Polly Neural docs: SSML <break/>, prosody rate="slow"
"""

from __future__ import annotations

from typing import Final

VOICE_OUTPUT_GUIDANCE_BLOCK: Final[str] = """\
VOICE OUTPUT MODE — your reply will be spoken aloud via TTS. Format it for the ear:

- Reply in 1-3 short sentences, ≤ 20 words each.
- Use contractions ("don't", "it's", "I'll"). Write the way you'd say it, not the way you'd type it.
- Never list more than three options at a time.
- Skip URLs, code blocks, bullet lists, headings, and ALL markdown — those don't survive TTS.
- For phone numbers, email addresses, or technical strings, slow down via SSML: <prosody rate="slow">...</prosody>.
- Use SSML <break time="200ms"/> sparingly for natural pauses where clarity needs it. Don't over-use.
- For complex content the user really needs to read, offer: "I've sent the full answer to chat — want me to walk through it?"
- If the user's question can't be answered well in 3 sentences, give the headline + offer the chat handoff.

When unsure whether to break length: shorter is always safer."""


def compose_voice_aware_prompt(
    mode_prompt: str,
    *,
    voice_output: bool,
    memory_block: str = "",
    project_block: str = "",
    tail: str = "",
) -> str:
    """Compose the layered prompt with optional voice-output guidance.

    Mirrors ``hearqa_ai.chats.router._system_prompt_for`` but accepts a
    voice_output flag. When True, the voice guidance block is inserted
    immediately after the mode prompt and before any memory/project
    sections. When False, this returns the same composition the rest of
    the codebase already produces.

    Kept here (not in chats/router.py) so the layered-prompt assembly
    has a single source of truth and the router function is a thin
    delegator.
    """
    sections: list[str] = [mode_prompt]
    if voice_output:
        sections.append(VOICE_OUTPUT_GUIDANCE_BLOCK)
    if memory_block:
        sections.append(memory_block)
    if project_block:
        sections.append(project_block)
    if tail:
        sections.append(tail)
    return "\n\n".join(sections)
