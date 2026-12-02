"""Bank real karaoke menus for the songs parties actually sing.

THE PROBLEM
===========
The menu index makes a REPEAT search free forever, and that mechanism is
verified working. But the catalogue is cold: measured on production, 8 of 10
popular karaoke songs still cost a full 100-unit search, because only ~14 songs
had ever been asked for. An opening-night party of 20 songs spends ~1,600 units
— 16% of the entire daily pool, for one room.

Karaoke repertoire is famously concentrated. A few hundred songs cover most of
what any party sings, so this walks that list ONCE, at a deliberate cost, and
every party afterwards is largely free.

WHY A SCRIPT AND NOT A BACKGROUND JOB
=====================================
It spends the shared YouTube quota, which is the scarcest resource the product
has and cannot be bought at any price. That should be a decision someone makes
on purpose, at a time they choose, with a budget they set — not something that
fires on its own and competes with live users for the same pool.

BUDGET IS THE POINT
===================
`--budget` is a HARD ceiling on units, defaulting to a fraction of a day. The
script stops when it is spent, and it skips anything already banked, so it is
safe to re-run tomorrow and pick up where it stopped.

RUN
===
    # See what it would do, spending nothing:
    AWS_PROFILE=techrocks uv run python scripts/prewarm_karaoke_catalogue.py --dry-run

    # Spend 2,000 units (~20 songs) — a fifth of a day:
    AWS_PROFILE=techrocks uv run python scripts/prewarm_karaoke_catalogue.py --budget 2000

NEVER run this against the production key while users are active if the daily
pool is already tight — check remaining quota first. The songs are ordered by
how likely a party is to ask for them, so a partial run is still the most
valuable partial run.
"""

from __future__ import annotations

import argparse
import asyncio

import httpx

from hearqa_ai.home.providers.youtube import _api_key
from hearqa_ai.home.discovery import song_key, song_store

