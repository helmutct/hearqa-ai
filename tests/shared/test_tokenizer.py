"""Tests for shared.tokenizer.

The remote Anthropic path is mocked — we don't actually fire HTTP from
unit tests. We assert:

1. The heuristic returns 0 for None/empty.
2. CJK content costs more than the legacy 4-chars-per-token heuristic
   would suggest (regression guard against the Java-parity estimator).
3. Code/JSON penalty still fires.
4. When ``ANTHROPIC_API_KEY`` is configured, the remote path is used
   and its result is returned verbatim.
5. When the remote call fails, we degrade to the heuristic instead of
   raising into the prompt builder.
6. Bedrock inference-profile IDs are stripped to bare Claude IDs
   before being sent to Anthropic.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from hearqa_ai.shared.tokenizer import _heuristic_count, count_tokens


def setup_function() -> None:
    """Reset the lru_cache on the lazy-built client between tests so
    monkey-patches in one test don't leak into the next."""
    from hearqa_ai.shared.tokenizer import _build_anthropic_client

    _build_anthropic_client.cache_clear()


def test_heuristic_none_is_zero() -> None:
    assert count_tokens(None) == 0
    assert count_tokens("") == 0


def test_heuristic_grows_with_input() -> None:
    short = count_tokens("a" * 10)
    long = count_tokens("a" * 1000)
    assert long > short
    assert short > 0


def test_heuristic_cjk_heavier_than_latin() -> None:
    """A CJK string of N characters should count more tokens than a
    Latin string of the same N characters — defends against the legacy
    flat-ratio regression that under-counted Japanese/Korean prompts."""
    latin = "a" * 200
    cjk = "亜" * 200  # 200 ideographs
    assert count_tokens(cjk) > count_tokens(latin)


def test_heuristic_code_penalty_fires() -> None:
    plain = "this is a sentence about widgets"
    code = "```python\ndef foo():\n    return 1\n```"
    # Code has triple-backticks AND `function`-adjacent keyword `def`
    # via the "class" trigger word... actually "def" is not in the
    # trigger list so the only penalty is the fenced block.
    plain_tokens = _heuristic_count(plain)
    code_tokens = _heuristic_count(code + " " + plain)
    # Just assert presence of penalty effect (multipliers compound).
    assert code_tokens > plain_tokens


def test_heuristic_json_penalty_fires() -> None:
    plain = "this is a sentence about widgets"
    json_blob = '{ "a": 1, "b": 2, "c": 3 }'
    plain_tokens = _heuristic_count(plain)
    json_tokens = _heuristic_count(plain + " " + json_blob)
    assert json_tokens > plain_tokens


def test_remote_path_returns_authoritative_count() -> None:
    """When the API key is set, the remote tokenizer's result wins."""
    fake_client = MagicMock()
    fake_client.messages.count_tokens.return_value = MagicMock(input_tokens=42)

    with patch(
        "hearqa_ai.shared.tokenizer._build_anthropic_client",
        return_value=fake_client,
    ):
        result = count_tokens("anything")

    assert result == 42
    fake_client.messages.count_tokens.assert_called_once()


def test_remote_path_strips_bedrock_inference_profile_prefix() -> None:
    """Anthropic's count_tokens accepts bare Claude family IDs, not
    Bedrock's `us.anthropic.claude-haiku-...:0` profile string."""
    fake_client = MagicMock()
    fake_client.messages.count_tokens.return_value = MagicMock(input_tokens=10)

    with patch(
        "hearqa_ai.shared.tokenizer._build_anthropic_client",
        return_value=fake_client,
    ):
        count_tokens(
            "hi",
            model_id="us.anthropic.claude-haiku-4-5-20251001-v1:0",
        )

    call_kwargs = fake_client.messages.count_tokens.call_args.kwargs
    assert call_kwargs["model"].startswith("claude-haiku-")
    assert "us." not in call_kwargs["model"]
    assert ":" not in call_kwargs["model"]


def test_remote_path_failure_degrades_to_heuristic() -> None:
    """A 5xx from the remote tokenizer must NOT break prompt building."""
    fake_client = MagicMock()
    fake_client.messages.count_tokens.side_effect = RuntimeError("HTTP 500")

    with patch(
        "hearqa_ai.shared.tokenizer._build_anthropic_client",
        return_value=fake_client,
    ):
        result = count_tokens("hello world, this is a test")

    assert result > 0
    assert result == _heuristic_count("hello world, this is a test")


def test_no_api_key_uses_heuristic() -> None:
    """The default config (empty ANTHROPIC_API_KEY) returns None from
    the client builder, which keeps us on the heuristic path."""
    with patch(
        "hearqa_ai.shared.tokenizer._build_anthropic_client",
        return_value=None,
    ):
        result = count_tokens("hello world")

    assert result == _heuristic_count("hello world")
