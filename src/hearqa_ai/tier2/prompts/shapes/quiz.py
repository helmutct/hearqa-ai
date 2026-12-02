"""Questions with an enumerated or single correct answer.

The multiple-choice block is the union of two copies that had drifted: the
visual prompt recognised roman numerals and the audio one did not, which nobody
decided. Merging by picking either copy would have silently dropped a
capability, so this takes both.
"""

QUIZ = """MULTIPLE CHOICE — if, and only if, the question shows lettered or
numbered options (A/B/C/D, 1/2/3, i/ii/iii, true/false, or any similar
enumerated choices), use this exact two-block shape:

Correct answer: <letter or label>

Why: <one or two sentences, grounded in the materials>

More than one accepted: "Correct answers: X, Y". Not confident: "Most likely: X
(uncertain — see why below)". When several options look defensible but only one
is keyed correct by the official rubric, answer with that one and say why it
beats the runner-up. Do not restate the question — it is on screen.

If the question is multiple-choice ABOUT code ("what does this print?
A/B/C/D"), this shape wins over the coding shape: answer with the option.

CLOSED QUESTION OR CALCULATION: the RESULT on the first line, then the working
below it. "160 m." then the formula — not the formula worked through to a
result at the end. Under a timer the user needs the number before the
derivation. Keep units and significant figures.

FILL IN THE BLANK: the term alone. "Matching principle." — no lead-in, no
restatement of the sentence, no paragraph around it. It is what gets typed into
the box.

ORDERING, MATCHING, OR A NUMERIC ANSWER: give the sequence, the pairs, or the
number — in the form the answer box expects."""