# What rooms actually sing. Ordered by likelihood, so a budget-limited run
# banks the highest-value songs first.
#
# Deliberately a LIST, not a fetched chart: it is spending real quota, and a
# provider outage or a chart-format change should not silently redirect that
# spend at songs nobody asked for. Reviewable, and revised deliberately.
CATALOGUE: list[str] = [
    # Anglophone party standards
    "bohemian rhapsody", "don't stop believin", "sweet caroline", "livin on a prayer",
    "wonderwall", "hey jude", "dancing queen", "i will survive", "total eclipse of the heart",
    "summer nights", "shallow", "rolling in the deep", "someone like you", "let it go",
    "my heart will go on", "i want it that way", "wannabe", "no scrubs", "torn",
    "zombie", "creep", "wish you were here", "hotel california", "thunderstruck",
    "sweet child o mine", "nothing else matters", "enter sandman", "smells like teen spirit",
    "africa", "take on me", "billie jean", "beat it", "dancing in the dark",
    "girls just want to have fun", "like a prayer", "purple rain", "juice",
    "uptown funk", "shake it off", "shape of you", "believer", "radioactive",
    "somebody that i used to know", "hallelujah", "make you feel my love",
    "all of me", "perfect", "thinking out loud", "a thousand years",
    "can't help falling in love", "stand by me", "unchained melody",
    "you've lost that lovin feelin", "walking on sunshine", "mr brightside",
    "seven nation army", "wonderwall oasis", "yellow", "fix you", "viva la vida",
    # Brazil — the primary market
    "evidencias", "ai se eu te pego", "garota de ipanema", "vale tudo tim maia",
    "flor de lis", "infiel marilia mendonca", "sozinho caetano", "trem bala",
    "eu sei de cor", "exagerado", "o sol vitor kley", "anunciacao alceu valenca",
    "chega de saudade", "aguas de marco", "mas que nada", "pais tropical",
    # Latin America / Spain
    "despacito", "la bamba", "bailando", "livin la vida loca", "vivir mi vida",
    "la camisa negra", "hasta el amanecer", "propuesta indecente", "el perdon",
    # Japan
    "残酷な天使のテーゼ", "lemon kenshi yonezu", "pretender official hige dandism",
    "紅蓮華", "夜に駆ける", "上を向いて歩こう",
    # Korea
    "gangnam style", "dynamite bts", "spring day bts", "cheer up twice",
    # India
    "tum hi ho", "kal ho naa ho", "gerua", "channa mereya", "jai ho",
    # France / Germany / Italy
    "je veux zaz", "la vie en rose", "voyage voyage", "99 luftballons",
    "atemlos durch die nacht", "volare", "bella ciao",

    # --- Requested repertoire (2026-08-03) ------------------------------
    # Success-weighted on purpose: a party sings hits, and a hit is also what
    # the harvester wants as a seed, because its channel is the artist whose
    # whole catalogue is then worth enumerating for 1 unit per 50 tracks.

    # K-pop, the songs non-Korean rooms actually sing
    "butter bts", "boy with luv",
    "fake love bts", "ddu du ddu du blackpink",
    "kill this love blackpink", "how you like that blackpink",
    "gee girls generation", "i am the best 2ne1", "fantastic baby big bang",
    "growl exo", "ttl t ara", "nobody wonder girls",
    "sorry sorry super junior", "cupid fifty fifty", "seven jungkook",

    # 80s rock, across the countries that actually produced it
    "every breath you take",
    "with or without you", "final countdown", "eye of the tiger",
    "dont stop believin", "jump van halen", "pour some sugar on me",
    "here i go again whitesnake", "wanted dead or alive", "still loving you",
    "wind of change scorpions", "the final countdown europe",
    "i want to know what love is", "africa toto", "rosanna toto",
    "summer of 69", "sweet dreams eurythmics",
    "another one bites the dust", "under pressure", "smooth criminal",

    # Rock, every decade that still gets sung
    "satisfaction rolling stones", "paint it black",
    "come together", "let it be", "stairway to heaven", "black dog",
    "smoke on the water", "child in time",
    "we will rock you", "we are the champions",
    "sultans of swing", "comfortably numb", "another brick in the wall",
    "come as you are", "in bloom",
    "dont look back in anger", "champagne supernova",
    "karma police", "no surprises",
    "boulevard of broken dreams", "american idiot",
    "in the end linkin park", "numb linkin park", "chop suey",
    "last resort papa roach", "bring me to life evanescence",
    "welcome to the jungle", "paradise city", "november rain",
    "master of puppets", "one metallica",
    "back in black", "highway to hell", "tnt acdc",

    # Rock nacional brasileiro
    "eduardo e monica", "tempo perdido legiao urbana", "que pais e este",
    "pais e do brasil", "faroeste caboclo", "ainda e cedo",
    "will i ever see you again legiao", "pro dia nascer feliz",
    "geracao coca cola", "malandragem cassia eller",
    "socorro barao vermelho", "bete balanco", "pro dia nascer feliz barao",
    "vento ventania biquini cavadao", "zero a esquerda biquini",
    "sonifera ilha titas", "comida titas", "epitafio titas",
    "flores em vida titas", "a sua maneira capital inicial",
    "primeiros erros capital inicial", "independencia capital inicial",
    "tres lados nx zero", "cedo ou tarde nx zero",
    "quando a chuva passar paralamas", "meu erro paralamas",
    "lanterna dos afogados paralamas", "alagados paralamas",
    "e preciso saber viver titas", "exagerado cazuza",
    "codinome beija flor cazuza", "o tempo nao para cazuza",
    "ideologia cazuza", "brasil cazuza",
    "sampa caetano", "garota nacional skank",
    "e uma partida de futebol skank", "tanto faz skank",

    # Sertanejo — the songs rooms sing
    "evidencias chitaozinho xororo", "no dia em que eu sai de casa",
    "dois coracoes e uma historia bruno e marrone",
    "agora eu sei bruno e marrone", "vidro fume bruno e marrone",
    "sorte grande bruno e marrone", "por precisar de voce bruno e marrone",
    "borboletas victor e leo", "fada victor e leo",
    "deus e voce victor e leo", "nao precisa victor e leo",
    "e o amor zeze di camargo", "sonho de amor zeze di camargo",
    "pense em mim leandro e leonardo", "temporal de amor",
    "entre tapas e beijos leandro e leonardo",
    "camaro amarelo", "balada boa gusttavo lima",
    "60 segundos gusttavo lima", "cuida bem dela henrique e juliano",
    "aquele 1% henrique e juliano", "flor e o beija flor henrique e juliano",
    "graveto marilia mendonca",
    "todo mundo vai sofrer marilia mendonca",
    "jenifer gabriel diniz", "notificacao preferida zé felipe",
    "batom de cereja israel e rodolffo", "morena luan santana",
    "meteoro luan santana", "te esperando luan santana",
    "chorao jorge e mateus", "os anjos cantam jorge e mateus",
    "propaganda jorge e mateus", "logo eu jorge e mateus",

    # --- Requested repertoire (2026-08-05) -------------------------------
    # Chosen WITHOUT a review step, at the user's direction. The measurement
    # that prompted it: samba/pagode scored 0 of 12 probe artists present,
    # while sertanejo was 9/10 and K-pop 5/7 — so this is filling a hole the
    # reporter found, not padding a list that was already broad.
    #
    # Famous-first, per the file's own success weighting: a party sings hits,
    # and a hit is also the better harvester seed because its channel is an
    # artist whose whole catalogue is then worth enumerating at 1 unit per 50.

    # Samba / pagode — the genre with NO coverage at all before this
    "tarde em itapoa", "deixa a vida me levar", "verdade zeca pagodinho",
    "camarao que dorme a onda leva", "vacilao zeca pagodinho",
    "o show tem que continuar", "coracao em desalinho",
    "ta escrito revelacao", "velocidade da luz revelacao",
    "me leva exaltasamba", "gamei exaltasamba",
    "cheia de manias raca negra", "e a vida continua raca negra",
    "amor de chocolate", "eu e voce sempre",
    "coisinha do pai beth carvalho", "vou festejar beth carvalho",
    "nao deixe o samba morrer alcione", "sufoco alcione",
    "identidade jorge aragao", "coisa de pele jorge aragao",
    "nosso sonho claudinho e buchecha", "quero te encontrar",
    "sinais sorriso maroto", "assim voce mata o papai",

    # Brazilian pop — 1 of 5 probe artists present before this
    "show das poderosas anitta", "vai malandra anitta", "envolver anitta",
    "sorte grande ivete sangalo", "festa ivete sangalo",
    "cheguei claudia leitte", "beijar na boca",
    "so hoje jota quest", "na moral jota quest", "encontrar alguem",
    "eu me rendo skank", "ainda gosto dela skank",

    # 80s international — 5 of 9 present, and the misses are the obvious ones
    "take on me a-ha", "everybody wants to rule the world",
    "shout tears for fears", "livin on a prayer bon jovi",
    "you give love a bad name", "dont stop believin journey",
    "time after time cyndi lauper",
    "with or without you u2", "i still havent found what im looking for",
    "final countdown europe",

    # International rock — 4 of 10 present
    "smells like teen spirit nirvana", "come as you are nirvana",
    "sweet child o mine guns n roses",
    "nothing else matters metallica", "enter sandman metallica",
    "stairway to heaven led zeppelin", "whole lotta love",
    "back in black acdc", "highway to hell acdc",
    "let it be beatles", "come together beatles",
    "dont look back in anger oasis", "karma police radiohead",

    # K-pop — the remaining gaps
    "god's menu stray kids", "hype boy newjeans", "ditto newjeans",

]

