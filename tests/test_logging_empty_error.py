"""An `error=` log field must never be empty.

`str()` on an httpx timeout is the empty string, so the idiomatic
`log.warning("x_failed", error=str(exc))` emits `error=` — recording THAT
something failed while destroying the only clue as to why. Worse, the line
looks healthy at a glance, so a provider timing out on every single request
reads as an occasional blip.

That is not hypothetical: archive.org was failing on every music search and
logging `ia_search_failed error=` each time. It went unnoticed until a
manual sweep showed the same empty error on 14 of 15 queries.
"""

from __future__ import annotations

import httpx

from hearqa_ai.logging_config import _never_log_an_empty_error


def _run(event: dict) -> dict:
    return _never_log_an_empty_error(None, "warning", dict(event))


def test_httpx_timeouts_stringify_to_nothing():
    """The root cause, pinned. If httpx ever changes this the processor
    becomes unnecessary — but until then it is load-bearing."""
    for exc in (httpx.ReadTimeout(""), httpx.ConnectTimeout(""), httpx.ConnectError("")):
        assert str(exc) == "", f"{type(exc).__name__} now stringifies — recheck this"


def test_an_empty_error_is_replaced():
    out = _run({"event": "ia_search_failed", "error": ""})
    assert out["error"], "an empty error field must never survive to the log"


def test_a_real_error_message_is_left_alone():
    out = _run({"event": "x_failed", "error": "connection refused"})
    assert out["error"] == "connection refused"


def test_events_without_an_error_field_are_untouched():
    out = _run({"event": "ia_search_ok", "count": 12})
    assert "error" not in out
    assert out["count"] == 12


def test_the_replacement_names_where_to_look():
    # The substitute has to be actionable, not just non-empty.
    out = _run({"event": "x_failed", "error": ""})
    assert "error_type" in out["error"] or out["error"].startswith("<")


def test_internet_archive_logs_the_exception_type():
    """The IA provider was the site that exposed this. Its handler now
    records the exception TYPE, which is the part that distinguishes a
    timeout from a refusal from a 5xx."""
    import inspect

    from hearqa_ai.home.providers import internet_archive

    src = inspect.getsource(internet_archive.search_internet_archive)
    assert "error_type" in src, "IA failures must record the exception type"
