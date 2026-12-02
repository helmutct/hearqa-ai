"""Structured OCR via PydanticAI tool_use on Bedrock Claude Haiku.

Replaces the deleted Java `StructuredOcrService`. PydanticAI's tool_use
protocol eliminates the JSON-from-prose parse path the Java side carried
(three fallback layers, ~300 LOC of regex cleanup, silent drift surface
on every misformatted Claude response). Here the model is forced to
emit a structured tool call and PydanticAI validates the arguments
against the `OcrResponse` Pydantic schema before they reach the caller —
a malformed response raises in PydanticAI, never silently corrupts.
"""
