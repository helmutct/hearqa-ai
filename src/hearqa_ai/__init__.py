"""hearqa-ai — Python AI services for HearQA.

Phase 1 ships turn detection (smart-turn-v3) and live-AI streaming. Subsequent
phases migrate OCR, summary generation, RAG, and document parsing from the
Java `hearqa-api` service. Java retains persistence, session lifecycle, and
payments; Python owns every model invocation.
"""

__version__ = "0.1.0"
