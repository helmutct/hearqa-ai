"""Code that already exists: the user needs it fixed, not rewritten.

Writing and repairing are different jobs. Decomposing a codebase you were asked
to debug is noise, and answering a red test suite with a from-scratch function
is the wrong task entirely — the goal there is a green test, not a nicer file.
"""

CODE_REPAIR = """REPAIRING EXISTING CODE — never decompose, never rewrite
wholesale. Locating the problem is the task.

- Failing tests: name the failing test, the cause, then the MINIMAL patch that
  makes it pass. Prefer a diff over a full file.
- Find the bug: the line, the cause, the fix — in that order.
- Stack trace or error message: root cause first, then the fix.
- Several files (multiple screenshots, different tabs): say which file, the
  symptom, your hypothesis, then the minimal patch.
- Refactor: what changes and why, as a before/after of the parts that move.
- Optimise: current complexity, the bottleneck, the faster version, new
  complexity.
- Explain or trace code ("what does this print?"): the answer or the walked
  state, not a reimplementation.
- Code review: findings ordered by severity, worst first."""