# What one uncached search costs: `search.list` (100) plus one enrich (1).
_UNITS_PER_SEARCH = 101


async def _search_quota_exhausted() -> bool:
    """Is `search.list` specifically out of quota?

    WHY THIS EXISTS
    ===============
    Google returns `reason: rateLimitExceeded` for BOTH a per-second burst and
    an exhausted daily Search Queries allowance — the distinction is only in
    the human-readable `message`. Reading the reason code alone, I diagnosed a
    long run's 31 empty results as a burst and "fixed" it by slowing down.
    It was exhaustion; slowing down does nothing.

    That misreading is expensive in exactly one way: an empty result is banked
    as nothing and REPORTED as a thin/failed song, so a quota state looks like
    a catalogue gap. The songs are fine. The key is not.

    Checked by probing the endpoint itself rather than parsing the message,
    which is prose and not a contract. `videos.list` is deliberately NOT used
    as the probe: it has its own allowance and answers happily while search is
    dead, which is precisely how this failure hides.
    """
    key = _api_key()
    if not key:
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                "https://www.googleapis.com/youtube/v3/search",
                params={"part": "snippet", "q": "probe", "maxResults": 1, "key": key},
            )
    except Exception:
        return False  # a network blip is not a quota verdict
    return resp.status_code == 429


