"""Video analysis via Vertex Gemini (extraction) + Bedrock Claude (reasoning).

Replaces the deleted Java VideoAnalysisService + VideoExtractionPrompt +
the aiService.generateResponse call inside VideoWorkerHandler. Java
still owns the SQS orchestrator (DDB reads of VideoAnalysisJob +
UserSession, S3 video bytes download, status transitions, SessionMessage
persistence, UserDocument sync) — Python receives the video bytes and
session context, runs BOTH the Gemini extraction and the Claude
reasoning, and returns the structured result in one round-trip.

Why one combined endpoint instead of two
========================================

The Java side previously did two AI calls separated by a DDB status
update (STATUS_EXTRACTING → STATUS_REASONING). The intermediate status
was a UX nicety — the frontend polls the job status field — and the
extraction result was never useful WITHOUT the matching reasoning step
firing in the same job. Combining them in Python means:

  - One HTTP call from Java instead of two
  - Half the cold-start cost (one Python invocation, two model calls)
  - Bedrock Claude reads the Gemini output directly from in-process
    memory rather than via Java/DDB round-trip
  - The frontend status reports stay sensible: Java still writes
    STATUS_EXTRACTING before the HTTP call and STATUS_DONE after; the
    REASONING phase is now invisible (was visible for ~2 s previously)

Both calls are validated through PydanticAI tool_use for the structured
extraction; the reasoning call uses raw aioboto3 (same path as the
live-AI streamer, non-streaming variant) because the output is a free-
text answer the frontend renders verbatim — no schema to enforce.
"""
