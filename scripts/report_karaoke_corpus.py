"""What is ACTUALLY in the banked karaoke catalogue.

WHY THIS EXISTS
===============
The menu store looked healthy — 865 banked rows — and that number is close to
meaningless on its own. `/v1/party/search` only short-circuits on a menu with
MORE THAN ONE entry (`router.py`: a one-entry row is a *seed*, used as a
fallback when the live search fails, deliberately not as a menu). So a row can
exist, be counted, and still cost a user the full 101-unit search.

Measured the first time this ran, against production:

    865 banked rows
    549 (63%) single-entry SEEDS  -> save nobody any time
    316 (37%) real menus
    774 (89%) with at least one singable entry

The cache was 63% decoration. Nothing in the repo reported that, so the only
way to notice was to go and look — which is exactly the kind of thing that
stops being noticed.

READ-ONLY AND FREE
==================
No writes, no YouTube calls. LRCLIB is not touched either: `singable` is read
from what was banked rather than re-derived, because this answers "what is in
the table", not "is the table right" (that is `backfill_menu_singability.py`).
So it can be run before and after a warm, as often as wanted, at zero cost.

RUN
===
    AWS_PROFILE=techrocks uv run python scripts/report_karaoke_corpus.py
    AWS_PROFILE=techrocks uv run python scripts/report_karaoke_corpus.py --limit 200
    AWS_PROFILE=techrocks uv run python scripts/report_karaoke_corpus.py --genres
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
from collections import Counter
from pathlib import Path

from hearqa_ai.home.discovery import song_key, song_store
from hearqa_ai.shared.dynamodb import close_resource, iter_by_pk_with_sk_prefix

# The genres a party actually sings, probed by artist/song keywords rather than
# by a stored label — menus carry no genre field, and adding one would mean a
# migration for a report. Keywords are a proxy, and an imperfect one: they
# answer "is this region represented at all", which is the question a warm run
# needs, not "how many sertanejo songs exist".
_GENRE_PROBES: dict[str, tuple[str, ...]] = {
    "samba/pagode": (
        "zeca pagodinho", "fundo de quintal", "revelacao", "exaltasamba",
        "raca negra", "jorge aragao", "beth carvalho", "alcione",
        "art popular", "sorriso maroto", "grupo revelacao", "pixote",
    ),
    "sertanejo": (
        "gusttavo lima", "marilia mendonca", "jorge e mateus", "henrique e juliano",
        "zeze di camargo", "chitaozinho", "maiara", "bruno e marrone",
        "leandro e leonardo", "victor e leo",
    ),
    "brazil pop": ("anitta", "ivete", "claudia leitte", "jota quest", "luan santana"),
    "brazil rock": (
        "legiao", "capital inicial", "titas", "cazuza", "engenheiros",
        "paralamas", "barao vermelho", "skank",
    ),
    "kpop": ("bts", "blackpink", "twice", "gangnam", "exo", "stray kids", "newjeans"),
    "80s": (
        "take on me", "tears for fears", "bon jovi", "journey", "cyndi lauper",
        "billie jean", "sweet dreams", "girls just", "africa toto",
    ),
    "rock intl": (
        "queen", "nirvana", "guns n roses", "metallica", "acdc", "ac dc",
        "led zeppelin", "beatles", "oasis", "radiohead",
    ),
}


def _catalogue() -> list[str]:
    """The curated warm list, loaded from its own script.

    Imported by path rather than as a module because `scripts/` is not a
    package — the same reason the sibling scripts are run with `uv run python
    scripts/...` rather than `-m`.
    """
    path = Path(__file__).with_name("prewarm_karaoke_catalogue.py")
    spec = importlib.util.spec_from_file_location("_prewarm", path)
    if spec is None or spec.loader is None:
        return []
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return list(getattr(mod, "CATALOGUE", []))


def _bar(n: int, total: int, width: int = 28) -> str:
    filled = 0 if total <= 0 else round(width * n / total)
    return "█" * filled + "·" * (width - filled)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="stop after N rows (0 = all)")
    ap.add_argument(
        "--genres",
        action="store_true",
        help="also list the curated songs that are still unwarmed",
    )
    args = ap.parse_args()

    sizes: Counter[int] = Counter()
    singable_any = 0
    singable_none = 0
    scanned = 0
    banked_keys: set[str] = set()

    # Menu keys are `<version>|<track key>`, and an EMPTY prefix is rejected by
    # DynamoDB, so scope the scan to the current version explicitly. Same
    # gotcha as `backfill_menu_singability.py`.
    for row in await song_store.iter_all():
        if args.limit and scanned >= args.limit:
            break
        # `iter_all` yields {songKey, artistKey, titleKey, candidates} — the
        # old `entries` / `SK` / `singable` names are gone with the old store.
        entries = row.get("candidates") or []
        if not entries:
            continue
        scanned += 1
        sizes[len(entries)] += 1
        # `hasSyncedLyrics` is TRI-STATE: absent means never probed, which is
        # not the same as "no words". Only a proven True counts here, matching
        # what `jukebox._banked` requires to put a song on a stage.
        if any(bool(e.get("hasSyncedLyrics")) for e in entries):
            singable_any += 1
        else:
            singable_none += 1
        sk = str(row.get("songKey") or "")
        if "|" in sk:
            banked_keys.add(sk.split("|", 1)[1])

    one_version = sum(c for n, c in sizes.items() if n <= 1)
    many = scanned - one_version

    print(f"\n  BANKED SONGS  ({scanned} rows)\n")
    # A one-candidate row is NO LONGER A DEAD SEED. Under the old store a
    # single-entry menu could not answer a party search at all — it would have
    # handed a room one forced version — so it saved nobody any quota. Now a
    # phrasing resolves through the ALIAS, which points at every song that
    # answers it, and one song with one good version is a perfectly serviceable
    # answer. This is reported as a shape, not a defect.
    print(f"    several versions  {many:5}  {_bar(many, scanned)}  {many / max(scanned,1) * 100:3.0f}%")
    print(f"    one version       {one_version:5}  {_bar(one_version, scanned)}  {one_version / max(scanned,1) * 100:3.0f}%")
    print()
    # What the KARAOKE stage can actually use. `jukebox._banked` requires
    # PROVEN synced lyrics, so an unprobed song is invisible to it until
    # `scripts/probe_song_lyrics.py` has asked LRCLIB (free, no YouTube quota).
    print(f"    proven lyrics     {singable_any:5}  {_bar(singable_any, scanned)}  {singable_any / max(scanned,1) * 100:3.0f}%")
    print(f"    unprobed or none  {singable_none:5}  {_bar(singable_none, scanned)}  {singable_none / max(scanned,1) * 100:3.0f}%")
    print("\n    versions per song:", dict(sorted(sizes.items())))

    # --- the curated list, and what of it is really warmed -------------------
    catalogue = _catalogue()
    if catalogue:
        uniq = sorted(set(catalogue))
        dupes = len(catalogue) - len(uniq)
        warmed: list[str] = []
        thin: list[str] = []
        for q in uniq:
            menu = await song_store.get(song_key.parts("", q))
            (warmed if menu and len(menu) > 1 else thin).append(q)

        print(f"\n  CURATED CATALOGUE  ({len(uniq)} unique"
              + (f", {dupes} DUPLICATES — each risks a 101-unit double-spend" if dupes else "")
              + ")\n")
        print(f"    warmed (real menu) {len(warmed):5}  {_bar(len(warmed), len(uniq))}  {len(warmed) / max(len(uniq),1) * 100:3.0f}%")
        print(f"    still to warm      {len(thin):5}  {_bar(len(thin), len(uniq))}  {len(thin) / max(len(uniq),1) * 100:3.0f}%"
              f"   = {len(thin) * 101:,} units")

        print("\n  GENRE COVERAGE  (curated list, warmed / present)\n")
        for genre, keys in _GENRE_PROBES.items():
            present = [k for k in keys if any(k in q for q in uniq)]
            hot = [k for k in present if any(k in q for q in warmed)]
            note = "  <- GAP" if not present else ""
            print(f"    {genre:14} present {len(present):2}/{len(keys):2}   warmed {len(hot):2}/{max(len(present),1):2}{note}")

        if args.genres and thin:
            print(f"\n  UNWARMED ({len(thin)}):")
            for q in thin:
                print(f"    {q}")

    await close_resource()


if __name__ == "__main__":
    asyncio.run(main())
