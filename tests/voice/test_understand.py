"""Voice commands must survive a language mismatch.

WHAT THIS REPLACES
==================
Measured on a real device, "Adi, toca Raul Seixas":

    language pinned to the device locale (en-US) -> "Okay, so there's no change."
    language auto-detected                       -> "Адже то ка Раул Сейшас"

The second is the diagnosis: Whisper heard the phonemes correctly and chose
the wrong language, writing Portuguese in Cyrillic. That is structural — it
pads every clip to a 30-second window and picks the language by argmax with no
confidence floor, so a 3-second command is ~11% signal.

These tests pin the parts of the replacement that can be checked without a
network call. The premise itself — that the model returns proper nouns in
their own script — can only be proven against real audio, which is what the
corpus is for.
"""

from __future__ import annotations

import base64

import pytest

from hearqa_ai.shared.errors import ValidationError
from hearqa_ai.voice.agent import _PROMPT, _decode_audio
from hearqa_ai.voice.schemas import MAX_AUDIO_BASE64_LEN, VoiceIntent


class TestTheInstructionThatCarriesTheDesign:
    """The prompt is the product here. If these strings drift, the feature
    silently regresses to the behaviour that made a Brazilian user unable to
    ask for Pink Floyd."""

    def test_it_forbids_transliterating_names(self) -> None:
        # The single rule the whole endpoint exists to enforce.
        assert "PROPER NOUNS HAVE NO LANGUAGE" in _PROMPT
        assert "NATIVE TO THE NAME" in _PROMPT

    def test_it_states_the_code_switching_case(self) -> None:
        # "toca" is Portuguese, "Pink Floyd" is not. Whisper must pick one
        # language for both; the model must not.
        assert "DIFFERENT LANGUAGES" in _PROMPT
        assert "Pink Floyd" in _PROMPT
        assert "Chitãozinho" in _PROMPT

    def test_it_carries_the_counter_examples_not_just_the_rule(self) -> None:
        # An abstract instruction is far weaker than a worked example. Both
        # wrong-answers are named explicitly so the model has something to
        # avoid, not just something to aim at.
        assert "Pinque Floid" in _PROMPT
        assert "Пинк Флойд" in _PROMPT

    def test_it_forbids_inventing_a_name(self) -> None:
        # A wrong song playing loudly across the room is worse than silence —
        # the user cannot undo it without finding the device.
        assert "NEVER COMPLETE, SUGGEST OR GUESS" in _PROMPT

    def test_it_forbids_completing_a_famous_title(self) -> None:
        # MEASURED, not hypothetical. The first prompt said only "never invent
        # a name" and the model still returned:
        #   "toca Raul Seixas" -> title "Ouro de Tolo"
        #   "play Pink Floyd"  -> title "Wish You Were Here"
        # Both are the artist's best-known song and neither was spoken. The
        # rule had to name the behaviour explicitly, with those examples.
        assert "Ouro de Tolo" in _PROMPT
        assert "Wish You Were Here" in _PROMPT

    def test_it_states_that_most_speech_is_not_a_command(self) -> None:
        # ALSO MEASURED. Given "I think the weather is nice today" the model
        # returned artist "Pink Floyd" — inventing a request from a sentence
        # that contained none. The microphone hears a whole room, so the
        # common case is speech that is not addressed to us, and the prompt
        # has to say so.
        # Section renamed with the wake-word removal ("NOT EVERY CAPTURE IS A
        # COMMAND") — the rule is unchanged and MORE important now: without a
        # wake word, an accidental tap is the only thing standing between a
        # television and a search.
        assert "NOT EVERY CAPTURE IS A COMMAND" in _PROMPT
        assert "weather is nice today" in _PROMPT

    def test_A_TAP_IS_THE_ADDRESSING_no_wake_word_required(self) -> None:
        # THE CHANGE. On a phone the user presses a button to talk, so
        # requiring "Adi" added a word to every sentence — and forgetting it
        # meant the command was DISCARDED SILENTLY (`useAmbient.ts` returns
        # early on `addressed:false`, with no error and no notice). Worse, each
        # miss tightened the mic thresholds, so forgetting it repeatedly made
        # the app progressively less sensitive.
        #
        # A wake word is for devices with no buttons. This is a screen the user
        # just touched.
        assert "THERE IS NO WAKE WORD" in _PROMPT
        assert "the tap IS" in _PROMPT
        # The old rule must be gone, not merely contradicted somewhere else.
        assert "Set addressed=true ONLY if the speaker actually said it" not in _PROMPT

    def test_a_spoken_name_never_reaches_the_query(self) -> None:
        # CAUGHT BY THE CORPUS, not by reasoning. Dropping the wake-word rule
        # made the model treat a spoken "Adi" as part of the NAME: `en_ru`
        # came back artist "Ardy" / query "Ardy Zemfira" instead of "Zemfira".
        # Habit outlives a prompt change — people who have said "Adi" for weeks
        # keep saying it — so the prompt has to name the failure explicitly
        # rather than call it a filler word and hope.
        assert '"ADI" IS NEVER PART OF A NAME' in _PROMPT
        assert "Ardy" in _PROMPT, "the misheard spellings must be listed"
        assert "NEVER \"Ardy Zemfira\"" in _PROMPT

    def test_the_query_is_only_what_was_said(self) -> None:
        # The invention bug's last hiding place: artist and title were correct
        # while `query` gained "In Hell" out of nowhere. Query is now defined
        # as exactly artist + title, nothing else.
        assert "EXACTLY the artist and title fields" in _PROMPT

    def test_play_a_name_is_a_search_not_a_resume(self) -> None:
        # Otherwise "play Raul Seixas" resumes whatever was loaded and the
        # request is silently ignored.
        assert '"search"' in _PROMPT or "search" in _PROMPT
        assert "never for" in _PROMPT


