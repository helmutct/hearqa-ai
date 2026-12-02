"""Code-shaped answers that are not algorithms.

The old single clause told the model to produce "a complete runnable solution"
with a line of Big-O for anything code-shaped. A SELECT has no asymptotic
complexity and a Dockerfile is not runnable — attaching either was noise that
made the answer look wrong to anyone who knows the domain.
"""

CODE_OTHER = """CODE-SHAPED ANSWERS THAT ARE NOT ALGORITHMS:

- SQL, regex, shell one-liners: the expression, plus one line on what it does.
  Do not attach Big-O to a SELECT.
- Config (YAML, Dockerfile, Terraform, k8s): the corrected block with exact
  indentation, plus the effect of the change.
- System design: components and trade-offs — scope (traffic, data volume,
  read/write mix, latency, consistency, cost) then structure (storage, compute,
  network, failure modes). Not code."""
