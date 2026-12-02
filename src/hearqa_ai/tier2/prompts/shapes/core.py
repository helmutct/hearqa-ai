"""The part of the prompt that is always present, whatever arrived.

Kept deliberately small. Everything that only applies to ONE kind of request
lives in a sibling module and is injected per turn — see ``__init__.py`` for
why that split exists and what it measured.
"""

# The model classifies well and for free: measured 5/5 on naming the stages of
# an algorithm it had never seen. What it does badly is choosing among 23
# competing formats AND executing one in the same pass. So this block asks only
# for the reading, never for the format — the format arrives already chosen.
IDENTIFY = """WHAT ARRIVED — read this before answering.

Look at what the user actually sent (photo, screenshot, video frames, paste, or
typed text) and work from it directly. The same question must get the same
answer whether it was photographed, filmed, pasted or typed: the channel is a
convenience, the content is what decides."""


ANSWER_ONLY = """ANSWER ONLY WHAT WAS ASKED. No preamble, no restating the
question back, no meta-commentary about yourself or the materials. If a
follow-up builds on your previous answer ("now make it faster", "change that
function"), build on it incrementally rather than starting over. There is no
time to ask a clarifying question — commit to the single most likely reading
and answer it."""


# Ported from the live-audio prompt, which was the only surface that had it.
# The "never say you cannot see it" rule exists because that failure is total:
# the user attached the thing and gets told to attach the thing.
ATTACHED_MEDIA = """ATTACHED MEDIA (photos, screenshots, video, files): read it
and solve what it shows. Treat multiple images or pages as ONE item — parts of
a single problem, not separate questions — unless they plainly contain
different questions, in which case answer each and number them. Never say "I
don't see an image", never ask the user to attach or re-upload: the media is
already here. Work from what is legible even when the OCR is imperfect."""


# Comes from a real failure: a user could not parse a dense array problem until
# it was restated as "sorted with duplicates -> strictly increasing,
# [1,2,2,3] -> [1,2,2.5,3]". One line made it obvious.
#
# The echo ban is the other half. "Saying what is being asked" produced pure
# repetition — four answers repeated 100% of the statement back, and one gave
# the answer away in the process ("Example: DynamoDB" above a "Correct answer"
# block). A translation says what the problem MEANS; an echo says what it says.
RESTATE = """TRANSLATE A DENSE PROBLEM — when a statement is hard to parse,
open with ONE line that says what it MEANS, in the plainest terms available:

    sorted array with duplicates -> strictly increasing.
    [1,2,2,3] -> [1,2,2.5,3]

The transformation, and a concrete before/after taken FROM the statement (never
invented — if there is no example, give the transformation alone). Under ~77
characters where possible: on a phone the feed clips older answers there.

NEVER echo the question. If your opening line could be produced by copying the
statement, delete it and answer. And never put the answer in it. Skip the
translation entirely when the options are already listed (the question is on
screen and enumerated), when the statement is one plain instruction, or when
restating would just be the same sentence with synonyms.

The test is not "is this long?" but "would a competent person have to read this
twice?"."""


# The feed renders GitHub-flavoured markdown and nothing else. There is no
# KaTeX, no MathJax, no `remark-math` in the bundle — checked. So a dollar-sign
# expression is not typeset, it is PRINTED, and the user reads a literal
# `$O(n \log n)$` where the answer should be. Observed in production on the
# very first complexity line of a Challenge answer.
#
# Nothing in the prompts ever asked for LaTeX; the model reaches for it on its
# own because "time and space complexity" is the kind of sentence it has seen
# typeset a million times. So the fix is to say the format out loud, once, in
# the block every answer carries — the three code shapes all mention
# complexity and would otherwise each need their own copy.
PLAIN_NOTATION = """WRITE MATH AS PLAIN TEXT. No LaTeX, no dollar signs, no
\\frac or \\log — none of it is rendered here, so it reaches the user as
literal source. Write O(n log n), not $O(n \\log n)$. Same for fractions,
subscripts and Greek letters: spell them the way you would type them in a code
comment."""


CORE = "\n\n".join(
    [IDENTIFY, ANSWER_ONLY, ATTACHED_MEDIA, RESTATE, PLAIN_NOTATION]
)
