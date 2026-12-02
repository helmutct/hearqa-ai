"""The chat's main route must BE the chat handler, and must require auth.

This pins a bug that ran in production from 2026-08-15 to 2026-09-03. A helper
function was inserted between ``@router.post("/{chat_id}/messages")`` and
``post_message``, so the decorator registered the HELPER as the route. The
endpoint answered ``200`` with a JSON list of tool names:

    ["recommend_similar","pause_resume","skip_track","open_app", ...]

Two consequences, both silent:

* **Every chat mode stopped replying.** Adi, Conversation, Challenge and
  Practice all POST here. Nothing raised — the caller got a valid ``200`` with
  the wrong body, so there were no logs, no alarms, no error rate.
* **The route lost its authentication.** ``post_message`` declares
  ``Depends(get_user_sub)``; the helper declares nothing, so an unauthenticated
  POST was answered.

Why nothing caught it: every existing test calls ``post_message`` (or the
functions under it) directly. A test that imports the function proves the
function works — it says nothing about which function the ROUTE points at.
That is the gap these tests close, so they deliberately assert on the FastAPI
route table rather than on any importable symbol.
"""

from __future__ import annotations

import inspect

import pytest
from fastapi.routing import APIRoute

from hearqa_ai.chats.router import post_message, router


def _message_route() -> APIRoute:
    """The registered route for POST /{chat_id}/messages."""
    for route in router.routes:
        if isinstance(route, APIRoute) and route.path.endswith("/{chat_id}/messages"):
            if "POST" in route.methods:
                return route
    pytest.fail("POST /{chat_id}/messages is not registered at all")


def test_the_route_points_at_the_chat_handler() -> None:
    """The single assertion that would have caught the outage. Asserting on
    the endpoint the ROUTER holds, not on the imported function, is the whole
    point: the imported function was fine throughout."""
    assert _message_route().endpoint is post_message


def test_the_route_requires_authentication() -> None:
    """The handler that was accidentally registered took no parameters, so it
    inherited no dependency — the endpoint answered anyone. Any handler here
    must resolve a user."""
    endpoint = _message_route().endpoint
    params = inspect.signature(endpoint).parameters
    assert "user_sub" in params, "the message route resolves no user"

    default = params["user_sub"].default
    assert default is not inspect.Parameter.empty
    assert "get_user_sub" in repr(default), f"unexpected auth dependency: {default!r}"


def test_the_route_streams_rather_than_returning_a_value() -> None:
    """The wrong handler returned a plain ``set`` of strings, which FastAPI
    happily serialised as a JSON array. A shape check catches that class of
    mistake even when a future handler is neither of these two functions."""
    endpoint = _message_route().endpoint
    assert inspect.iscoroutinefunction(endpoint), "the chat handler must be async"

    returns = inspect.signature(endpoint).return_annotation
    assert "StreamingResponse" in str(returns), f"not a streaming endpoint: {returns}"


def test_the_test_only_helper_is_not_a_route() -> None:
    """`_build_tool_registry_names` exists for a prompt-vs-capability guard in
    the test suite. It must never be reachable over HTTP."""
    from hearqa_ai.chats.router import _build_tool_registry_names

    registered = {r.endpoint for r in router.routes if isinstance(r, APIRoute)}
    assert _build_tool_registry_names not in registered


def test_every_route_on_this_router_resolves_a_user() -> None:
    """Generalises the fix. The chat router carries a user's conversations and
    documents; a handler here that resolves nobody is either a bug or needs an
    explicit exemption. `/anon` is the one intentional exception — it serves
    the logged-out landing demo."""
    exempt = {"/anon"}

    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path in exempt:
            continue
        params = inspect.signature(route.endpoint).parameters
        assert "user_sub" in params or "request" in params, (
            f"{route.methods} {route.path} resolves no user"
        )
