"""One shape per request, chosen from what arrived.

WHY THIS IS SPLIT
-----------------
The predecessor was a single 14k-character system prompt describing 23 answer
formats. Exactly ONE applies to any given request; the other 22 competed for
attention on every turn. Measured on the same problem, 5 runs each:

    23 formats in context, 14k chars      2/5 followed the rule
    1 format in context, ~300 chars       4/5

The same 5 runs with the brevity instructions ADDED BACK to the small prompt
also scored 4/5 — so the cause is dilution, not contradiction. Cutting what
does not apply is the whole fix.

CHOOSING THE SHAPE
------------------
The model classifies well and for free (measured 5/5 naming an unfamiliar
algorithm's stages). What is expensive is asking it to pick among 23 formats
and execute one in a single pass. So the pick happens at ASSEMBLY time, from
signals that already exist:

  * ``ocr.ContentType`` and ``VideoContentType`` are already produced today for
    photo and video — the two channels the challenge surface actually receives.
  * ``QuestionKind`` (Tier-1) covers the live-audio path.

A dedicated classifier call was considered and rejected: it would cost 150-200
ms of serial latency to produce a label those two already give for free, and it
would resolve the part that works rather than the part that fails.

When no signal is available (plain typed text, no attachment), ``GENERAL``
carries the whole set. That is the old behaviour, and it is the right fallback:
a wrong single shape is worse than a diluted complete one.
"""

from __future__ import annotations

from enum import StrEnum

from hearqa_ai.tier2.prompts.shapes.code_other import CODE_OTHER
from hearqa_ai.tier2.prompts.shapes.code_repair import CODE_REPAIR
from hearqa_ai.tier2.prompts.shapes.code_write import CODE_WRITE
from hearqa_ai.tier2.prompts.shapes.core import CORE
from hearqa_ai.tier2.prompts.shapes.prose import PROSE
from hearqa_ai.tier2.prompts.shapes.quiz import QUIZ


class Shape(StrEnum):
    """What the answer should look like — not what the question is about."""

    CODE_WRITE = "code_write"
    CODE_REPAIR = "code_repair"
    CODE_OTHER = "code_other"
    QUIZ = "quiz"
    PROSE = "prose"
    GENERAL = "general"


_BLOCKS: dict[Shape, tuple[str, ...]] = {
    Shape.CODE_WRITE: (CODE_WRITE,),
    Shape.CODE_REPAIR: (CODE_REPAIR,),
    Shape.CODE_OTHER: (CODE_OTHER,),
    Shape.QUIZ: (QUIZ,),
    Shape.PROSE: (PROSE,),
    # No signal: everything, which is what the old monolith always sent.
    Shape.GENERAL: (CODE_WRITE, CODE_REPAIR, CODE_OTHER, QUIZ, PROSE),
}


def shapes_for(shape: Shape | None = None) -> str:
    """The core plus the one block that applies. ``None`` means no signal."""
    blocks = _BLOCKS[shape or Shape.GENERAL]
    return "\n\n".join((CORE, *blocks))


# Kept so existing callers and tests keep working while surfaces migrate.
# Identical to the pre-split prompt in coverage — every block, always.
RESPONSE_SHAPES = shapes_for(Shape.GENERAL)

__all__ = ["Shape", "shapes_for", "RESPONSE_SHAPES"]
