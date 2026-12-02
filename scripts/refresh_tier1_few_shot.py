"""PR 20 — offline refresh of the Tier 1 gate's `_FEW_SHOT_EXAMPLES`.

Periodic job (intended to run once a month from cron / GitHub Actions
once enough telemetry has accumulated). Reads recent
``tier1_action=skip_hallucination`` entries from the HearQA/AI
CloudWatch Logs group, deduplicates by transcript text, ranks by
(reason quality × occurrence count), and emits a Python source
snippet that can be pasted into ``hearqa_ai/live_ai/pre_filter.py``
under a new ``_FEW_SHOT_EXAMPLES`` constant.

The job is intentionally NOT wired into a code-gen pipeline that
overwrites pre_filter.py directly — every refresh should land via a
PR so a human reviews the diff. Once enough data accumulates (target
≥ 100 distinct skip_hallucination events / month) the operator runs
this script, copies the printed snippet into pre_filter.py, opens
the PR, and (per PR 20's legacy-removal mandate) the hand-curated
placeholder — if one was ever added — is removed in the same diff.

Today the script intentionally returns an empty list when the
CloudWatch group doesn't yet have skip_hallucination events. The
generated snippet is still valid Python — just literally an empty
list. Future-us doesn't have to touch the script when the data
finally lands; only the PR-bump action changes.

Usage
=====

    poetry run python scripts/refresh_tier1_few_shot.py \\
        --log-group /aws/lambda/hearqa-ai \\
        --since 30d \\
        --top-k 20

Output is printed to stdout — pipe to a file or paste directly.

Environment
===========

Requires AWS credentials with ``logs:FilterLogEvents`` on the
target log group. The bedrock + DDB IAM the Lambda runs with is
NOT sufficient — use an operator profile or a one-shot
``aws-vault exec ...`` session.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass(frozen=True)
class FewShotExample:
    """One curated example pasted into pre_filter.py's
    ``_FEW_SHOT_EXAMPLES`` constant."""

    transcript: str
    reason: str
    occurrence_count: int


_SINCE_PATTERN = re.compile(r"^(?P<n>\d+)(?P<unit>[hdwm])$")


def parse_since(value: str) -> timedelta:
    """Parse a duration like ``30d`` / ``168h`` / ``4w`` / ``1m`` into
    a ``timedelta``. ``m`` is treated as 30 days — close enough for
    a monthly cadence."""
    m = _SINCE_PATTERN.match(value.strip())
    if not m:
        raise argparse.ArgumentTypeError(
            f"Invalid duration {value!r}; expected e.g. 30d, 168h, 4w, 1m",
        )
    n = int(m.group("n"))
    unit = m.group("unit")
    if unit == "h":
        return timedelta(hours=n)
    if unit == "d":
        return timedelta(days=n)
    if unit == "w":
        return timedelta(weeks=n)
    if unit == "m":
        return timedelta(days=n * 30)
    raise argparse.ArgumentTypeError(f"Unknown unit {unit!r} in {value!r}")


def fetch_skip_hallucination_events(
    *,
    log_group: str,
    since: timedelta,
) -> list[dict[str, object]]:
    """Pull the `ai_call_complete` events whose ``custom.tier1_action``
    is ``skip_hallucination``. Best-effort: returns ``[]`` on import
    error (boto3 not installed in the operator's shell) or empty log
    group. Operator failures (auth, permission) bubble up.

    The CloudWatch Logs filter syntax for nested JSON is:
        { $.event = "ai_call_complete" && $.custom.tier1_action = "skip_hallucination" }
    """
    try:
        import boto3  # type: ignore[import-untyped]
    except Exception as exc:  # pragma: no cover — operator setup issue
        print(
            f"[refresh_tier1_few_shot] boto3 not available: {exc}. "
            "Install via `poetry install` and re-run.",
            file=sys.stderr,
        )
        return []

    client = boto3.client("logs")
    end_ms = int(datetime.now(tz=UTC).timestamp() * 1000)
    start_ms = end_ms - int(since.total_seconds() * 1000)
    filter_pattern = (
        '{ $.event = "ai_call_complete" '
        '&& $.custom.tier1_action = "skip_hallucination" }'
    )

    events: list[dict[str, object]] = []
    next_token: str | None = None
    while True:
        kwargs: dict[str, object] = {
            "logGroupName": log_group,
            "startTime": start_ms,
            "endTime": end_ms,
            "filterPattern": filter_pattern,
        }
        if next_token is not None:
            kwargs["nextToken"] = next_token
        resp = client.filter_log_events(**kwargs)
        for ev in resp.get("events") or []:
            try:
                events.append(json.loads(ev["message"]))
            except (json.JSONDecodeError, KeyError):
                continue
        next_token = resp.get("nextToken")
        if not next_token:
            break
    return events


def select_top_k(
    events: list[dict[str, object]],
    *,
    top_k: int,
    min_reason_chars: int = 10,
) -> list[FewShotExample]:
    """Dedupe by transcript text, rank by (occurrence_count, reason
    length as a quality proxy), keep the first ``top_k``. ``min_reason
    _chars`` filters out one-word verdicts the LLM occasionally
    produces — they're not useful as few-shot anchors."""
    by_transcript: dict[str, list[str]] = defaultdict(list)
    for ev in events:
        custom = ev.get("custom") or {}
        if not isinstance(custom, dict):
            continue
        # Transcript text lives in custom['transcript'] today only for
        # tier1 events the router has chosen to log verbatim; otherwise
        # we fall back to the unscrubbed `question_chars` count as a
        # cheap dedup key (won't ship — explicit transcript logging is
        # planned for the same future PR that wires this script up).
        transcript = custom.get("transcript")
        reason = custom.get("tier1_reason")
        if not isinstance(transcript, str) or not isinstance(reason, str):
            continue
        if len(reason.strip()) < min_reason_chars:
            continue
        by_transcript[transcript.strip()].append(reason.strip())

    counter: Counter[str] = Counter({k: len(v) for k, v in by_transcript.items()})
    ranked = counter.most_common(top_k)
    out: list[FewShotExample] = []
    for transcript, count in ranked:
        # Pick the longest reason among observed — assume the model
        # emitted its best justification on its longest attempt.
        reasons = by_transcript[transcript]
        best_reason = max(reasons, key=len)
        out.append(
            FewShotExample(
                transcript=transcript,
                reason=best_reason,
                occurrence_count=count,
            ),
        )
    return out


def render_python_snippet(examples: list[FewShotExample]) -> str:
    """Format a paste-ready Python literal for ``pre_filter.py``.

    Generated snippet shape::

        _FEW_SHOT_EXAMPLES: list[tuple[str, str]] = [
            ("user transcript here", "gate reason here"),
            ...
        ]

    Order in the list matches the rank (most frequent first) so the
    LLM sees the highest-signal patterns earliest in its context.
    """
    if not examples:
        return (
            "# refresh_tier1_few_shot.py emitted 0 examples — log group\n"
            "# had no skip_hallucination events in the requested window.\n"
            "_FEW_SHOT_EXAMPLES: list[tuple[str, str]] = []\n"
        )
    lines = ["_FEW_SHOT_EXAMPLES: list[tuple[str, str]] = ["]
    for ex in examples:
        t = ex.transcript.replace("\\", "\\\\").replace('"', '\\"')
        r = ex.reason.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'    # observed {ex.occurrence_count}x')
        lines.append(f'    ("{t}", "{r}"),')
    lines.append("]")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Generate the Tier 1 gate's _FEW_SHOT_EXAMPLES constant "
            "from CloudWatch Logs skip_hallucination events."
        ),
    )
    parser.add_argument(
        "--log-group",
        default="/aws/lambda/hearqa-ai",
        help="CloudWatch Logs group to scan (default: %(default)s).",
    )
    parser.add_argument(
        "--since",
        type=parse_since,
        default=timedelta(days=30),
        help="Lookback window (e.g. 30d, 4w, 1m). Default: 30d.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=20,
        help="Maximum examples to include in the snippet (default: %(default)s).",
    )
    args = parser.parse_args(argv)

    events = fetch_skip_hallucination_events(
        log_group=args.log_group,
        since=args.since,
    )
    examples = select_top_k(events, top_k=args.top_k)
    print(render_python_snippet(examples))
    print(
        f"# generated from {len(events)} skip_hallucination events "
        f"({len(examples)} distinct transcripts kept).",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
