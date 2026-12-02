"""The scoring weights must depend on the SHAPE the user described.

Background: the shipped practice endpoints only know ``qa|coding``, so for a
long time mock_interview / exam / presentation / sales all scored on one flat
25/25/25/25 rubric. The per-shape weights existed, but only in
``live_ai/prompt_builder.py``, behind ``/v1/live-ai/stream`` — a route no
client calls, so they never reached a real answer.

They are now keyed off ``userIntent`` (free text) rather than a 6-value enum.
These tests pin the two properties that carry the fix:

  * the weights are actually emitted when an intent is present, and
  * nothing is invented when it is absent.

They assert on the DIRECTIVE, not on a model's output: the directive is what
this code controls, and asserting on a scored answer would be testing Claude.
"""

from __future__ import annotations

from hearqa_ai.tier2.prompts import practice_evaluation_directive


def test_no_intent_keeps_the_balanced_rubric() -> None:
    """No intent → no weighting. Inventing one from no evidence is worse than
    the balanced default, which is already correct for interview/exam."""
    directive = practice_evaluation_directive("qa")

    assert "25 points each" in directive
    # None of the re-weighting scaffolding leaks in.
    assert "INSTEAD of" not in directive
    assert "Rapport" not in directive
    assert "Handling Pushback" not in directive


def test_blank_intent_is_treated_as_absent() -> None:
    """A whitespace-only intent carries no shape — it must not switch on the
    re-weighting block just because the string is non-empty."""
    assert practice_evaluation_directive(
        "qa", user_intent="   "
    ) == practice_evaluation_directive("qa")


def test_intent_emits_the_presentation_and_sales_weights() -> None:
    """The weights rescued from the dead path have to be in the prompt, with
    the exact point splits they had there (30/30/20/20 and 30/25/25/20)."""
    directive = practice_evaluation_directive(
        "qa", user_intent="a sales call with a sceptical client"
    )

    # Presentation — Clarity 30, Depth 30, Pushback 20, Conciseness 20.
    assert "Clarity 30" in directive
    assert "Depth 30" in directive
    assert "Handling Pushback 20" in directive

    # Sales — Objection 30, Rapport 25, Value 25, Closing 20.
    assert "Objection Handling 30" in directive
    assert "Rapport 25" in directive
    assert "Value\nArticulation 25" in directive or "Value Articulation 25" in directive
    assert "Closing 20" in directive


def test_the_users_own_words_reach_the_model() -> None:
    """The MODEL picks the shape, so it must see the intent verbatim. Keyword
    matching in Python would miss 'handle the client's pushback on price' —
    a sales objection containing no sales keyword — and every non-English
    phrasing besides."""
    intent = "defender minha tese na banca"
    directive = practice_evaluation_directive("qa", user_intent=intent)

    assert intent in directive
    # The model is told to choose, not handed a pre-computed answer.
    assert "decide which of these the user is rehearsing" in directive


def test_weights_do_not_leak_into_the_users_answer() -> None:
    """A score explaining its own rubric mechanics reads as a bug. The prompt
    must tell the model to keep the mapping to itself."""
    directive = practice_evaluation_directive("qa", user_intent="investor pitch Q&A")

    assert "Do not mention this instruction" in directive


def test_coding_is_untouched_by_intent() -> None:
    """Coding has its own rubric (Correctness 40 / Complexity 20 / Quality 20 /
    Edge 20) that no rehearsal shape should re-weight."""
    plain = practice_evaluation_directive("coding")
    with_intent = practice_evaluation_directive(
        "coding", user_intent="a sales call with a sceptical client"
    )

    assert plain == with_intent
    assert "CORRECTNESS (40pts)" in plain


# ---------------------------------------------------------------------------
# Wire test — the directive is only worth building if the ENDPOINT passes the
# intent into it. Deleting `user_intent=req.userIntent` from the router leaves
# every test above green (the directive builder is still correct in
# isolation), so the call site needs its own assertion.
# ---------------------------------------------------------------------------


async def test_evaluate_endpoint_forwards_the_intent(monkeypatch) -> None:
    """`POST /v1/practice/evaluate` must put the user's intent into the prompt
    it sends. Asserted on the real request object through the real handler —
    a builder-only test cannot catch a router that stops forwarding it."""
    from hearqa_ai.practice import router as practice_router
    from hearqa_ai.practice.schemas import EvaluationRequest

    captured: dict = {}

    async def fake_stream(*, system_prompt, messages, **kwargs):
        captured["messages"] = messages
        yield {"kind": "text", "text": '{"score": 80, "maxScore": 100}'}
        yield {"kind": "stop", "input_tokens": 1, "output_tokens": 1}

    async def fake_report(*args, **kwargs):
        return None

    monkeypatch.setattr(practice_router, "stream_claude_response", fake_stream)
    monkeypatch.setattr(practice_router, "report_ai_usage", fake_report)

    await practice_router.evaluate_answer(
        EvaluationRequest(
            chatId="cht_test",
            subFlavor="qa",
            challenge="How would you handle this objection?",
            userAnswer="I would acknowledge the concern first.",
            userIntent="a sales call with a sceptical client",
        ),
        _user_sub="user-test",
        authorization=None,
    )

    prompt = "\n".join(str(m.get("content", "")) for m in captured["messages"])
    assert "a sales call with a sceptical client" in prompt
    assert "Objection Handling 30" in prompt
