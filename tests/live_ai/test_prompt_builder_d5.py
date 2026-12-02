"""D5 prompt-builder integration tests.

Asserts the contract between the memory service and the prompt
builder: when a summary is supplied, the synthetic
<conversation_summary> turn pair lands first in messages, and
turns whose timestamp_ms ≤ cursor are dropped from the history
block (so the model doesn't see them twice).
"""

from __future__ import annotations

from hearqa_ai.live_ai.prompt_builder import build_split_prompt
from hearqa_ai.live_ai.schemas import (
    ContextualMessage,
    LiveAiRequest,
    TemplateType,
)


def _req_with_history(
    history: list[ContextualMessage],
    question: str = "what now?",
) -> LiveAiRequest:
    return LiveAiRequest(
        question=question,
        template=TemplateType.CONVERSATION,
        conversation_history=history,
    )


# ---- Summary block presence ------------------------------------------------


def test_summary_text_emitted_as_synthetic_user_assistant_pair() -> None:
    """When the caller supplies a summary, the messages array leads
    with a <conversation_summary> user turn + an assistant
    acknowledgement. This preserves Anthropic's role-alternation
    expectation and keeps the synthetic pair from confusing the
    current-turn attribution."""
    req = _req_with_history([])
    out = build_split_prompt(
        req,
        conversation_summary_text="user was discussing AWS migration",
        summary_covered_through_timestamp=0,
    )
    msgs = out.messages
    assert len(msgs) >= 2
    assert msgs[0]["role"] == "user"
    assert "<conversation_summary>" in msgs[0]["content"]
    assert "AWS migration" in msgs[0]["content"]
    assert msgs[1]["role"] == "assistant"
    assert "Understood" in msgs[1]["content"]


def test_no_summary_block_when_summary_text_empty() -> None:
    """Empty / None / whitespace summary text → no synthetic turn
    pair. Avoids polluting non-D5 sessions with an empty block."""
    req = _req_with_history([])
    out = build_split_prompt(
        req,
        conversation_summary_text="   \n  ",
        summary_covered_through_timestamp=0,
    )
    for msg in out.messages:
        assert "<conversation_summary>" not in msg["content"]


def test_no_summary_block_when_arg_omitted() -> None:
    """The new parameter has a None default — pre-D5 callers
    (existing test paths) still produce identical output."""
    req = _req_with_history([])
    out = build_split_prompt(req)
    for msg in out.messages:
        assert "<conversation_summary>" not in msg["content"]


# ---- SECURITY guard --------------------------------------------------------


def test_security_guard_names_conversation_summary_tag() -> None:
    """B4 SECURITY guard extended for D5 — the tag must be listed so
    the model's prompt-injection guardrail covers content inside the
    summary block."""
    req = _req_with_history([])
    out = build_split_prompt(req, conversation_summary_text="summary text")
    assert "<conversation_summary>" in out.system_prompt
    # Also the SECURITY: keyword (canonical B4 marker).
    assert "SECURITY:" in out.system_prompt


# ---- History filtering by cursor ------------------------------------------


def test_history_filtered_by_summary_cursor() -> None:
    """Turns with timestamp_ms ≤ cursor are dropped from the live-AI
    history because they're already represented by the summary
    block."""
    history = [
        ContextualMessage(role="user", content="OLD-1", timestamp_ms=1000, importance=5),
        ContextualMessage(role="assistant", content="OLD-2", timestamp_ms=2000, importance=5),
        ContextualMessage(role="user", content="NEW-1", timestamp_ms=5000, importance=5),
        ContextualMessage(role="assistant", content="NEW-2", timestamp_ms=6000, importance=5),
    ]
    req = _req_with_history(history)
    out = build_split_prompt(
        req,
        conversation_summary_text="absorbed older context",
        summary_covered_through_timestamp=2000,
    )
    # Everything past the synthetic pair must NOT include OLD-1/OLD-2.
    history_chunks = [
        m for m in out.messages
        if "OLD-1" in m["content"] or "OLD-2" in m["content"]
    ]
    assert history_chunks == []
    # NEW-1/NEW-2 should survive.
    new_chunks = [
        m for m in out.messages
        if "NEW-1" in m["content"] or "NEW-2" in m["content"]
    ]
    assert len(new_chunks) == 2


def test_history_with_no_summary_keeps_all_turns() -> None:
    """Pre-D5 path: no summary, no cursor → all history flows through."""
    history = [
        ContextualMessage(role="user", content=f"T{i}", timestamp_ms=1000 + i, importance=5)
        for i in range(5)
    ]
    req = _req_with_history(history)
    out = build_split_prompt(req)  # no summary kwargs
    found = sum(1 for m in out.messages for i in range(5) if f"T{i}" in m["content"])
    assert found == 5


def test_history_filter_treats_null_timestamp_as_pre_summary() -> None:
    """Legacy messages without timestamp_ms shouldn't get dropped —
    they predate the timestamping convention and could legitimately
    belong to a turn that the summary already absorbed. Choosing to
    KEEP them is the safer default."""
    history = [
        ContextualMessage(role="user", content="LEGACY", timestamp_ms=None, importance=5),
        ContextualMessage(role="user", content="POST", timestamp_ms=10000, importance=5),
    ]
    req = _req_with_history(history)
    out = build_split_prompt(
        req,
        conversation_summary_text="x",
        summary_covered_through_timestamp=5000,
    )
    assert any("LEGACY" in m["content"] for m in out.messages)
    assert any("POST" in m["content"] for m in out.messages)


# ---- Order: summary first, then topic anchor (if any), then history -----


def test_summary_block_precedes_topic_anchor() -> None:
    """The temporal narrative makes sense only when summary is the
    leading block: 'earlier in this session... then this specific
    problem... then the recent turns.'"""
    req = LiveAiRequest(
        question="follow-up?",
        template=TemplateType.CONVERSATION,
        conversation_history=[],
        in_topic=True,
        topic_id="t-1",
        topic_anchor_question="Original Q",
        topic_anchor_answer="Original A",
    )
    out = build_split_prompt(
        req, conversation_summary_text="EARLIER", summary_covered_through_timestamp=0,
    )
    msgs = out.messages
    # Find indices of summary block and topic anchor.
    summary_idx = next(
        (i for i, m in enumerate(msgs) if "<conversation_summary>" in m["content"]),
        -1,
    )
    anchor_idx = next(
        (i for i, m in enumerate(msgs) if "<topic_anchor_question>" in m["content"]),
        -1,
    )
    assert summary_idx >= 0
    assert anchor_idx >= 0
    assert summary_idx < anchor_idx