class TestTheLocaleHintCannotLeakIntoNames:
    """The locale is why the old path failed. It may inform the VERB and
    nothing else."""

    def test_the_prompt_fences_the_locale_off_from_names(self) -> None:
        from hearqa_ai.voice.agent import understand_voice  # noqa: F401

        # The fencing sentence lives in agent.py's locale branch. Read the
        # source rather than calling Vertex.
        import inspect

        from hearqa_ai.voice import agent

        src = inspect.getsource(agent)
        assert "must NOT influence how any" in src
        assert "command VERB" in src


class TestAudioDecoding:
    def test_it_accepts_a_data_uri_prefix(self) -> None:
        # Browsers produce this shape readily; it is not an error.
        raw = b"RIFFfake"
        payload = "data:audio/wav;base64," + base64.b64encode(raw).decode()
        assert _decode_audio(payload) == raw

    def test_it_rejects_malformed_base64_with_422_not_a_confusing_5xx(self) -> None:
        with pytest.raises(ValidationError):
            _decode_audio("not base64 at all !!!")

    def test_it_rejects_an_empty_payload(self) -> None:
        with pytest.raises(ValidationError):
            _decode_audio("")

    def test_the_size_cap_covers_a_full_length_utterance(self) -> None:
        # The client cuts at MAX_UTTERANCE_MS = 12 s. 12 s of 16 kHz mono
        # PCM16 is ~384 KB raw; base64 inflates by a third to ~512 KB. The cap
        # must sit above that or the longest real command is rejected.
        twelve_seconds_b64 = 12 * 16_000 * 2 * 4 / 3
        assert MAX_AUDIO_BASE64_LEN > twelve_seconds_b64


class TestTheIntentDefaultsAreSafe:
    """An unparseable response degrades to this object, so its defaults are
    the failure behaviour."""

    def test_an_empty_intent_is_not_addressed(self) -> None:
        # The critical default. If a garbled response defaulted to
        # addressed=True the app would act on overheard conversation.
        assert VoiceIntent().addressed is False

    def test_an_empty_intent_commands_nothing(self) -> None:
        intent = VoiceIntent()
        assert intent.verb == "none"
        assert intent.query == ""
        assert intent.confidence == 0.0

    def test_confidence_is_bounded(self) -> None:
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            VoiceIntent(confidence=1.5)


class TestAnUnparseableReplyIsDistinguishable:
    """A degraded intent and genuinely overheard speech look identical without
    this flag, so a real command gets silently discarded."""

    def test_the_response_carries_an_understood_flag(self) -> None:
        from hearqa_ai.voice.schemas import VoiceUnderstandResponse

        assert VoiceUnderstandResponse(intent=VoiceIntent()).understood is True

    def test_it_can_say_it_did_not_understand(self) -> None:
        from hearqa_ai.voice.schemas import VoiceUnderstandResponse

        # THE POINT: `addressed=False` alone is ambiguous. It is what a cough
        # produces AND what a truncated model reply produces, and only one of
        # those means "the user spoke to us and we dropped it".
        degraded = VoiceUnderstandResponse(intent=VoiceIntent(), understood=False)
        assert degraded.intent.addressed is False
        assert degraded.understood is False


class TestTheSpendCeilingIsServerSide:
    """The client's 60/hour guard is a courtesy, not a control: it lives in
    JavaScript we hand to the caller, its state is in memory, and toggling
    voice off and on resets it."""

    def test_the_router_prechecks_the_budget(self) -> None:
        import inspect

        from hearqa_ai.voice import router as voice_router

        src = inspect.getsource(voice_router)
        # THE CALL, not the import. Mutation testing caught the weaker version:
        # deleting the whole guard block left the `from ... import` line behind,
        # so a substring check stayed green while nothing was enforced.
        assert "await cached_budget_precheck(" in src, (
            "voice must CALL the same guard as live_ai / chats / practice"
        )
        assert "budget.allowed" in src, "the result must actually be acted on"

    def test_the_check_runs_before_the_model_call(self) -> None:
        import inspect

        from hearqa_ai.voice import router as voice_router

        src = inspect.getsource(voice_router)
        # Order matters more than presence: a ceiling consulted after the spend
        # has already happened is not a ceiling. Anchored on the CALL so that
        # deleting the guard fails here rather than matching the import line.
        assert src.index("await cached_budget_precheck(") < src.index("understand_voice(req)")

    def test_it_denies_with_429_not_403(self) -> None:
        import inspect

        from hearqa_ai.voice import router as voice_router

        src = inspect.getsource(voice_router)
        assert "HTTP_429_TOO_MANY_REQUESTS" in src
        # 403 would tell a paying user to upgrade for something they have.
        assert "HTTP_403" not in src
