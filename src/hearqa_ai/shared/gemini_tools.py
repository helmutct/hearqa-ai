"""One tool registry, two model vendors.

WHY THIS EXISTS
===============
The product has two agent paths that pull in opposite directions, and until now
they could not share capabilities:

    AUDIO   music app -> /v1/voice/understand -> Gemini
            structured intent, SIX transport verbs, NO tools
    TEXT    website   -> /v1/chats            -> Claude on Bedrock
            the full tool loop (media, documents), NO audio input

Claude on Bedrock cannot accept audio; Gemini had no tool loop wired. That fork
is why asking the music app "what does my contract say?" falls through to
`searchMusic(query)` and searches YouTube for the words — measured, see
`hearqa-music/src/lib/voice/useAmbient.ts`.

THE FIX IS A FORMAT SHIM, NOT A SECOND REGISTRY.
================================================
The executors in `home/chat_tools.py` are already provider-neutral: plain
`dict -> dict` returning `{content, is_error, action}`, with no Bedrock types
anywhere. Only the SCHEMA WRAPPER differs between vendors:

    Anthropic   {"name", "description", "input_schema": {...}}
    Gemini      {"name", "description", "parameters":   {...}}

The inner JSON Schema is identical — audited across every tool, the only keys in
use are type / properties / required / enum / items / description. So this module
renames one key and nothing else.

**There must never be a second list of tools.** Two registries drift, and the
drift is invisible until a user asks the one app that lost a capability. Every
function here derives from the SAME `chat_tools` schemas the Bedrock path uses;
`test_gemini_tools.py` asserts both vendors expose an identical set of names.
"""

from __future__ import annotations

from typing import Any, Iterable

# Keys Gemini's function-declaration schema does not accept. Empty today — the
# audit found the tools use only standard JSON Schema — but named so a future
# tool that adds `$ref` or `oneOf` fails LOUDLY here rather than being silently
# rejected by the API with an opaque 400.
_UNSUPPORTED_SCHEMA_KEYS = frozenset({"$ref", "$schema", "oneOf", "anyOf", "allOf", "not"})


class UnsupportedToolSchema(ValueError):
    """A tool uses JSON Schema that Gemini cannot express.

    Raised at conversion time, on our side, with the offending tool named —
    rather than letting Gemini reject the whole request with a 400 that says
    nothing about which of fourteen tools caused it.
    """


def _assert_expressible(name: str, schema: Any, path: str = "") -> None:
    """Walk a JSON Schema and reject constructs Gemini cannot take."""
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key in _UNSUPPORTED_SCHEMA_KEYS:
                raise UnsupportedToolSchema(
                    f"tool {name!r} uses {key!r} at {path or '<root>'}, which "
                    f"Gemini function declarations do not support"
                )
            _assert_expressible(name, value, f"{path}.{key}" if path else key)
    elif isinstance(schema, list):
        for i, item in enumerate(schema):
            _assert_expressible(name, item, f"{path}[{i}]")


def to_gemini_declaration(tool: dict[str, object]) -> dict[str, object]:
    """One Anthropic tool schema -> one Gemini function declaration.

    The rename is the whole transformation. `input_schema` becomes `parameters`;
    name and description pass through untouched, because they are load-bearing
    prompt text that both vendors read the same way.

    A tool with no parameters still gets an empty object schema — Gemini rejects
    a declaration whose `parameters` is absent, where Anthropic tolerates it.
    """
    name = str(tool.get("name") or "")
    if not name:
        raise UnsupportedToolSchema("a tool schema has no name")

    params = tool.get("input_schema") or {"type": "object", "properties": {}}
    _assert_expressible(name, params)

    return {
        "name": name,
        "description": str(tool.get("description") or ""),
        "parameters": params,
    }


def to_gemini_tools(tools: Iterable[dict[str, object]]) -> list[dict[str, object]]:
    """The whole registry, in the shape Gemini's `tools=` expects.

    Gemini takes ONE tool entry holding many `function_declarations`, where
    Anthropic takes a list of tools — hence the extra nesting here rather than a
    plain map.
    """
    declarations = [to_gemini_declaration(t) for t in tools]
    return [{"function_declarations": declarations}]


#: The tools list for a grounded, SEARCH-ONLY request. Nothing else may ride
#: along with it — see `search_only_tools` for why.
GOOGLE_SEARCH_TOOL: dict[str, object] = {"google_search": {}}


def search_only_tools() -> list[dict[str, object]]:
    """The tools list for a grounded web-search request, on its OWN.

    VERTEX FORBIDS MIXING GROUNDING WITH FUNCTION DECLARATIONS. This function
    used to be `with_google_search(tools)`, which appended grounding to the
    registry, and its docstring claimed Gemini "supports built-in tools and
    custom functions in the SAME request". Measured against the live API, that
    is false:

        functions only                 -> 200
        google_search only             -> 200, grounding_metadata with 9 chunks
        BOTH, as two tool entries      -> 400 INVALID_ARGUMENT
           "Multiple tools are supported only when they are all search tools."

    A THIRD SHAPE IS WORSE THAN THE ERROR, and is why this note is long. Merging
    both into one tool entry (`{"function_declarations": [...], "google_search":
    {}}`) returns **200** — and is silently NOT grounded: `grounding_chunks` is
    empty and the model answers "I can't tell you who won the World Cup" from
    the function-tool persona. That shape would have shipped a web-search
    capability that never searches, reporting success the whole time.

    So grounding is its own request. `web_search` (`shared/web_search.py`)
    wraps one and is offered to the outer loop as an ordinary tool, which keeps
    the model's choice explicit and the citations attached to the result.
    """
    return [GOOGLE_SEARCH_TOOL]


def tool_names(tools: Iterable[dict[str, object]]) -> set[str]:
    """Every tool name in a registry, whichever vendor's shape it is in.

    Used by the drift test: the two vendors must offer the SAME capabilities,
    and the failure mode being prevented is a user asking the one app whose
    registry quietly lost a tool.
    """
    names: set[str] = set()
    for tool in tools:
        if "function_declarations" in tool:
            for decl in tool["function_declarations"]:  # type: ignore[index]
                names.add(str(decl.get("name") or ""))
        elif tool.get("name"):
            names.add(str(tool["name"]))
    return names - {""}
