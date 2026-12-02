"""D2 / D8 — Few-shot example content modules.

Importing this package registers every locale-specific module's
content with the shared registry. Add a new file here for each
(locale, template) cell.

Current content
===============

- en_us_certification: SAMPLE batch for the en-US certification
  template. 4 examples covering the four certification-answer
  shapes the plan called out (multiple-choice rubric, scenario,
  regulation citation, exact-terminology).

This is the only batch shipped at first cut. The rest of D2/D8
(7 templates x 8 locales ~= 56 cells, each with 2-4 examples) is
content work for the product team. The cert/en-US batch is the
reference shape — copy its structure for new cells.

⚠️ BEFORE WRITING THOSE 56 CELLS, CHECK THERE IS A CONSUMER
===========================================================

As of 2026-09, these examples reach no user. The registry is wired
only through ``main.py``'s lifespan hook, which registers a single
experiment (``d2.cert_en_us_v1``) at **5% allocation**, for
CERTIFICATION + en-US, on the ``/v1/live-ai/stream`` route — and no
client calls that route (the shipped chat path is
``POST /v1/chats/{id}/messages``). So the ceiling on this content
today is 5% of zero.

That is not an argument for deleting it: the four examples are good,
and the four output shapes they demonstrate were genuinely missing
from the prompts. Those shapes have since been lifted into
``tier2/prompts/shapes/`` (``Recommended:``,
``<Standard> <clause>:``, ``<term> = <definition>``), where every
surface reads them on every turn.

The point is the ORDER: wire a consumer on the live path first, then
write content for it. Fifty-six cells written now would be authored
against a route nothing calls.
"""

from hearqa_ai.few_shot.content import (
    en_us_certification,  # noqa: F401 — import for side effect (registry)
)

__all__: list[str] = []
