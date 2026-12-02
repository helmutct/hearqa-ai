"""Capture real provider results into a replayable corpus.

WHY
===
The YouTube Data API grants 10,000 units/day and a search costs 100, so
live testing is capped at ~100 queries per day across the whole project.
That is not enough to trust a ranker, and burning it on tests takes the
product down — which happened twice in one session.

But ranking is a PURE function of the candidate pool. Of the 26 functions
in the search path, 25 take envelopes and return a decision with no I/O.
So the expensive part (fetching candidates) needs to happen ONCE; every
subsequent ranking change can be evaluated against the stored pool for
free, forever.

Production already holds this data: the 1-hour search cache accumulates
real fan-outs, and at time of writing carried 235 distinct queries with
5,681 real envelopes — roughly 32,800 quota units already paid for and
otherwise thrown away when the TTL expires.

USAGE
=====
    # Snapshot whatever production has cached right now (0 quota):
    uv run python scripts/capture_corpus.py --from-prod

    # Add specific queries live (100 units each — use the DEV key):
    uv run python scripts/capture_corpus.py --live "query one" "query two"

The corpus is committed, so it becomes a permanent regression baseline: a
ranking change can be scored against hundreds of real pools before anyone
spends a unit.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

CORPUS = Path(__file__).resolve().parent.parent / "tests" / "corpus" / "pools.json"


def _load() -> dict:
    if CORPUS.exists():
        return json.loads(CORPUS.read_text(encoding="utf-8"))
    return {}


def _save(data: dict) -> None:
    CORPUS.parent.mkdir(parents=True, exist_ok=True)
    CORPUS.write_text(
        json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"  corpus: {len(data)} queries -> {CORPUS}")


def from_prod() -> dict:
    """Pull real fan-outs out of the production search cache. Zero quota.

    These rows expire on a 1-hour TTL, so this is genuinely reclaiming data
    that is otherwise discarded.
    """
    raw = subprocess.run(
        [
            "aws", "dynamodb", "query",
            "--table-name", "HearQA", "--region", "us-east-1",
            "--key-condition-expression", "PK = :pk",
            "--expression-attribute-values", '{":pk":{"S":"HOME#SEARCH"}}',
            "--max-items", "400", "--output", "json",
        ],
        capture_output=True, text=True,
        env={**os.environ, "AWS_PROFILE": "techrocks"},
    )
    if raw.returncode != 0:
        print(f"  aws query failed: {raw.stderr[:200]}", file=sys.stderr)
        return {}

    out: dict = {}
    for item in json.loads(raw.stdout).get("Items", []):
        query = item.get("query", {}).get("S", "")
        if not query:
            continue
        try:
            payload = json.loads(item.get("resultJson", {}).get("S", "") or "{}")
        except ValueError:
            continue
        pool = ([payload["winner"]] if payload.get("winner") else []) + list(
            payload.get("candidates") or []
        )
        if pool:
            out[query] = pool
    return out


async def live(queries: list[str]) -> dict:
    """Fetch queries from the real API. 100 quota units EACH — dev key only."""
    if not os.environ.get("YOUTUBE_API_KEY"):
        print("  YOUTUBE_API_KEY not set (use the DEV key)", file=sys.stderr)
        return {}

    from hearqa_ai.home.providers.youtube import enrich_videos, search_youtube

    out: dict = {}
    for q in queries:
        results = await search_youtube(
            q, limit=25, country="BR", music_only=True, lang=None
        )
        enrich = await enrich_videos([r.src for r in results if r.src])
        for env in results:
            info = enrich.get(env.src) or {}
            if info.get("durationSeconds") is not None:
                env.durationSeconds = float(info["durationSeconds"])
        out[q] = [json.loads(e.model_dump_json()) for e in results]
        print(f"  captured {q!r}: {len(results)} envelopes (100 units)")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-prod", action="store_true", help="reclaim prod cache (0 quota)")
    ap.add_argument("--live", nargs="*", default=[], help="fetch queries live (100 units each)")
    args = ap.parse_args()

    corpus = _load()
    before = len(corpus)

    if args.from_prod:
        corpus.update(from_prod())
    if args.live:
        corpus.update(asyncio.run(live(args.live)))

    _save(corpus)
    print(f"  added {len(corpus) - before} new queries")


if __name__ == "__main__":
    main()
