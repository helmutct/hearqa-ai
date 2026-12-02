"""Bedrock payload-builder unit tests (B2 + B3 wire shape).

We assert the actual JSON we send to Bedrock so any drift in the
Anthropic Messages API shape — or in our prompt caching configuration —
fails loudly here before it gets to Bedrock.
"""

from __future__ import annotations

import json

from hearqa_ai.live_ai.bedrock_stream import build_anthropic_payload
from hearqa_ai.live_ai.prompt_builder import ClaudeMessage


def _user(content: str) -> ClaudeMessage:
    return ClaudeMessage(role="user", content=content)


def _asst(content: str) -> ClaudeMessage:
    return ClaudeMessage(role="assistant", content=content)


# ---- Messages API shape ------------------------------------------------------


def test_payload_carries_messages_array_verbatim() -> None:
    payload = build_anthropic_payload(
        system_prompt="You are a helper.",
        messages=[_user("hi"), _asst("hello"), _user("question?")],
    )
    assert payload["messages"] == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "question?"},
    ]


def test_payload_is_serialisable_to_json() -> None:
    """The full body must round-trip through json.dumps so Bedrock can
    parse it — TypedDict gotchas around non-string keys would fail here."""
    payload = build_anthropic_payload(
        system_prompt="System.",
        messages=[_user("hi")],
    )
    blob = json.dumps(payload)
    assert json.loads(blob)["messages"][0]["role"] == "user"


def test_anthropic_version_is_pinned() -> None:
    payload = build_anthropic_payload(
        system_prompt="System.",
        messages=[_user("hi")],
    )
    assert payload["anthropic_version"] == "bedrock-2023-05-31"


# ---- Prompt caching (B3) -----------------------------------------------------


def test_caching_enabled_wraps_system_in_text_block_with_cache_control() -> None:
    """The cache_control breakpoint must land on the system prompt and
    request the 1-hour TTL the plan committed to."""
    payload = build_anthropic_payload(
        system_prompt="You are a careful interview assistant.",
        messages=[_user("hi")],
        enable_caching=True,
    )

    system = payload["system"]
    assert isinstance(system, list)
    assert len(system) == 1
    block = system[0]
    assert block["type"] == "text"
    assert block["text"] == "You are a careful interview assistant."
    assert block["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_caching_enabled_omits_anthropic_beta_field() -> None:
    """Prompt caching + 1h TTL went GA on Bedrock. The prior
    ``prompt-caching-2024-07-31`` + ``extended-cache-ttl-2025-04-11``
    opt-ins are now rejected with ``ValidationException: invalid
    beta flag`` — keep this test pinned so a future re-introduction
    of the stale flag fails here instead of in prod."""
    payload = build_anthropic_payload(
        system_prompt="System.",
        messages=[_user("hi")],
        enable_caching=True,
    )
    assert "anthropic_beta" not in payload
    # The actual cache directive — ``cache_control`` on a system text
    # block, with ``ttl: "1h"`` — IS the GA API. Pin it so a future
    # refactor doesn't accidentally drop the caching itself.
    system = payload["system"]
    assert isinstance(system, list) and len(system) == 1
    assert system[0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_caching_disabled_falls_back_to_flat_system_string() -> None:
    """Lets us turn caching off cleanly (e.g. for tests or a future
    rollback) without changing call sites."""
    payload = build_anthropic_payload(
        system_prompt="System.",
        messages=[_user("hi")],
        enable_caching=False,
    )
    assert payload["system"] == "System."
    assert "anthropic_beta" not in payload


def test_empty_system_prompt_omits_system_field_entirely() -> None:
    """No system content = no system field. Also no beta headers, since
    there's nothing to cache."""
    payload = build_anthropic_payload(
        system_prompt="",
        messages=[_user("hi")],
        enable_caching=True,
    )
    assert "system" not in payload
    assert "anthropic_beta" not in payload


def test_whitespace_only_system_prompt_omits_system_field() -> None:
    payload = build_anthropic_payload(
        system_prompt="   \n\t ",
        messages=[_user("hi")],
        enable_caching=True,
    )
    assert "system" not in payload
    assert "anthropic_beta" not in payload
