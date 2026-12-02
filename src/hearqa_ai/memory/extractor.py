"""Memory extractor — Haiku-driven fact extraction at chat-end.

Runs once per chat when the user marks it ended OR a 5-min idle timeout
fires (chat with > 4 user turns). Output flows into the user's
`pending` fact list; the user confirms / skips each one inline via the
MemoryConfirmCard, and confirmed facts persist into `USER_MEMORY#`.

Cost: ~$0.001 per chat-end (Haiku, ~500 input tokens, ~100 output
tokens). Skipped when:
  - Chat had < 4 user turns (insufficient signal).
  - Adi-general one-off Q&A with no personal context.
  - User has disabled memory in settings.
  - Live-audio chat where the transcripts are the OTHER party, not the
    user (we only read the user's own messages).
"""

from __future__ import annotations

import json
import re
import uuid

from hearqa_ai.chats.schemas import ChatMessage
from hearqa_ai.chats.service import get_store as get_chat_store
from hearqa_ai.live_ai.bedrock_stream import stream_claude_response
from hearqa_ai.live_ai.prompt_builder import ClaudeMessage
from hearqa_ai.logging_config import get_logger
from hearqa_ai.memory.user_memory import (
    MemoryCategory,
    PendingFact,
)
from hearqa_ai.memory.user_memory import (
    get_store as get_memory_store,
)
from hearqa_ai.shared.usage import report_ai_usage

log = get_logger(__name__)

MIN_USER_TURNS_FOR_EXTRACTION = 4
MAX_EXTRACTED_FACTS_PER_CHAT = 5

_EXTRACTION_PROMPT = """You are extracting stable facts about a user from one of their conversations. Read the conversation below carefully. Identify up to 5 facts about the USER that:

1. Are likely true beyond this conversation (long-lasting preference, role, study goal, hardware, communication style).
2. Would help a future conversation be more personalised.
3. Are NOT about this specific situation (an upcoming interview, today's exam, a one-off question).

EXCLUDE: health information, religious / political views, sexual orientation, employer-confidential names beyond what the user explicitly said. INCLUDE: career stage, technical preferences, study goals, mic setup, communication style.

Output ONLY a JSON array of objects matching the schema below. No prose. No code fences. If nothing extractable, output [].

Schema (each object):
  - "text": string (the fact, <=120 chars)
  - "category": one of "career" | "study" | "preferences" | "hardware" | "other"

Conversation (user's own messages only):
"""


async def extract_facts_from_chat(
    user_sub: str,
    chat_id: str,
    authorization: str | None = None,
) -> list[PendingFact]:
    """Run the Haiku extractor + stash anything new into the user's
    pending list. Returns the newly-pending facts.

    ``authorization`` (the caller's bearer token) lets us bill the
    extraction's Haiku cost to the profit-guard — it's an automatic,
    per-chat-end Claude call that would otherwise escape accounting.
    """
    chat_store = get_chat_store()
    chat = await chat_store.get(user_sub, chat_id)
    if chat is None:
        return []

    user_messages = [m for m in chat.messages if m.role == "user"]
    if len(user_messages) < MIN_USER_TURNS_FOR_EXTRACTION:
        return []

    memory_store = get_memory_store()
    state = await memory_store.get(user_sub)
    if not state.enabled:
        return []

    conversation_block = _format_user_messages(user_messages)
    raw, usage_in, usage_out = await _call_haiku(conversation_block)
    # Bill the extraction (Haiku; model_id=None → Java classifies as Haiku
    # premium). Best-effort, never blocks the result.
    await report_ai_usage(authorization, usage_in, usage_out, None)
    parsed = _parse_facts(raw)
    if not parsed:
        return []

    fresh: list[PendingFact] = []
    existing_texts = {f.text.strip().lower() for f in state.facts}
    existing_pending = {p.text.strip().lower() for p in state.pending}
    for entry in parsed[:MAX_EXTRACTED_FACTS_PER_CHAT]:
        text = entry["text"].strip()
        if not text:
            continue
        key = text.lower()
        if key in existing_texts or key in existing_pending:
            continue
        raw_category = entry["category"]
        category: MemoryCategory = (
            raw_category
            if raw_category in ("career", "study", "preferences", "hardware", "other")
            else "other"
        )
        pending = PendingFact(
            id=f"pend_{uuid.uuid4().hex[:12]}",
            text=text,
            category=category,
            sourceChatId=chat_id,
        )
        await memory_store.add_pending(user_sub, pending)
        existing_pending.add(key)
        fresh.append(pending)

    log.info(
        "memory_extraction_complete",
        user_sub=user_sub,
        chat_id=chat_id,
        extracted=len(fresh),
    )
    return fresh


def _format_user_messages(messages: list[ChatMessage]) -> str:
    """Pretty-print the user-only turns Haiku reads. Truncate any single
    message past 1k chars so a transcript-paste doesn't blow the prompt."""
    parts: list[str] = []
    for i, msg in enumerate(messages, 1):
        text = msg.content.strip()
        if len(text) > 1000:
            text = text[:1000] + "…"
        parts.append(f"User turn {i}:\n{text}")
    return "\n\n".join(parts)


async def _call_haiku(conversation_block: str) -> tuple[str, int | None, int | None]:
    """Single-shot Haiku call. Returns (raw output, input_tokens, output_tokens)."""
    accumulated = ""
    usage_in: int | None = None
    usage_out: int | None = None
    messages: list[ClaudeMessage] = [
        {"role": "user", "content": _EXTRACTION_PROMPT + conversation_block},
    ]
    async for evt in stream_claude_response(
        system_prompt="You are a careful fact-extractor.",
        messages=messages,
        temperature=0.1,
        max_tokens=600,
    ):
        if evt.get("kind") == "text":
            accumulated += str(evt.get("text", ""))
        elif evt.get("kind") == "stop":
            usage_in = evt.get("input_tokens")
            usage_out = evt.get("output_tokens")
            break
    return accumulated, usage_in, usage_out


def _parse_facts(raw: str) -> list[dict[str, str]]:
    """Lenient parse — strips code fences, accepts trailing prose,
    rejects anything that doesn't match the schema."""
    cleaned = re.sub(r"```json\s*|```\s*", "", raw).strip()
    # Pull just the first JSON array we see, in case the model wrapped
    # the output with explanatory prose despite our instruction.
    array_match = re.search(r"\[\s*(\{.*?\}\s*,?\s*)*]", cleaned, flags=re.DOTALL)
    candidate = array_match.group(0) if array_match else cleaned
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        log.warning("memory_extraction_unparseable", raw=raw[:500])
        return []
    if not isinstance(parsed, list):
        return []

    out: list[dict[str, str]] = []
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        text = entry.get("text")
        category = entry.get("category")
        if not isinstance(text, str) or not text.strip():
            continue
        if category not in ("career", "study", "preferences", "hardware", "other"):
            category = "other"
        out.append({"text": text.strip(), "category": category})
    return out
