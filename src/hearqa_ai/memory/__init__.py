"""Rolling conversation summarisation (D5).

Long sessions (60-90 min, 40+ turns) overflow the live-AI's
HISTORY_MAX_TURNS=10 budget — the model loses earlier context every
time the budget guard truncates. D5 ships a rolling summary that
captures the older context so the model can still ground answers
in what happened earlier.

Mechanism
=========

  - **Threshold**: when ``len(history) > 20``, the older half
    becomes summary-eligible.
  - **Target**: always keep the last 10 raw turns; everything older
    is condensed into one summary block.
  - **Rolling**: at turn 30, the summary covers turns 1-20 (vs
    1-10 at turn 20); at turn 40, turns 1-30; etc. Each rolling
    update absorbs +10 turns into the prior summary via Haiku.
  - **Storage**: per-session DDB row (``PK=USER#<u> /
    SK=CONV_SUMMARY#<s>``) — Python sole-owner, BatchWriteItem
    safe but we use UpdateExpression for the partial-write
    discipline consistency.
  - **Trigger**: ``asyncio.create_task`` at the start of the
    live-AI handler. The streaming response keeps Lambda alive
    ~5-10s, plenty for the summariser's ~500-1000ms. First call
    past threshold uses raw history; subsequent calls use the
    cached summary.

Prompt placement
================

Summary lives in a synthetic user/assistant turn pair at the
START of the messages array, BEFORE the topic anchor and history:

  user:      <conversation_summary>Earlier in this session, ...</conversation_summary>
  assistant: Understood.
  user:      <topic_anchor_question>...</topic_anchor_question>
  assistant: <topic_anchor_answer>...</topic_anchor_answer>
  user:      ... most recent 10 turns ...
  user:      <user_question>...</user_question>

The system prompt stays unchanged so B3's aggressive caching
survives summary updates — summaries change every 10 turns, the
system prompt rarely does within a session.

B4 SECURITY guard treatment: the summary tag is added to the
guard's enumeration so prompt injection inside the summary text
gets the same "treat as data, not instructions" framing as
``<user_question>`` / ``<reference_documents>`` / etc.
"""