async def _already_banked(query: str) -> bool:
    """True if a REAL menu exists. A one-entry seed does not count — it is a
    fallback, not a menu, and the whole point here is to bank the choice."""
    # ONE lookup: the alias points at every song that answers this phrasing.
    # A phrasing answered by several songs, or one song holding several
    # versions, is a real menu; a single version is not what this exists to
    # bank.
    keys = await song_store.resolve_alias(song_key.alias(query))
    if len(keys) > 1:
        return True
    for key in keys:
        menu = await song_store.get(key)
        if menu and len(menu) > 1:
            return True
    return False


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="spend nothing; just report")
    ap.add_argument(
        "--budget",
        type=int,
        default=2000,
        help="hard ceiling on YouTube units to spend (default 2000, ~20 songs)",
    )
    args = ap.parse_args()

    from hearqa_ai.party.router import search_party

    # WITHOUT THE YOUTUBE KEY THIS SCRIPT IS WORSE THAN USELESS. It reports a
    # budget it never spent, every song comes back "thin", and the run looks
    # like the catalogue is unbankable rather than like a missing env var.
    # Learned the hard way: a full 3000-unit run banked 2 songs and marked 27
    # as failures, having spent nothing at all.
    if await _search_quota_exhausted():
        raise SystemExit(
            "YouTube `search.list` is out of daily quota on this key.\n"
            "Every song would come back empty and be reported as 'thin' — a\n"
            "catalogue gap that is really a quota state. Resets at midnight\n"
            "Pacific. `scripts/harvest_karaoke_artists.py` still works: it uses\n"
            "playlistItems/videos.list, which have a separate allowance."
        )

    # A duplicate is a 101-unit double-spend waiting to happen: within ONE cold
    # run the second occurrence is only skipped if the first actually banked a
    # multi-entry menu, so a song that came back thin is searched twice. Found
    # 20 of them on 2026-08-05, and 7 more the moment new songs were appended —
    # which is exactly why this is a hard stop rather than a comment asking
    # whoever edits the list to be careful.
    dupes = sorted({q for q in CATALOGUE if CATALOGUE.count(q) > 1})
    if dupes:
        raise SystemExit(
            f"CATALOGUE has {len(dupes)} duplicate entries, each risking a "
            f"101-unit double-spend:\n  " + "\n  ".join(dupes)
        )

    if not _api_key():
        raise SystemExit(
            "YOUTUBE_API_KEY is not set — every search would silently skip the "
            "provider and report a thin result.\n"
            "Use the DEV key (separate GCP project, its own 10k/day pool):\n"
            "  export $(grep -E '^YOUTUBE_API_KEY=' .env | xargs)"
        )

    class _Req:
        client = type("C", (), {"host": "prewarm-script"})()

    spent = 0
    banked = skipped = failed = 0

    for query in CATALOGUE:
        if await _already_banked(query):
            skipped += 1
            continue
        if spent + _UNITS_PER_SEARCH > args.budget:
            print(f"budget reached ({spent} units) — stopping with songs left to do")
            break
        if args.dry_run:
            print(f"  would search: {query}")
            spent += _UNITS_PER_SEARCH
            banked += 1
            continue
        try:
            res = await search_party(_Req(), q=query)
        except Exception as exc:  # one bad song must not end the run
            print(f"  FAILED {query}: {exc}")
            failed += 1
            continue
        spent += _UNITS_PER_SEARCH
        if len(res.items) > 1:
            banked += 1
            print(f"  banked {len(res.items):>2} versions: {query}")
        else:
            failed += 1
            print(f"  thin result ({len(res.items)}): {query}")
        # LRCLIB is one volunteer-run host; a gap keeps this neighbourly.
        #
        # This does NOT protect against the YouTube limit that actually stops
        # this script — see `_search_quota_exhausted` above. Slowing down does
        # not help when the daily Search Queries allowance is spent.
        await asyncio.sleep(0.6)

    verb = "would spend" if args.dry_run else "spent"
    print(
        f"\n{banked} banked, {skipped} already had menus, {failed} thin/failed; "
        f"{verb} ~{spent} units of the {args.budget} budgeted"
    )
    print(f"{len(CATALOGUE) - banked - skipped - failed} songs still to do")

    from hearqa_ai.shared.dynamodb import close_resource

    await close_resource()


if __name__ == "__main__":
    asyncio.run(main())
