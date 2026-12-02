"""Search the open web, as a tool the agent may choose.

WHY THIS IS A NESTED REQUEST RATHER THAN A TOOL IN THE SAME CALL
================================================================
Vertex rejects a request carrying both function declarations and `google_search`:

    400 INVALID_ARGUMENT — "Multiple tools are supported only when they are all
    search tools."

Merging them into a single tool entry returns 200 and is silently ungrounded
(`grounding_chunks` empty, the model answering from its own weights). See
`gemini_tools.search_only_tools` for the measurements.

So the grounded call is its own request, wrapped as an ordinary executor. The
outer loop keeps its shape — the model picks `web_search` the way it picks
`find_vod` — and a combined ask ("what's in cinemas that I also have?") becomes
two rounds rather than one impossible request.

WHAT COMES BACK
===============
The grounded ANSWER plus its SOURCES, as text. Not raw links: the caller is a
voice turn that may be read aloud, and the outer model needs prose it can
summarise into one or two sentences. Sources are appended so the product's
existing TRUST rule ("name the source") extends to the web unchanged.
"""

from __future__ import annotations

import asyncio
from typing import Any

from google.genai import types

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.gemini_tools import search_only_tools
from hearqa_ai.video.vertex_client import get_vertex_client

log = get_logger(__name__)

WEB_SEARCH_TOOL_NAME = "web_search"

WEB_SEARCH_TOOL: dict[str, Any] = {
    "name": WEB_SEARCH_TOOL_NAME,
    "description": (
        "Search the open web for CURRENT information: news, sports results, "
        "prices, opening times, what is in cinemas, anything that changes over "
        "time or is not in the user's own library. Use it rather than answering "
        "from memory whenever the answer could have changed since training."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What to search for, as a plain question or phrase.",
            }
        },
        "required": ["query"],
    },
}

#: How many sources to name. Enough to be checkable, few enough to be read
#: aloud — this text is summarised by a model told to reply in one or two
#: sentences, and a list of nine domains crowds out the answer.
MAX_SOURCES = 4

#: A grounded call is a full model round trip inside another one. Past this the
#: user has been waiting in silence long enough that answering "I couldn't look
#: that up" is better than continuing to wait.
TIMEOUT_S = 12.0


def _sources(response: Any) -> list[str]:
    """Domains behind a grounded answer, best-effort.

    Defensive throughout: `grounding_metadata` is absent on an ungrounded reply,
    and a missing citation must never turn a good answer into an exception.
    """
    try:
        metadata = response.candidates[0].grounding_metadata
        chunks = list(metadata.grounding_chunks or [])
    except (AttributeError, IndexError, TypeError):
        return []

    seen: list[str] = []
    for chunk in chunks:
        web = getattr(chunk, "web", None)
        if web is None:
            continue
        label = str(getattr(web, "title", "") or getattr(web, "uri", "") or "").strip()
        if label and label not in seen:
            seen.append(label)
        if len(seen) >= MAX_SOURCES:
            break
    return seen


async def execute_web_search(raw_input: dict[str, Any]) -> dict[str, Any]:
    """Run one grounded search. Returns the standard executor envelope.

    NEVER RAISES for an upstream failure. The outer loop can say "I couldn't
    look that up" and still answer from its other tools; an exception here would
    lose the whole turn, including work already done in earlier rounds.
    """
    query = str(raw_input.get("query") or "").strip()
    if not query:
        return {"content": "No search query was given.", "is_error": True}

    settings = get_settings()
    client = get_vertex_client()

    try:
        response = await asyncio.wait_for(
            asyncio.to_thread(
                client.models.generate_content,
                model=settings.vertex_voice_model_id,
                contents=[
                    types.Content(
                        role="user", parts=[types.Part.from_text(text=query)]
                    )
                ],
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    tools=search_only_tools(),
                ),
            ),
            timeout=TIMEOUT_S,
        )
    except TimeoutError:
        log.warning("web_search_timeout", query=query[:80])
        return {"content": "The web search timed out.", "is_error": True}
    except Exception as exc:
        log.warning("web_search_failed", error=f"{type(exc).__name__}")
        return {"content": "The web search failed.", "is_error": True}

    answer = (getattr(response, "text", "") or "").strip()
    sources = _sources(response)

    if not answer:
        # An empty grounded reply is a real outcome (a blocked query, nothing
        # found). Saying so lets the outer model tell the user honestly rather
        # than inventing something to fill the silence.
        return {"content": "The web search returned nothing.", "is_error": False}

    # UNGROUNDED IS REPORTED, NOT HIDDEN. If the search tool did not actually
    # fire, this answer came from the model's own weights and is exactly what
    # the user asked us NOT to rely on. The outer model is told so it can hedge.
    if not sources:
        log.info("web_search_ungrounded", query=query[:80])
        return {
            "content": f"{answer}\n\n(No sources were returned for this — treat it as uncertain.)",
            "is_error": False,
        }

    log.info("web_search", query=query[:80], sources=len(sources))
    return {"content": f"{answer}\n\nSources: {', '.join(sources)}", "is_error": False}
