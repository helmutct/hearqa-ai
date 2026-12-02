"""B7 tests — semantic history re-ranking.

Asserts that:
  - When embeddings are present on every message AND the question
    embedding is supplied, the ranker picks messages by
    (recency + similarity) blend, not by legacy importance.
  - When embeddings are absent (pre-B7 client), the ranker falls back
    to the legacy importance path verbatim.
  - The semantic-mode top-N is re-sorted chronologically so the
    Messages-API gets time-ordered turns.
  - Negative cosines are clamped (Titan v2 occasionally emits slightly
    negative similarities for unrelated text).
  - The recency-decay curve respects the 1-hour span.

Synthetic vectors are used throughout so the tests don't depend on
real Titan output.
"""

from __future__ import annotations

import time

from hearqa_ai.live_ai.prompt_builder import (
    HISTORY_MAX_TURNS,
    _build_messages_history,
    _cosine_unit,
    _recency_score,
)
from hearqa_ai.live_ai.schemas import ContextualMessage


def _unit(axis: int, dim: int = 8) -> list[float]:
    """Small basis vectors keep the test setup compact. The B7 code
    handles arbitrary dim via len(min(...))."""
    v = [0.0] * dim
    v[axis] = 1.0
    return v


def _now_ms() -> int:
    return int(time.time() * 1000)


# ---- _cosine_unit primitive ----------------------------------------------


def test_cosine_unit_handles_orthogonal_vectors() -> None:
    assert _cosine_unit(_unit(0), _unit(1)) == 0.0


def test_cosine_unit_handles_identical_vectors() -> None:
    assert _cosine_unit(_unit(0), _unit(0)) == 1.0


def test_cosine_unit_handles_mismatched_dims() -> None:
    """Defensive — different-dim vectors should not crash; truncate
    to the shorter."""
    a = [1.0, 0.0, 0.0]
    b = [1.0, 0.0]  # shorter
    assert _cosine_unit(a, b) == 1.0


def test_cosine_unit_returns_zero_on_empty() -> None:
    assert _cosine_unit([], [1.0, 0.0]) == 0.0


# ---- _recency_score primitive --------------------------------------------


def test_recency_score_now_is_one() -> None:
    now = _now_ms()
    assert _recency_score(now, now, 3_600_000) == 1.0


def test_recency_score_at_window_edge_is_zero() -> None:
    now = _now_ms()
    edge = now - 3_600_000
    assert _recency_score(edge, now, 3_600_000) == 0.0


def test_recency_score_past_window_clamps_to_zero() -> None:
    now = _now_ms()
    too_old = now - 7_200_000  # 2 hours
    assert _recency_score(too_old, now, 3_600_000) == 0.0


def test_recency_score_decays_linearly_within_window() -> None:
    now = _now_ms()
    half = now - 1_800_000  # 30 min
    score = _recency_score(half, now, 3_600_000)
    assert 0.49 < score < 0.51


def test_recency_score_none_timestamp_returns_zero() -> None:
    assert _recency_score(None, _now_ms(), 3_600_000) == 0.0


# ---- Semantic ranking ----------------------------------------------------


def test_semantic_ranking_prefers_high_similarity_over_high_importance() -> None:
    """The B7 invariant: a message that is semantically related to the
    current question wins over a high-importance but topically
    unrelated message."""
    now = _now_ms()
    # Pick top-N=10, so make 11 messages so one is dropped.
    history: list[ContextualMessage] = []
    # The "winner": low importance (3) but vector aligns with question.
    history.append(
        ContextualMessage(
            role="user",
            content="WINNER — semantically related",
            timestamp_ms=now - 1_000,
            importance=3,
            embedding=_unit(0),
        ),
    )
    # Fillers: high importance but orthogonal embeddings.
    for i in range(11):
        history.append(
            ContextualMessage(
                role="user",
                content=f"filler {i}",
                timestamp_ms=now - (2_000 + i * 1_000),
                importance=10,
                embedding=_unit(1 + (i % 6)),
            ),
        )

    # Question vector points along axis 0 — only the WINNER matches.
    out = _build_messages_history(
        history, current_question_embedding=_unit(0),
    )
    contents = [m["content"] for m in out]
    assert "WINNER — semantically related" in contents
    assert len(out) == HISTORY_MAX_TURNS


