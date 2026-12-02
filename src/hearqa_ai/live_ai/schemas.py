"""Request and SSE-event models for /v1/live-ai/stream.

Snake-case fields throughout — the new frontend helper (``streamLiveAssistance``)
constructs the body in snake_case to match. There is **no backwards
compatibility** with the legacy ``ContextualAssistanceRequest`` (camelCase)
Java payload; the founder explicitly chose a fresh contract here.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

# ---------- Enums ------------------------------------------------------------


class TemplateType(StrEnum):
    """Session scenario. Drives the system-prompt persona prefix."""

    INTERVIEW = "interview"
    EXAM = "exam"
    CERTIFICATION = "certification"
    PRESENTATION = "presentation"
    CONVERSATION = "conversation"
    PRACTICE = "practice"


class PracticeMode(StrEnum):
    """Practice simulation interaction modes.

    - generate_challenge: AI plays interviewer / examiner and asks a question.
    - evaluate_response: AI scores the user's answer to a previous challenge.
    """

    GENERATE_CHALLENGE = "generate_challenge"
    EVALUATE_RESPONSE = "evaluate_response"


class PracticeSubType(StrEnum):
    """Practice simulation sub-types. Each has bespoke challenge/eval prompts."""

    MOCK_INTERVIEW = "mock_interview"
    EXAM = "exam"
    CODING = "coding"
    PRESENTATION = "presentation"
    SALES = "sales"
    FREE_STUDY = "free_study"


# ---------- Conversation history ---------------------------------------------


class ContextualMessage(BaseModel):
    """A single turn already on screen. The frontend is the source of truth
    here — it already renders the feed items and forwards the same list
    back to us per request. No DDB round-trip on the AI hot path.
    """

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)
    timestamp_ms: int | None = None
    # 1-10. Legacy ranking signal — pre-B7 the prompt builder kept the
    # 10 highest-importance messages on token overflow. With B7
    # shipped, ``importance`` is the FALLBACK ranking used only when
    # the call does NOT carry per-message embeddings (older frontend
    # builds). Once the frontend is fully on D6/B7, this field can be
    # deprecated.
    importance: int = Field(default=5, ge=1, le=10)
    # B7 — semantic re-ranking signal. When the frontend has embedded
    # this message at write-time (via POST /v1/embed), it forwards the
    # 1024-dim Titan v2 vector here. The prompt builder ranks history
    # by ``score = w_recency * recency + w_similarity * cosine(this,
    # current_question)`` instead of by the legacy ``importance``
    # heuristic. ``None`` = pre-B7 client; fallback ranking applies.
    embedding: list[float] | None = Field(
        default=None,
        description=(
            "Optional Titan Embed v2 vector for this message, supplied "
            "by the frontend at write time. When present, drives B7's "
            "semantic re-ranking of conversation history."
        ),
    )


# ---------- Request ----------------------------------------------------------


class LiveAiRequest(BaseModel):
    # Core
    question: str = Field(
        min_length=1,
        max_length=8000,
        description="The current question / transcript fragment the user wants the AI to address.",
    )
    locale: str = Field(
        default="en-US",
        description="BCP-47 tag. Drives the per-locale tone hints and the language directive.",
    )
    position: str = Field(
        default="professional",
        description="Free-text role (e.g. 'software engineer', 'doctor'). Used in the 'You are an expert {position} assistant' line.",
    )
    template: TemplateType | None = Field(
        default=None,
        description="Session scenario chosen at creation time. Drives the persona prefix.",
    )
    subject: str | None = Field(
        default=None,
        description="Free-text session topic (e.g. 'React useEffect dependencies').",
    )

    # Conversation context
    conversation_history: list[ContextualMessage] = Field(
        default_factory=list,
        description=(
            "Recent feed items. Frontend sends; server prunes to 10 via "
            "B7 semantic re-ranking when embeddings are present, else "
            "via legacy importance ranking."
        ),
    )
    question_embedding: list[float] | None = Field(
        default=None,
        description=(
            "B7 — pre-computed embedding of `question` (Titan v2). "
            "When the frontend pre-embeds the question to save the "
            "server-side round-trip, supply the vector here. When "
            "None AND B7 is active (any history message has an "
            "embedding), the server embeds the question itself "
            "(~30 ms). When None AND no history embeddings exist "
            "(pre-B7 client), no embedding work happens."
        ),
    )

    # RAG / reference docs
    reference_context: str | None = Field(
        default=None,
        max_length=20000,
        description=(
            "Concatenated text from selected library docs. When the "
            "client supplies this verbatim (legacy / static-concat "
            "path) it is used as-is. When empty AND ``rag_doc_ids`` "
            "is non-empty, the live-AI router auto-populates this via "
            "B6/D4 hybrid retrieval before building the prompt."
        ),
    )
    rag_doc_ids: list[str] | None = Field(
        default=None,
        max_length=100,
        description=(
            "B6/D4 — IDs of the session's attached documents. When "
            "non-empty AND ``reference_context`` is empty, the live-"
            "AI router calls /v1/rag/search (hybrid retrieval, "
            "default rerank=True) to fetch the top chunks most "
            "relevant to the current question and pastes them as "
            "``reference_context``. Per-turn relevance instead of "
            "static concatenation of full docs."
        ),
    )

    # Practice mode
    mode: PracticeMode | None = None
    practice_sub_type: PracticeSubType | None = None
    question_number: int | None = Field(default=None, ge=1)
    total_questions: int | None = Field(default=None, ge=1)
    challenge_context: str | None = Field(
        default=None,
        max_length=8000,
        description="The challenge text being evaluated (evaluate_response mode only).",
    )

    # Topic mode (multi-turn follow-ups on a single problem)
    in_topic: bool = False
    topic_id: str | None = None
    topic_anchor_question: str | None = Field(default=None, max_length=2000)
    topic_anchor_answer: str | None = Field(default=None, max_length=4000)

    # Stability instructions — opaque pass-through from the frontend, appended
    # to the system prompt when present. Used by the code-review path to
    # pin the AI to a previously-established solution.
    stability_instructions: str | None = Field(default=None, max_length=4000)

    # Device mode — drives the mobile-vs-desktop length budget baked into
    # the system prompt. Frontend reads useDeviceCapabilities().isSmartphone
    # and sends 'mobile' / 'desktop'. Default 'desktop' keeps existing
    # behavior for callers that don't supply the field.
    device_mode: Literal["mobile", "desktop"] = "desktop"

    # PR 5 — capture-source tag of the segment that produced the fire.
    # ``mic`` = local microphone (overwhelmingly the candidate); ``tab`` =
    # browser-tab audio (overwhelmingly the OTHER party — interviewer /
    # client / presenter). Surfaces ahead of Wespeaker enrollment as a
    # free interim speaker signal. Consumed by the Tier 1 pre-filter
    # (PR 10) to bias gate decisions ("don't answer when the candidate
    # is talking to themselves"). ``None`` on typed-input fires.
    source_hint: Literal["mic", "tab"] | None = None

    # PR 12 — DO-computed prosodic continuation flag. True when the
    # last 500 ms of utterance audio shows sustained trailing energy
    # OR a sub-300 ms tail silence — both signal the user is mid-
    # thought, not done speaking. Tier 1 strongly prefers
    # ``wait_more_speech`` or ``merge_with_previous`` when this is
    # True. Defaults to False so typed-input fires + legacy DO
    # versions that don't emit the field behave as if no signal.
    prosodic_continuation: bool = False

    # PR 16 — accessibility mode for users with stutter / speech
    # disability. When True, the Tier 1 gate prompt appends a strong
    # bias toward ``wait_more_speech`` / ``merge_with_previous`` over
    # ``skip_unclear`` on fragmented input. Flows from the frontend's
    # `useAccessibilityModePref` localStorage toggle.
    accessibility_mode: bool = False

    # Elastic fair-use: when the user is past their tier's soft threshold
    # (Java's AiBudgetGuard.shouldDowngrade, relayed by the frontend), the
    # router serves this call with the cheaper economy model instead of
    # Haiku/Sonnet — graceful degradation, no hard wall.
    downgrade: bool = False


# ---------- SSE event envelopes ---------------------------------------------


class SseDelta(BaseModel):
    """Token delta. Concatenate in order; the assistant's full text is the
    join of every ``text`` field across consecutive deltas."""

    kind: Literal["delta"] = "delta"
    text: str


class SseMetadata(BaseModel):
    """Sent once after the final delta. Carries usage stats and
    topic-shift decision. Stream closes immediately after.

    stop_reason values:
      - "end_turn"        — model finished naturally
      - "max_tokens"      — hit max_tokens cap
      - "stop_sequence"   — model hit a stop sequence
      - "client_aborted"  — FastAPI detected client disconnect mid-stream
                            (Section C barge-in). Token counts reflect what
                            Bedrock had emitted up to the abort.

    cache_* fields (B3): when prompt caching is active they surface the
    hit/miss split so observability dashboards can compute the
    session-level cache-hit-rate. Both are null on calls where caching
    is disabled or the model didn't honour the hint.
    """

    kind: Literal["metadata"] = "metadata"
    topic_shifted: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    stop_reason: str | None = None
    cache_creation_input_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    # D1 — multi-sample self-consistency. Populated on cert/exam and
    # high-stakes practice paths. ``multi_sample_count`` is the number
    # of parallel samples we fired (3 today). ``multi_sample_confidence``
    # is the mean pairwise cosine similarity of the response
    # embeddings, in [0, 1]: 1.0 = all three samples produced near-
    # identical answers (strong agreement → high confidence); ~0.3 =
    # the samples diverged (low confidence → the answer is uncertain
    # and the user should treat it as such). Frontend renders a
    # confidence chip from this. Null on calls where multi-sample was
    # not used.
    multi_sample_count: int | None = None
    multi_sample_confidence: float | None = None
    # Track 3 — analytics category produced by /v1/category-classify
    # on the session's first AI fire. Frontend forwards both fields
    # to Java's /sessions/{id}/record-ai for idempotent persistence
    # on the UserSession row. Null on every subsequent turn — the
    # router checks ``conversation_history`` emptiness as the
    # "is-first-turn" proxy. Also null when the subject is too short
    # to classify or the classifier raised (best-effort: must never
    # fail the stream).
    category: str | None = None
    category_confidence: float | None = None
    # Per-step latency breakdown (wall-clock ms, server-side). All
    # populated on the streaming path; null on the multi-sample (D1)
    # fork where there is no streaming Bedrock invocation. Used by the
    # browser PerfHUD + the unified `ai_turn_complete` breadcrumb to
    # localise where time is being spent post-Java migration. None
    # means "step did not run for this call" (e.g. `t_rag_ms = None`
    # when no rag_doc_ids were supplied; `t_question_embed_ms = None`
    # when the frontend pre-embedded). 0 means "step ran but was
    # essentially instantaneous".
    t_precheck_ms: int | None = None
    # PR 10 — Tier 1 (Nova Micro) gate latency. Captures every call,
    # including gate_skip / gate_wait paths via the same metadata
    # event so PerfHUD can show how much of every turn the gate
    # contributes. Typical p50 ~150-200 ms.
    tier1_gate_ms: int | None = None
    t_rag_ms: int | None = None
    t_question_embed_ms: int | None = None
    t_summary_ms: int | None = None
    t_prompt_build_ms: int | None = None
    t_multi_sample_ms: int | None = None
    t_bedrock_first_byte_ms: int | None = None  # invoke → first text delta
    t_bedrock_total_ms: int | None = None       # invoke → message_stop
    t_tool_use_total_ms: int | None = None      # sum across D7 rounds
    t_category_classify_ms: int | None = None


class SseError(BaseModel):
    """Sent on stream failure mid-response. Stream closes after."""

    kind: Literal["error"] = "error"
    error_code: str = "AI_001"
    message: str


# ---------- PR 10 — Tier 1 gate ---------------------------------------------


class GateAction(StrEnum):
    """The Tier 1 pre-filter's verdict on whether to fire Tier 2.

    Sized to match the BEST-PRACTICES.md §3 spec — every action is a
    concrete decision the frontend can render without further
    interpretation. The pre-filter MUST pick exactly one.
    """

    # Fire Tier 2 — the transcript looks like a real, complete,
    # actionable question worth a Bedrock Claude call.
    ANSWER = "answer"
    # Don't fire — the user is mid-sentence. The frontend keeps the
    # transcript chip but holds off on rendering an answer card.
    # Behaviour matches §3 Addition A: a subsequent final from the
    # same turn will replace this one and re-fire the gate.
    WAIT_MORE_SPEECH = "wait_more_speech"
    # Don't fire — this turn should be merged with the previous
    # transcript chip and treated as one logical utterance. Tier 1
    # signals this when the new fragment is clearly the continuation
    # of the previous (e.g. "...a hash map." after "I think it would
    # be..."). Frontend collapses both chips to one before re-firing.
    MERGE_WITH_PREVIOUS = "merge_with_previous"
    # The transcript is a backchannel ("uh huh", "right", "mm-hmm")
    # the user emitted while listening, not asking. Skip silently —
    # no answer card; the chip can be styled muted.
    SKIP_BACKCHANNEL = "skip_backchannel"
    # The transcript is preamble ("OK so, the next thing is...") that
    # doesn't carry the actual question. Skip until the real ask
    # arrives.
    SKIP_PREAMBLE = "skip_preamble"
    # Whisper hallucinated a phrase on quiet audio (the Karpathy loop
    # bug) OR the new transcript exactly/near-duplicates the
    # assistant's previous answer (PR 8 absorption — echo of prior
    # answer / VAD-split duplicate of the same utterance).
    SKIP_HALLUCINATION = "skip_hallucination"
    # The candidate is talking to themselves / thinking aloud, not
    # asking the interviewer. The `source_hint=mic` + Wespeaker
    # `isUserVoice=true` signals feed this; the LLM can also infer
    # from phrasing ("hmm, let me think...").
    SKIP_SELF_TALK = "skip_self_talk"
    # The transcript is too fragmented / noisy / off-topic to be a
    # real question. Skip; the next clean transcript will get a
    # fresh shot.
    SKIP_UNCLEAR = "skip_unclear"


class QuestionKind(StrEnum):
    """Optional finer-grained label of the question's shape. Passed
    through to Tier 2's prompt builder so the answer formatting can
    match the question type (a definition gets a one-line answer; a
    walkthrough gets steps; etc.). Only populated when Tier 1 is
    confident enough to commit to a label.
    """

    DEFINITION = "definition"           # "what is X"
    HOW_TO = "how_to"                   # "how do I do X"
    OPINION = "opinion"                 # "what do you think about X"
    WALKTHROUGH = "walkthrough"         # "walk me through how X works"
    DEBUG = "debug"                     # "why isn't X working"
    CONFIRMATION = "confirmation"       # "is X true / correct"
    UNKNOWN = "unknown"                 # fall-back


class GateDecision(BaseModel):
    """The Tier 1 pre-filter's output. PydanticAI's
    constrained-decoding forces Nova Micro to call the
    `return_gate_decision` tool whose arguments validate against
    this schema — invalid `action` values fail at the tool layer
    before they reach the router.
    """

    action: GateAction
    # One short sentence justifying the decision. Captured into
    # AICallTelemetry.custom['tier1_reason'] for offline analysis +
    # surfaced in the frontend's gate-skip tooltip so the user can
    # understand why an answer didn't render. Bound the length to
    # keep the Nova Micro response budget tight.
    reason: str = Field(min_length=1, max_length=200)
    # Optional finer-grained label of the question's shape. Tier 2's
    # prompt builder uses this to tune answer formatting. Only set
    # when action == ANSWER.
    question_kind: QuestionKind | None = None
    # Optional speaker tag based on source_hint + transcript wording.
    # Forwarded into Tier 2's system prompt so the answer can address
    # the right party. None when ambiguous.
    speaker_hint: Literal["candidate", "interviewer", "other"] | None = None


class SseGateSkip(BaseModel):
    """Tier 1 decided not to fire Tier 2 and the user is done talking
    (action ∈ {skip_*}). Stream closes immediately after; no
    delta / metadata follow. The frontend keeps the transcript chip
    visible and renders a `⋯` indicator with `reason` as the
    tooltip; the PR 3 "Answer this" override remains the escape
    hatch when the user genuinely wanted an answer.
    """

    kind: Literal["gate_skip"] = "gate_skip"
    action: GateAction
    reason: str


class SseGateWait(BaseModel):
    """Tier 1 decided to defer the fire (action ∈ {wait_more_speech,
    merge_with_previous}). Stream closes immediately after — the
    next final transcript from the same turn will arrive on a fresh
    request and re-trigger the gate.

    `merge_hint` is True when the caller should consolidate this
    transcript chip with the previous one before re-firing
    (action == merge_with_previous); False on plain wait_more_speech.
    """

    kind: Literal["gate_wait"] = "gate_wait"
    action: GateAction
    reason: str
    merge_hint: bool = False
