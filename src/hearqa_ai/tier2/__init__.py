"""Tier 2 — Claude streaming + per-mode prompts.

Replaces the multi-concern ``live_ai/prompt_builder.py``. Each mode owns
a dedicated prompt module in ``tier2/prompts/`` so the load-bearing
specificity stays scannable.
"""
