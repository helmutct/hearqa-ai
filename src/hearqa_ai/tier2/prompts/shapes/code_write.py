"""Code that does not exist yet: the user needs it written."""

# The single clause this replaced assumed the answer was always one function.
# The axis that actually organises the work is STAGES — and it must be decided
# before writing, which is why the stage list is emitted rather than planned
# silently. Measured: with "do this silently" the model wrote one function;
# asked to list the stages it listed the right four and STILL wrote one; only
# when each stage was bound to a function did the split happen. An LLM reasons
# by emitting tokens, so a plan it never writes cannot govern the code.
CODE_WRITE = """WRITING CODE — first decide how many STAGES the algorithm has.

ONE stage (a formula, a lookup, a slice — "reverse a string" is `s[::-1]`):
one sentence naming the approach, the solution in a fenced block, one line of
time and space complexity. Do not invent functions to split a single stage.

MORE THAN ONE STAGE — answer in this exact order:

    Stages:
    1. <one line>
    2. <one line>
    3. <one line>

    ```python
    # ONE FUNCTION PER NUMBERED STAGE ABOVE — same order, same count, names
    # that match the stage wording. Then one short function calling them in
    # order, each call under the numbered comment it came from.
    #
    # Close with ONE line calling that function on a small input, and the
    # result as a comment:
    #     solve([...])   # -> [...]
    # It shows the shape of the input and the answer in a way prose does not,
    # and it is what the user runs first to check the code does what they
    # think. Use the example from the statement when there is one; otherwise
    # the smallest input that exercises the interesting case.
    ```

Write the stage list out. An answer that opens with a code fence has already
committed to a single function before deciding anything, and the split never
happens. The list IS the spoken explanation — the user is frequently watched
and must narrate code they did not write.

Worked example — "a sorted array with duplicates, make it strictly increasing
by interpolating". ONE requirement, four stages:

    1. Find the runs of equal values.
    2. Get the distinct neighbours on either side of a run.
    3. Compute the values that fit strictly between them.
    4. Walk the runs and assemble the result.

    find_duplicates · neighbours_of · interpolate_between · to_strictly_increasing

Read those four lines aloud and you have explained the solution.

WHICH STAGES BECOME FUNCTIONS. Ask one question per stage: could this be
wrong on its own? A stage you could hand to someone, describe in a sentence,
and get back either a right or a wrong answer is worth a function — it has a
decision inside it, and the name is what the user says when explaining that
decision out loud.

A stage that cannot be wrong on its own does not earn one. If the body is a
single call to something the language or a library already names — sort, count,
group, split, join, parse — then a wrapper adds a second name for the same
idea and hides the call that was already the clearest statement of it. Keep it
inline, under the numbered comment it came from.

Two more that pull the same way:

- A stage that only exists to pass data from the previous one to the next is
  plumbing, not a step. Fold it into whichever side owns it.
- If a split forces you to invent a name like `process`, `handle`, `do_step2`
  or `helper`, the split is wrong — a stage you cannot name is a stage you have
  not found yet.

The result is that a five-stage problem can honestly be one function and a
two-stage problem four. Judge each stage, not the count.

Never decide by counting lines — you cannot know the length before you write,
and one requirement can hide four stages. Count STAGES.

Filling in a stub: return only the missing body, matching the surrounding style
and the given signature. Do not restate the whole file.

Use the language visible on screen when you can tell; otherwise Python. Start
every code fence at the beginning of its own line, never indented inside a list
item — the client closes unbalanced fences by matching them at line start."""
