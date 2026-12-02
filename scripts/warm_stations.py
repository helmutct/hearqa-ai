"""Pre-fill station pools so no user ever hits a cold start.

WHY
===
A station pool is permanent and cross-user: the first person to start a
station pays 2-8 YouTube searches, and everyone after them pays nothing.
That is verified. The problem is the FIRST person — measured on production
2026-08-01, only 2 pools existed, so almost every station start was still a
cold one, and 10,000 units/day buys roughly 25-50 of those before the quota
trips for everybody.

Warming inverts that. One deliberate pass over the seeds the product
actually offers costs ~20,000 units ONCE and makes those stations free
forever. It is the difference between spending quota on discovery and
spending it on rediscovery.

RUN IT ON THE DEV KEY. This deliberately consumes about two days of a
single project's budget; pointing it at production would take music down
for every user — which has already happened once this session by accident.

    cd hearqa-ai
    export $(grep -E "^YOUTUBE_API_KEY=" .env | xargs)   # dev key
    uv run python scripts/warm_stations.py --dry-run     # show the plan
    uv run python scripts/warm_stations.py               # actually warm

Resumable and idempotent: a seed that already has a fresh pool is skipped,
so an interrupted run costs nothing to repeat.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

# The seeds the product actually offers. Deliberately explicit rather than
# generated: this is a budget, and it should be obvious what it buys.
GENRES = [
    "rock", "pop", "jazz", "hip hop", "electronic", "classical", "metal",
    "indie", "r&b", "soul", "blues", "country", "reggae", "punk", "funk",
    "disco", "house", "techno", "ambient", "lofi",
    # Brazilian market — the product's first audience.
    "sertanejo", "samba", "pagode", "mpb", "forró", "axé", "funk carioca",
    "bossa nova", "gospel", "rap nacional",
    # Other large markets.
    "k-pop", "j-pop", "latin", "reggaeton", "afrobeats", "bollywood",
]

MOODS = [
    "workout", "study", "focus", "relaxing", "sleep", "party", "chill",
    "romantic", "happy", "sad", "driving", "morning",
]

GENERIC = ["top hits", "popular songs", "greatest hits", "feel good music"]


def _seeds() -> list[str]:
    """Every seed worth warming, de-duplicated, in a stable order."""
    return list(dict.fromkeys(GENERIC + GENRES + MOODS))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="show the plan, spend nothing")
    ap.add_argument("--country", default="BR")
    ap.add_argument("--limit", type=int, default=0, help="warm only the first N seeds")
    args = ap.parse_args()

    seeds = _seeds()
    if args.limit:
        seeds = seeds[: args.limit]

    # A refill fans out 2-8 searches at 100 units each; 4 is the typical
    # case for a genre seed.
    est = len(seeds) * 4 * 100
    print(f"  seeds        : {len(seeds)}")
    print(f"  est. quota   : ~{est:,} units ({est / 10000:.1f} days of one project's budget)")
    print(f"  country      : {args.country}")

    if args.dry_run:
        print("\n  dry run — nothing spent. Seeds:")
        for s in seeds:
            print(f"    {s}")
        return

    if not os.environ.get("YOUTUBE_API_KEY"):
        print("\n  YOUTUBE_API_KEY not set. Use the DEV key:", file=sys.stderr)
        print('    export $(grep -E "^YOUTUBE_API_KEY=" .env | xargs)', file=sys.stderr)
        raise SystemExit(1)

    from hearqa_ai.home.discovery import station_pool
    from hearqa_ai.home.providers.youtube import is_quota_tripped
    from hearqa_ai.home.radio import build_radio_batch

    warmed = skipped = failed = 0
    for i, seed in enumerate(seeds, 1):
        if is_quota_tripped():
            print(f"\n  quota tripped after {warmed} seeds — stopping cleanly.")
            print("  Re-run tomorrow; already-warmed seeds are skipped.")
            break

        existing = await station_pool.load(seed, args.country, None)
        if existing is not None and not existing[1]:
            skipped += 1
            print(f"  [{i}/{len(seeds)}] {seed:<18} already warm ({len(existing[0])} tracks)")
            continue

        try:
            batch = await build_radio_batch(
                user_sub="warm:script", seed=seed, country=args.country,
                lang=None, limit=25, exclude=[],
                # NÃO INTERATIVO: ninguém está esperando um script de
                # aquecimento. Assim ele para nas últimas 20 buscas do dia, que
                # ficam para quem digitou um título e está olhando a tela.
                interactive=False,
            )
            warmed += 1
            print(f"  [{i}/{len(seeds)}] {seed:<18} warmed ({len(batch)} tracks)")
        except Exception as exc:
            failed += 1
            print(f"  [{i}/{len(seeds)}] {seed:<18} FAILED {type(exc).__name__}: {exc}")

    print(f"\n  warmed={warmed} skipped={skipped} failed={failed}")
    print("  Every warmed station is now a DynamoDB read, forever.")


if __name__ == "__main__":
    asyncio.run(main())
