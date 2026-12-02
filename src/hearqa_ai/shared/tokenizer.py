"""Claude token counting.

Two-mode operation:

1. **Authoritative** — when ``ANTHROPIC_API_KEY`` is set, call
   ``anthropic.Anthropic().messages.count_tokens(...)`` (the official
   tokenizer endpoint). This returns the exact token count Claude itself
   sees, byte-for-byte. The count-tokens endpoint is on the free tier so
   no billing concern even though we never use this key for generation.

2. **Local heuristic** — when the env var is unset, fall back to a
   sharpened character-frequency estimator that accounts for:

   - Latin script: roughly 4 chars/token
   - CJK (Chinese, Japanese, Korean): roughly 1.5 chars/token — each
     ideograph is its own BPE token in Claude's vocab
   - Whitespace + punctuation: amortised into the script counts
   - Code/JSON penalty (extra structural tokens around braces/parens)

The previous heuristic was a flat 4 chars/token regardless of script,
drifting 30 %+ on multilingual prompts (CJK and many European
extended-Latin scripts use multi-byte glyphs that don't fit the
English-trained ratio).

Why the budget guard cares: the system tops out at
``MAX_CONTEXT_TOKENS = 6000`` (a HearQA-imposed quality cap, well under
Claude's 200 k window). An over-estimate by the heuristic causes a
useful prompt to be silently truncated to the minimal-fallback shape;
an under-estimate lets a wordier-than-expected prompt through. Neither
crashes anything — the model accepts both — but they both degrade
response quality.

Latency: the remote path adds ~80 ms p50 per prompt build. We've
already paid for the Bedrock call we're about to make; another 80 ms
inside the build path is acceptable. The local path is sub-millisecond.
"""

from __future__ import annotations

from functools import lru_cache

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


# CJK Unified Ideographs ranges that count ~1 token per character.
# Not exhaustive but covers the dominant scripts (Han, Hiragana,
# Katakana, Hangul, full-width punctuation, extension-A).
_CJK_RANGES: tuple[tuple[int, int], ...] = (
    (0x3040, 0x309F),  # Hiragana
    (0x30A0, 0x30FF),  # Katakana
    (0x3400, 0x4DBF),  # CJK Extension A
    (0x4E00, 0x9FFF),  # CJK Unified
    (0xAC00, 0xD7AF),  # Hangul Syllables
    (0xFF00, 0xFFEF),  # Half/full-width forms
)


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CJK_RANGES)


def _heuristic_count(text: str) -> int:
    """Sharpened script-aware estimate of Claude tokens.

    Splits the input into CJK and non-CJK character pools, applies
    different chars-per-token ratios, then adds the code/JSON
    structural penalty the legacy estimator carried.
    """
    if not text:
        return 0

    cjk_chars = 0
    other_chars = 0
    for ch in text:
        if _is_cjk(ch):
            cjk_chars += 1
        else:
            other_chars += 1

    # 1.5 chars / token for CJK is an empirical fit against actual
    # Claude tokenization on JA/KO/ZH session subjects we've sampled.
    # The 4-chars / token Latin ratio is the canonical Anthropic
    # estimate for English prose.
    base = (cjk_chars * 2 // 3) + (other_chars // 4)

    if "```" in text or "function" in text or "class" in text:
        base = int(base * 1.2)
    if "{" in text and "}" in text:
        base = int(base * 1.1)
    return base


@lru_cache(maxsize=1)
def _build_anthropic_client():  # type: ignore[no-untyped-def]
    """Build the anthropic.Anthropic() client once per warm container.

    Returns None when no API key is configured — caller falls back to
    the local heuristic. We deliberately don't import the anthropic
    package at module-import time so the cold-start path stays slim
    when the key isn't set.
    """
    api_key = get_settings().anthropic_api_key
    if not api_key:
        return None
    from anthropic import Anthropic  # local import — only on the authoritative path

    return Anthropic(api_key=api_key)


def count_tokens(text: str | None, *, model_id: str | None = None) -> int:
    """Return the token count of ``text`` under Claude's tokenizer.

    Picks the authoritative remote tokenizer when ``ANTHROPIC_API_KEY``
    is set; otherwise returns the sharpened script-aware local
    heuristic. Returns 0 for None/empty input either way.

    ``model_id`` lets callers count under a specific Claude model. When
    omitted, defaults to the configured primary Bedrock model.
    Anthropic's count-tokens endpoint expects the bare Claude family
    identifier, not Bedrock's `us.anthropic.claude-...:0` profile
    string — we normalise the prefix before sending.
    """
    if not text:
        return 0

    client = _build_anthropic_client()
    if client is None:
        return _heuristic_count(text)

    # Strip Bedrock inference-profile prefix ("us." / "eu.") and the
    # trailing version suffix Anthropic doesn't recognise.
    bedrock_id = model_id or get_settings().bedrock_primary_model_id
    anthropic_id = bedrock_id
    for prefix in ("us.", "eu.", "ap.", "apac.", "ca."):
        if anthropic_id.startswith(prefix):
            anthropic_id = anthropic_id[len(prefix):]
            break
    if anthropic_id.startswith("anthropic."):
        anthropic_id = anthropic_id[len("anthropic."):]
    # Anthropic IDs follow `claude-<family>-<version>-<date>` (no `:0`).
    if ":" in anthropic_id:
        anthropic_id = anthropic_id.split(":", 1)[0]

    try:
        result = client.messages.count_tokens(
            model=anthropic_id,
            messages=[{"role": "user", "content": text}],
        )
        return int(result.input_tokens)
    except Exception as exc:
        log.warning(
            "anthropic_count_tokens_failed",
            error=str(exc),
            model_id=anthropic_id,
        )
        return _heuristic_count(text)
