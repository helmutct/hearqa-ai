"""Session-topic category classification.

Maps a user-entered session subject ("Quicksort time complexity",
"Q3 contract renewal with Acme", "AWS Solutions Architect prep") to one
of the SessionCategory enum values for analytics and admin filtering.

Single Bedrock call per session per first-AI-fire. PydanticAI handles
the tool_use plumbing so the result is a typed `CategoryResponse`, not
a string we have to regex.

Public surface: `classify_subject` — called IN-PROCESS by
`live_ai/router.py`. The `POST /v1/category-classify` HTTP route that used
to front this was removed: its only caller was the frontend's `ai-live.ts`,
which the move to `/v1/chats` streaming made obsolete. Classification never
needed to be a network hop from the same Lambda that consumes it.
"""

from hearqa_ai.category.agent import classify_subject

__all__ = ["classify_subject"]
