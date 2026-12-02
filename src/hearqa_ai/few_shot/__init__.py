"""D2 / D8 — Few-shot example infrastructure.

Engine for "here's what good looks like" exemplars that get
prepended to the system_prompt for matching (template, sub_type,
locale) combinations. Implements the plan's D2 (per-template
examples) + D8 (per-locale variants).

Public surface
==============

  - schemas.FewShotExample        - one worked Q+A in HearQA voice
  - schemas.ExampleSet            - bundle for one (template, sub_type, locale)
  - registry.register             - add an example set to the catalog
  - registry.lookup               - retrieve examples for a request
  - prompt_injection.format_block - render the system-prompt block
  - experiments.register_few_shot_experiment - convenience wrapper
    that turns a registered example set into an E3 A/B variant

Workflow for shipping a new batch of examples
=============================================

1. Write the examples in ``content/<locale>_<template>.py``,
   following the shape demonstrated by
   ``content/en_us_certification.py``.

2. ``register(...)`` in your content module's module-level code
   (the example set lands in the catalog at import time).

3. Import your content module from ``content/__init__.py`` so the
   registration runs at service start.

4. Call ``register_few_shot_experiment(...)`` from
   ``experiments.py`` at 5% allocation against control.

5. Observe in CloudWatch (E2 dashboard) for ~1 week:
   * D1 multi_sample_confidence vs control
   * cache_read_tokens delta (more examples = more cache write
     cost; should amortise across the session)
   * output_text_chars vs control (does the model follow the
     example shape?)

6. If the variant lifts confidence / shape adherence without
   meaningful cost regression: bump allocation to 50%, observe for
   another week, then pin as default (move the examples into the
   template prefix directly + retire the experiment).

7. If the variant doesn't help: retire (remove the
   register_few_shot_experiment call). The example set stays in
   the registry for future iteration.

The plan-mandated "verified manually by the product team, then
pinned" workflow:
  * Engineering ships the infrastructure + a sample batch.
  * Product reviews the sample shape; approves voice + content.
  * Product writes the bulk (264 examples across templates + locales).
  * Each batch lands as a separate registered variant. Iterate.
"""

from hearqa_ai.few_shot.registry import lookup, register
from hearqa_ai.few_shot.schemas import ExampleSet, FewShotExample

__all__ = ["ExampleSet", "FewShotExample", "lookup", "register"]
