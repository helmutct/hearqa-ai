"""Sample interview-prep doc surfaced to anonymous Adi callers.

A small evergreen primer pinned to the system prompt so unauthenticated
visitors see Adi grounding answers in materials — demonstrating RAG
without exposing the library upload path or a user's real documents.

Content is public-domain interview-prep guidance (STAR method,
behavioural question framing, code-walkthrough discipline) so we don't
inherit any third-party licensing concerns. Kept short (~200 lines of
prose) so it fits the Bedrock context budget without pushing into
prompt-cache misses.
"""

ANON_SAMPLE_TITLE = "Behavioural Interview Primer (sample)"

ANON_SAMPLE_BODY = """
== BEHAVIOURAL QUESTIONS — THE STAR METHOD ==

When an interviewer asks a behavioural question — anything that starts
with "tell me about a time...", "describe a situation when...", "give
me an example of..." — the strongest answer follows STAR:

  S — Situation: one or two sentences naming the context. Who was the
      team, what was the project, when was it. Be specific but brief.

  T — Task: what YOU were responsible for. Distinguish your role from
      the team's role; interviewers want the individual contribution.

  A — Action: the steps you took. Walk through your reasoning, the
      trade-offs you weighed, the specific decisions you made. This
      is the longest section.

  R — Result: the measurable outcome. Include numbers where possible
      (latency dropped 40 %, revenue up 12 %, on-call pages cut in
      half). If a metric isn't available, describe the qualitative
      shift (team unblocked, stakeholder confidence restored).

Common failure modes:
  - Skipping Situation (interviewer can't anchor)
  - Talking about "we" instead of "I" (no individual signal)
  - Burying the Action (no insight into your reasoning)
  - No Result (no closure, no measurable value)


== CODING INTERVIEWS — TYPING DISCIPLINE ==

When a coding challenge appears (LeetCode-style problem, function stub,
"implement X"), the candidate is being evaluated on three axes:

  1. Correctness — does it return the right answer on the examples,
     plus the obvious edge cases (empty input, single element,
     duplicate values, integer overflow)?

  2. Complexity — what's the time + space, and is it optimal? The
     interviewer expects you to STATE the complexity aloud, not
     wait to be asked.

  3. Communication — can you explain the approach in one sentence
     before writing code? Naming the pattern ("sliding window with
     a hash map tracking last-seen index") signals you recognise the
     shape before diving in.

Anti-pattern: starting to type before stating the approach. Even when
the answer is obvious, the verbal preamble gives the interviewer
something to grade.


== SYSTEM-DESIGN QUESTIONS — FRAMING FIRST ==

Open-ended system-design questions ("design a URL shortener", "design
Twitter's home timeline") test your ability to scope. Before drawing
anything:

  - Clarify scale: QPS, data volume, read vs write ratio.
  - Clarify constraints: latency budget, consistency requirements,
    cost ceiling.
  - Clarify scope: what's in, what's out, what's a future phase.

Then commit to a structure:

  - Storage layer: what database (relational? NoSQL? cache?). Justify.
  - Compute layer: stateless services? Workers? Stream processors?
  - Network: load balancer, CDN, caching tier.
  - Failure modes: what breaks at 10× scale; what's the blast radius
    of a single component failing; how do we degrade gracefully.


== "TELL ME ABOUT YOURSELF" — THE OPENING ==

The standard opening question. Don't recite your resume. Instead:

  - Two sentences on what you do today + the headline win that brought
    you here.
  - One sentence on what you're excited about going forward.
  - One sentence on why this conversation specifically.

Three minutes max. Land it and stop talking — let the interviewer
follow up.


== SALARY / OFFER NEGOTIATION ==

When an offer comes in:

  - Don't accept on the call. "Thank you for the offer — can I take
    24 hours to consider?" is normal and signals professionalism.
  - Counter on TOTAL compensation, not just base. Base + bonus + equity
    + signing + relocation + benefits is the real number.
  - Have a counter-number ready before you ask. Anchored from your
    research (Levels.fyi, Glassdoor, peers).
  - Frame as collaboration, not demand. "I'm excited about the role.
    Here's what I'm seeing in the market at this level; is there
    room to close the gap?"


== POST-INTERVIEW ==

  - Within 24 hours: a short thank-you note to each panelist.
  - Reference one specific topic discussed — shows attention.
  - One sentence on next steps if not yet clarified.
"""


def anon_system_addendum() -> str:
    """The block we tack onto the Adi-general system prompt for
    anonymous chats. Frames the sample as "documents below" so Adi
    naturally cites it when relevant.
    """
    return (
        "REFERENCE DOCUMENTS (sample — auto-attached for visitors):\n"
        f"--- BEGIN {ANON_SAMPLE_TITLE} ---\n"
        f"{ANON_SAMPLE_BODY.strip()}\n"
        f"--- END {ANON_SAMPLE_TITLE} ---"
    )
