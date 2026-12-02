"""Session-summary generation via PydanticAI tool_use on Bedrock Claude.

Replaces the deleted Java `generateSummaryInternal` path. Java still
owns DDB (reads SessionMessages, writes the persisted SessionSummary
row, enforces the 500-summary-per-user soft cap); Python owns the
prompt assembly, template prefix, locale tone hints, structured
output enforcement, and the Bedrock call.

Single source of truth: the template persona prefix is shared with the
live-AI path via ``hearqa_ai.live_ai.prompt_builder._TEMPLATE_PREFIXES``
so the summary's voice can never drift from the live-AI's voice. The
plan calls this out as the structural fix for the Java/Python prompt-
drift bug class — collapse the duplication so the only prompt is the
Python prompt.
"""
