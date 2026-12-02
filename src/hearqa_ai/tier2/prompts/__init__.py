"""Per-mode Tier 2 prompts.

Four modes replace the legacy 16 prompt branches in
``live_ai/prompt_builder.py``. Each prompt preserves the load-bearing
specificity catalogued in doc 03.
"""

# Shared tail kept verbatim from prompt_builder.py — load-bearing per
# doc 03's "shared tail" section. Pulled at runtime to avoid a circular
# import with the legacy module during the coexistence window.
from hearqa_ai.live_ai.prompt_builder import (
    _PROMPT_INJECTION_GUARD,
    _RESPONSE_GUIDELINES_TEMPLATE,
)
from hearqa_ai.tier2.prompts.adi_general import ADI_GENERAL_PROMPT
from hearqa_ai.tier2.prompts.live_audio import LIVE_AUDIO_PROMPT
from hearqa_ai.tier2.prompts.live_visual import LIVE_VISUAL_PROMPT
from hearqa_ai.tier2.prompts.practice import (
    PRACTICE_PERSONA_PROMPT,
    practice_challenge_directive,
    practice_evaluation_directive,
)


def build_shared_tail(device_mode: str = "desktop") -> str:
    """Response guidelines + injection guard appended to every mode prompt."""
    return _RESPONSE_GUIDELINES_TEMPLATE.format(device_mode=device_mode) + _PROMPT_INJECTION_GUARD


__all__ = [
    "ADI_GENERAL_PROMPT",
    "LIVE_AUDIO_PROMPT",
    "LIVE_VISUAL_PROMPT",
    "PRACTICE_PERSONA_PROMPT",
    "build_shared_tail",
    "practice_challenge_directive",
    "practice_evaluation_directive",
]