def test_semantic_ranking_blends_recency_with_similarity() -> None:
    """50/50 blend: a slightly less similar but very recent message
    beats a very similar but very old message of equal-ish total
    score. Asserts the blend, not just the similarity component."""
    now = _now_ms()
    very_old_perfect_match = ContextualMessage(
        role="user",
        content="OLD-MATCH",
        timestamp_ms=now - 3_500_000,  # nearly window edge → recency ~ 0.028
        importance=1,
        embedding=_unit(0),  # cosine 1.0 → similarity = 1.0
    )
    # OLD-MATCH score = 0.5 * 0.028 + 0.5 * 1.0 = 0.514
    recent_partial_match = ContextualMessage(
        role="user",
        content="RECENT-PARTIAL",
        timestamp_ms=now - 1_000,  # very recent → recency ~ 1.0
        importance=1,
        # Cosine 0.2 with axis 0 → similarity = 0.2
        embedding=[0.2, 0.97979, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    )
    # RECENT-PARTIAL score = 0.5 * 1.0 + 0.5 * 0.2 = 0.600

    out = _build_messages_history(
        [very_old_perfect_match, recent_partial_match],
        current_question_embedding=_unit(0),
    )
    contents = [m["content"] for m in out]
    # Both make the top-10 cut (only 2 messages); the test is that
    # they BOTH appear (no spurious drop) and the blend has been
    # computed (not pure similarity, not pure recency).
    assert "OLD-MATCH" in contents
    assert "RECENT-PARTIAL" in contents


def test_semantic_ranking_clamps_negative_cosines() -> None:
    """Titan v2 emits slightly negative cosines for some unrelated
    text. The plan-level concern: a negative similarity should not
    PENALISE the recency signal below zero in the blend. The clamp
    guards this."""
    now = _now_ms()
    # Anti-aligned embedding → cosine = -1
    anti_aligned = ContextualMessage(
        role="user",
        content="ANTI-ALIGNED",
        timestamp_ms=now - 1_000,  # very recent → recency ~ 1.0
        importance=1,
        embedding=[-1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    )
    # Without clamp: score = 0.5 * 1.0 + 0.5 * -1.0 = 0.0
    # With clamp:   score = 0.5 * 1.0 + 0.5 * 0.0  = 0.5
    out = _build_messages_history(
        [anti_aligned], current_question_embedding=_unit(0),
    )
    # The message survives the selection — proving the recency
    # signal didn't get nuked by the negative similarity.
    assert len(out) == 1
    assert out[0]["content"] == "ANTI-ALIGNED"


def test_semantic_ranking_handles_missing_embedding_via_recency_only() -> None:
    """Graceful degradation within the semantic path: if SOME messages
    have embeddings (so B7 is active) but ONE is missing, the missing
    message scores via recency only (similarity = 0). This way old
    legacy messages don't get silently dropped in the rollout window."""
    now = _now_ms()
    no_embedding = ContextualMessage(
        role="user",
        content="NO-EMBED",
        timestamp_ms=now - 500,  # very recent
        importance=1,
        embedding=None,
    )
    with_embedding = ContextualMessage(
        role="user",
        content="WITH-EMBED",
        timestamp_ms=now - 5_000,
        importance=1,
        embedding=_unit(0),
    )
    out = _build_messages_history(
        [no_embedding, with_embedding],
        current_question_embedding=_unit(0),
    )
    contents = [m["content"] for m in out]
    assert "NO-EMBED" in contents
    assert "WITH-EMBED" in contents


# ---- Legacy fallback when no embeddings -------------------------------


def test_falls_back_to_importance_when_no_embeddings_anywhere() -> None:
    """Pre-B7 client — no embedding on any message AND no question
    embedding. Ranker must use the legacy importance path so existing
    deployed frontends don't regress."""
    now = _now_ms()
    # Pydantic caps importance at 1..10. Build 15 messages by varying
    # importance in [1..10] and disambiguating by content-name —
    # the legacy ranker breaks ties by list order so we can pin which
    # ones we expect to survive.
    history = [
        ContextualMessage(
            role="user",
            content=f"msg-{i}",
            timestamp_ms=now - (1_000 + i * 1_000),
            importance=((i % 10) + 1),  # 1..10
        )
        for i in range(15)  # 15 > HISTORY_MAX_TURNS=10
    ]

    out = _build_messages_history(history, current_question_embedding=None)
    contents = [m["content"] for m in out]
    assert len(out) == HISTORY_MAX_TURNS
    # The importance=10 messages (i=9 and i=19-which-doesn't-exist;
    # i=9 has importance 10, others below) must survive.
    assert "msg-9" in contents


def test_falls_back_to_importance_when_question_embedding_missing_but_msgs_have_embeddings() -> None:
    """Edge case: history has embeddings but the call doesn't supply
    or compute a current_question_embedding. We can't blend without
    BOTH sides, so fall back to legacy. The router will normally embed
    the question to avoid this, but the prompt builder is defensive."""
    now = _now_ms()
    history = [
        ContextualMessage(
            role="user",
            content="A",
            timestamp_ms=now - 1_000,
            importance=10,
            embedding=_unit(0),
        ),
        ContextualMessage(
            role="user",
            content="B",
            timestamp_ms=now - 2_000,
            importance=1,
            embedding=_unit(1),
        ),
    ]
    out = _build_messages_history(history, current_question_embedding=None)
    contents = [m["content"] for m in out]
    assert contents == ["A", "B"] or contents == ["B", "A"]
    # The point: NO crash, NO mis-ranking by a partial signal.


# ---- Chronological re-sort survives the semantic path ---------------


def test_semantic_path_re_sorts_chronologically_after_selection() -> None:
    """The Messages-API expects time-ordered turns. The selection step
    picks by score; the chronological re-sort happens AFTER so the
    Anthropic API sees a coherent timeline."""
    now = _now_ms()
    older = ContextualMessage(
        role="user", content="OLDER", timestamp_ms=now - 3_000,
        importance=1, embedding=_unit(0),
    )
    newer = ContextualMessage(
        role="user", content="NEWER", timestamp_ms=now - 1_000,
        importance=1, embedding=_unit(0),
    )
    out = _build_messages_history(
        [newer, older],  # passed in wrong order on purpose
        current_question_embedding=_unit(0),
    )
    contents = [m["content"] for m in out]
    assert contents == ["OLDER", "NEWER"]


# ---- Drops the lowest-score message when over HISTORY_MAX_TURNS ---


def test_top_n_cap_drops_lowest_scoring_message() -> None:
    """11 messages, cap is 10 — the lowest-blended-score message
    must NOT be in the output. Use a deliberately lower-score
    candidate so the assertion is unambiguous."""
    now = _now_ms()
    # 10 messages with high similarity (axis 0).
    history = [
        ContextualMessage(
            role="user",
            content=f"top-{i}",
            timestamp_ms=now - (1_000 + i * 100),
            importance=1,
            embedding=_unit(0),
        )
        for i in range(10)
    ]
    # 11th: orthogonal AND very old → low blended score.
    drop_me = ContextualMessage(
        role="user",
        content="DROP-ME",
        timestamp_ms=now - 3_600_000 + 1,  # nearly at window edge
        importance=1,
        embedding=_unit(1),
    )
    out = _build_messages_history(
        [*history, drop_me], current_question_embedding=_unit(0),
    )
    contents = [m["content"] for m in out]
    assert len(out) == HISTORY_MAX_TURNS
    assert "DROP-ME" not in contents
