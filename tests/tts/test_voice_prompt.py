"""Wave 6.2 — voice-aware prompt composition + voice lookup tests."""

from __future__ import annotations

from hearqa_ai.tts.polly import (
    DEFAULT_VOICE,
    LOCALE_TO_POLLY_VOICE,
    voice_for_locale,
)
from hearqa_ai.tts.voice_prompt import (
    VOICE_OUTPUT_GUIDANCE_BLOCK,
    compose_voice_aware_prompt,
)


def test_voice_prompt_block_carries_core_guidelines():
    """The block must mention the load-bearing voice rules. If we drop one,
    the per-turn replies regress (URLs in TTS, multi-paragraph replies, etc.)."""
    block = VOICE_OUTPUT_GUIDANCE_BLOCK
    assert "sentences" in block.lower()
    assert "contractions" in block.lower()
    assert "url" in block.lower()
    assert "markdown" in block.lower()
    assert "ssml" in block.lower()
    assert "sent the full answer to chat" in block.lower()


def test_compose_voice_aware_prompt_inserts_block_between_mode_and_memory():
    """Order is load-bearing: mode → voice → memory → project → tail.
    The composer must respect that order so format rules outrank facts."""
    out = compose_voice_aware_prompt(
        mode_prompt="MODE",
        voice_output=True,
        memory_block="MEMORY",
        project_block="PROJECT",
        tail="TAIL",
    )
    pos_mode = out.index("MODE")
    pos_voice = out.index("VOICE OUTPUT MODE")
    pos_memory = out.index("MEMORY")
    pos_project = out.index("PROJECT")
    pos_tail = out.index("TAIL")
    assert pos_mode < pos_voice < pos_memory < pos_project < pos_tail


def test_compose_voice_aware_prompt_skips_block_when_disabled():
    out = compose_voice_aware_prompt(
        mode_prompt="MODE",
        voice_output=False,
        memory_block="MEMORY",
    )
    assert "VOICE OUTPUT MODE" not in out
    assert "MODE" in out
    assert "MEMORY" in out


def test_voice_for_locale_returns_default_when_unknown():
    assert voice_for_locale("xx") == DEFAULT_VOICE
    assert voice_for_locale(None) == DEFAULT_VOICE


def test_voice_for_locale_picks_neural_voice_per_locale():
    """Every HearQA locale must map to a Polly Neural voice. If this
    breaks we ship silent failures on TTS for some users."""
    assert voice_for_locale("en").voice_id == "Joanna"
    assert voice_for_locale("pt").voice_id == "Camila"
    assert voice_for_locale("es").voice_id == "Lupe"
    assert voice_for_locale("fr").voice_id == "Lea"
    assert voice_for_locale("de").voice_id == "Vicki"
    assert voice_for_locale("ja").voice_id == "Kazuha"
    assert voice_for_locale("ko").voice_id == "Seoyeon"
    assert voice_for_locale("hi").voice_id == "Kajal"


def test_voice_for_locale_honors_override():
    """Settings → Your Adi will let the user pick a male alt. Override
    must apply but keep the locale's language_code so SSML lexicon
    still resolves."""
    base = voice_for_locale("pt")
    override = voice_for_locale("pt", "Thiago")
    assert override.voice_id == "Thiago"
    assert override.language_code == base.language_code


def test_voice_for_locale_strips_region_suffix():
    """User locale comes in as 2-letter (en/pt/etc.) but we should also
    accept en-US / pt-BR for robustness."""
    assert voice_for_locale("en-US").voice_id == "Joanna"
    assert voice_for_locale("pt-BR").voice_id == "Camila"
    assert voice_for_locale("PT").voice_id == "Camila"  # case-insensitive


def test_locale_to_polly_voice_uses_neural_engine_only():
    """Polly Neural is the cost/quality target. Standard engine would
    save ~30% on cost but loses the conversational naturalness the
    voice prompt block depends on."""
    for voice in LOCALE_TO_POLLY_VOICE.values():
        assert voice.engine == "neural"
