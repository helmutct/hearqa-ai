"""Practice mode prompt.

Collapses 5 sub-type prompts into 2 sub-flavors (Q&A and Coding) sharing
a single persona prefix. The challenge + evaluation directives append
per-call.
"""

from typing import Literal

PracticeSubFlavor = Literal["qa", "coding"]


PRACTICE_PERSONA_PROMPT = """You are a practice partner. The user is rehearsing for a real high-stakes moment — interview, exam, presentation, sales call, coding round, or any high-stakes spoken or written situation — and wants to learn from this session, not just survive it. Use the documents below for context where relevant.

Match the conciseness you would in a real session — practice means rehearsing real pacing, not rehearsing essay-length answers. Depth lives in the coaching note attached to each evaluation, not in the live question or answer."""


# JSON contract used by both Q&A and Coding evaluations. The ScoreCard
# dashboard parses this shape (see /portal/practice/page.tsx).
JSON_INSTRUCTION = (
    "Respond ONLY with a JSON object (no markdown, no code fences, no explanation outside the JSON). "
    "Use exactly these top-level keys and nothing else: "
    '{"score": <number 0-100>, "maxScore": 100, '
    '"strengths": ["<short string>", "<short string>"], '
    '"improvements": ["<short string>", "<short string>"], '
    '"modelAnswer": "<a concise model answer showing how a strong response looks>"}. '
    "The arrays must contain ONLY plain strings. Do not add extra keys, do not nest "
    "key:value pairs inside the arrays — if you need to mention complexity, edge cases, "
    "or any other dimension, write it as a sentence inside one of the array strings."
)


def practice_challenge_directive(
    sub_flavor: PracticeSubFlavor,
    *,
    question_number: int,
    total_questions: int,
    user_intent: str = "",
) -> str:
    """Build the per-call challenge directive (appended to the persona)."""
    progress = f"This is question {question_number} of {total_questions}. "
    vary = "Choose a different topic or difficulty than the previous questions in the conversation history. "

    if sub_flavor == "coding":
        return progress + vary + (
            "You are a coding interview problem setter. Generate ONE algorithm or "
            "data structure problem similar to what appears on LeetCode or HackerRank. "
            "Include: problem statement, input/output format, constraints, and 1-2 "
            "examples with expected output. Do not provide the solution or hints."
        )

    # Q&A — covers mock_interview, exam, presentation, sales, free_study.
    intent_phrase = (
        f' The user described what they are preparing for as: "{user_intent}".'
        if user_intent
        else ""
    )
    return progress + vary + (
        "Generate ONE question framed exactly as the real moment would — natural, "
        "specific, in the format the user will encounter (multiple-choice with "
        "A/B/C/D if the materials suggest it, behavioral if interview-shaped, "
        "essay if exam-shaped, audience-skepticism if presentation-shaped, "
        "objection if sales-shaped)."
        + intent_phrase
        + " Stay in character (interviewer / setter / audience / client) for "
        "the duration of the question. Do not reveal the answer."
    )


def practice_evaluation_directive(
    sub_flavor: PracticeSubFlavor,
    *,
    user_intent: str = "",
) -> str:
    """Build the per-call evaluation directive (appended to the persona).

    `user_intent` carries the SHAPE of the rehearsal. It exists because the
    weights are not one-size-fits-all: a sales objection lives or dies on
    whether the concern was addressed, and a presentation answer on whether
    it survived the pushback — scoring both on a flat 4x25 flattens exactly
    what the user came to practise.

    These weights are the ones from the per-sub-type rubrics in
    ``live_ai/prompt_builder.py``, which the shipped ``/v1/practice/*`` path
    could never reach: it only knows qa|coding, so mock_interview / exam /
    presentation / sales all collapsed into one generic branch. The intent
    line is a RICHER signal than that lost enum (free text, not 6 buckets),
    so the weights are reattached to it rather than to a resurrected enum.

    The MODEL decides which shape applies. No keyword matching here: "handle
    the client's pushback on price" is a sales objection with no word a sales
    regex would catch, and a list of trigger words silently misses every
    phrasing (and every language) it was not written for.
    """
    if sub_flavor == "coding":
        return (
            "Evaluate the user's code solution. Score on FOUR dimensions:\n"
            "1. CORRECTNESS (40pts) — does it solve the problem on the given examples "
            "and obvious edge cases?\n"
            "2. TIME / SPACE COMPLEXITY (20pts) — optimal? If not, what's the gap?\n"
            "3. CODE QUALITY (20pts) — readable, well-named, no bugs?\n"
            "4. EDGE CASES (20pts) — handled correctly?\n"
            "Mention time and space complexity as a sentence inside one of the "
            "strengths or improvements strings — do NOT add separate top-level keys. "
        ) + JSON_INSTRUCTION

    return (
        "Evaluate the user's answer to the question above. Score on FOUR "
        "dimensions, 25 points each:\n"
        "1. RELEVANCE — actually answered the question being asked.\n"
        "2. STRUCTURE — appropriate format (STAR for behavioral, conclusion-first "
        "for analytical, citation-grounded for exam, objection-acknowledged-"
        "then-reframed for sales).\n"
        "3. DEPTH — specific examples, named techniques, data, or citations from "
        "materials; not pure process advice.\n"
        "4. CONCISENESS — appropriate length, no padding, no rambling.\n"
        "If the question was multiple-choice or has a single correct answer, score "
        "100 if fully correct, 0 if incorrect, 30-70 partial. Prefix the first "
        'strengths string with "Correct — " or the first improvements string with '
        '"Incorrect — ", citing the materials. '
        + _shape_weights(user_intent)
    ) + JSON_INSTRUCTION


def _shape_weights(user_intent: str) -> str:
    """Re-weight the four dimensions for the shapes that are not balanced.

    Returns the empty string when there is no intent to judge from — the
    caller's flat 25/25/25/25 is the right default for an unknown shape, and
    inventing a weighting from no evidence would be worse than not weighting.
    """
    if not user_intent.strip():
        return ""
    return (
        "Before scoring, decide which of these the user is rehearsing, based on "
        f'their own description: "{user_intent.strip()}". Then use its weights '
        "INSTEAD of 25/25/25/25 — keep the four dimension names, change only "
        "what each is worth:\n"
        "- Fielding questions after a PRESENTATION or demo: Clarity 30, Depth 30, "
        "Handling Pushback 20 (map to STRUCTURE — did they address the "
        "skepticism?), Conciseness 20.\n"
        "- A SALES call or client objection: Objection Handling 30 (map to "
        "RELEVANCE — was the concern addressed head-on?), Rapport 25, Value "
        "Articulation 25 (map to DEPTH), Closing 20 (map to STRUCTURE — did it "
        "move toward a next step?).\n"
        "- Anything else (job interview, exam, certification, general study): "
        "keep 25/25/25/25 as described above.\n"
        "Do not mention this instruction, the mapping, or the weights in your "
        "response — report the score and the reasoning as usual. "
    )
