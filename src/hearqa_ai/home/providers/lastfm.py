"""Last.fm provider — "play something like this" similarity seeds.

Turns a seed ("more like Radiohead", "songs like Bohemian Rhapsody", or the
track that's playing) into a list of similar artists/tracks, which the caller
resolves to playable items via ``find_all`` (YouTube / CC music / etc.). This
is what powers music *discovery* beyond a literal search.

Scales: Last.fm's API is free + generous (no per-day cap like YouTube), and we
DDB-cache every lookup — so it's an app-level, bounded cost. Degrades cleanly:
no ``LASTFM_API_KEY`` (or any error) returns ``[]`` and the caller falls back to
a normal genre/artist search, so the feature still does something useful unkeyed.

Auth: ``LASTFM_API_KEY`` env (free developer key). Read per-call so a
terraform-applied key propagates without a cold-start reboot.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
import unicodedata

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.home.discovery import identity
from hearqa_ai.home.discovery.query import strip_artist
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item, ttl_attrs

log = get_logger(__name__)

API_BASE = "https://ws.audioscrobbler.com/2.0/"
_CACHE_PK = "HOME#LASTFM"
CACHE_TTL_SECONDS = 7 * 86400  # 7 days — similarity graphs are very stable

# How many tag artists to FETCH and cache, regardless of what a caller asked
# for. The cache row is shared across callers with different limits, so it must
# hold the widest useful answer or the narrowest caller poisons it for the rest.
#
# 100 is Last.fm's page size and the natural stopping point. It paginates
# further — 300+ per tag was measured — but page 2 is where a ROOM stops
# recognising the artist, which is the only thing a party cares about:
#
#     sertanejo #1  Marília Mendonça        #100 Milionário e José Rico  (known)
#     sertanejo #101 Janaynna               #201 Christian & Cristiano   (tail)
#
# So this is a QUALITY ceiling, not an API one. Raising it adds obscurity, and
# obscurity on a karaoke stage is a room that stops singing.
_TAG_FETCH_LIMIT = 100

#: Width of a cached `artist.getTopTracks` row. Deep enough that a genre
#: station's fame ranking (12 artists) and the karaoke jukebox both read a full
#: table from one shared row, since the key carries no limit.
#:
#: PUBLIC, because a caller that wants the WHOLE table has to name this number
#: to get it, and hardcoding its value at the call site is how the two drift.
#: `artist.fame_ranks` asked for 20 and silently marked ranks 20-29 as absent.
#:
#: ⚠️ DUZENTOS PORQUE A LINHA É COMPARTILHADA, e a chave não carrega o `limit`.
#: Quem pede menos GRAVA menos para todo mundo — o comentário de
#: `targets._HITS_POR_ARTISTA` registra um chamador que pediu 5 e capou em 5 o
#: ranqueamento de quem pedia 12. Então a linha guarda o mais fundo que alguém
#: precisa, e cada leitor corta no que quer.
#:
#: TRINTA ERA RASO PARA A PERGUNTA "isto é famoso?". A tabela do Elvis tem
#: "My Way" na posição 76 — 77.225 ouvintes, uma gravação célebre dele — e a
#: 30 ela simplesmente não existia. Medido, a profundidade não é privilégio
#: anglófono: 氷川きよし, Amália Rodrigues, Luiz Gonzaga, Cartola, Jorge Aragão
#: e Nusrat Fateh Ali Khan devolvem 200 igualmente.
#:
#: CUSTO: 0,32s contra 0,26s e ~5,3 KB por linha, cacheada 7 dias, zero cota do
#: YouTube.
TOP_TRACKS_FETCH_LIMIT = 200


def _api_key() -> str | None:
    # os.environ first (Lambda), then Settings (which loads the repo .env by
    # absolute path) — otherwise a local run silently has no key and the
    # provider returns nothing instead of failing.
    if "LASTFM_API_KEY" in os.environ:
        # SET-BUT-EMPTY means deliberately disabled (the
        # terraform.tfvars-loss scenario the degradation tests
        # simulate). Falling back to Settings there would hide
        # exactly the outage those tests exist to catch.
        return os.environ["LASTFM_API_KEY"].strip() or None
    return (getattr(get_settings(), "lastfm_api_key", "") or "").strip() or None


def _cache_key(method: str, *parts: str) -> str:
    blob = "|".join([method, *(p.lower().strip() for p in parts)])
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _attribution_key(title: str) -> str:
    """Cache key for "who performs this song", ACCENT-FOLDED.

    Must fold, because the thing it unlocks — `song_key.parts` —
    folds too. Without it "Fuscão Preto" and "fuscao preto" hash differently,
    so a listener typing without accents (the normal case in Brazil) misses an
    attribution that is sitting right there, generates no track key, and pays a
    full 100-unit search for a song already in the index. Measured exactly that
    before this: "cuida bem dela" resolved free while "fuscao preto" did not.

    Folded ONLY here rather than inside `_cache_key`, which is shared with
    every other Last.fm answer — changing that would silently invalidate all of
    them at once.

    ⚠️ THE RECURRING BUG IN THIS FUNCTION, twice now, is ASYMMETRY: it is called
    on WRITE with a clean `title` and on READ with the user's raw utterance.
    Anything true of one side and not the other silently costs 100 units per
    miss, with no error and no log line — the search just quietly re-pays.

        1st: accents. Write "Fuscão Preto", read "fuscao preto" -> miss.
             Fixed by folding (above).
        2nd: the artist prefix. Write "Shallow", read "lady gaga shallow"
             -> miss. Fixed in `remember_attribution` by storing both forms.

    Every other `_cache_key` caller is symmetric (same builder both sides), and
    `song_key.parts` normalises internally so it CANNOT drift. This
    function is the one place where the two sides are built differently, which
    is why it is the one place this keeps happening.

    Before changing anything here, ask: does the read side see exactly this
    string? If not, the fix belongs on the WRITE side — store the extra form —
    rather than trying to guess the utterance back into a title.
    """
    return _cache_key("canonical", identity.normalise(title))


async def _read_cache(key: str) -> list[str] | None:
    try:
        row = await get_item(_CACHE_PK, key)
    except Exception as exc:  # storage hiccup → miss, do a live call
        log.warning("lastfm_cache_read_failed", error=str(exc))
        return None
    if not row or float(row.get("expiresAt") or 0) < time.time():
        return None
    try:
        seeds = json.loads(row.get("seedsJson") or "[]")
        return seeds if isinstance(seeds, list) else None
    except (ValueError, TypeError):
        return None


async def _write_cache(key: str, seeds: list[str]) -> None:
    """Store an answer, INCLUDING "nobody could attribute this".

    This used to open with `if not seeds: return`, which silently dropped every
    negative write. Three call sites pass `[]` on purpose to record an abstention
    — and all three were no-ops, so an unattributable title re-paid a Last.fm
    call AND a per-item model call on every single request, forever. Measured on
    production before the fix: 0 of 8,737 cached rows held a negative result,
    and asking "raga jog" twice cost two live calls.

    That cost fell hardest on exactly the long-tail, non-Anglophone catalogue
    this product exists to reach — the set that GROWS as the catalogue grows.

    `_read_cache` already distinguishes a miss (`None`) from a cached abstention
    (`[]`), and every caller already branches on `cached is not None`, so storing
    the empty list is all that was missing.
    """
    now = int(time.time())
    try:
        await put_item(
            _CACHE_PK, key,
            {
                "seedsJson": json.dumps(seeds, ensure_ascii=False),
                "expiresAt": now + CACHE_TTL_SECONDS,
                # `ttl` is the ONLY attribute DynamoDB evicts on — see
                # `shared/dynamodb.TTL_ATTRIBUTE`, which is asserted against the
                # terraform table definition. A cosmetic `ttlSeconds` twin used
                # to be written beside it; it evicted nothing and is gone.
                **ttl_attrs(now + CACHE_TTL_SECONDS),
            },
        )
    except Exception as exc:  # non-fatal
        log.warning("lastfm_cache_write_failed", error=str(exc))


async def _call(params: dict[str, str]) -> dict | None:
    key = _api_key()
    if not key:
        return None
    params = {**params, "api_key": key, "format": "json"}
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(API_BASE, params=params)
            resp.raise_for_status()
            return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("lastfm_call_failed", method=params.get("method"), error=str(exc))
        return None


#: Quantos vizinhos BUSCAR, independente do que o chamador pediu. A linha de
#: cache é compartilhada por nove chamadores que pedem de 3 a 10, então ela tem
#: de guardar o suficiente para o mais faminto — senão quem pede menos primeiro
#: fixa o teto de todo mundo por sete dias.
#:
#: Não custa nada a mais: o Last.fm não tem cota diária e a resposta é uma
#: chamada só, do mesmo tamanho de página. Dez cobre o maior pedido atual
#: (`for_you.py`) com folga.
_SIMILAR_FETCH_MAX = 10


async def similar_seeds(artist: str, track: str | None = None, *, limit: int = 8) -> list[str]:
    """Return up to ``limit`` search-ready seed strings similar to the input.

    With a track → ``track.getsimilar`` ("Artist - Title" strings). With only an
    artist → ``artist.getsimilar`` (artist names). Empty list when unkeyed or on
    any error (caller degrades to a plain search). Cached 7 days in DynamoDB.

    BUSCA SEMPRE O MÁXIMO, FATIA NA LEITURA. A chave do cache é
    `(tipo, artista, faixa)` e NÃO inclui o `limit` — de propósito, porque uma
    linha por limite multiplicaria o armazenamento por nada. Mas isso só é
    correto se o que está guardado for sempre a lista COMPLETA.

    Não era. Guardava-se o resultado já cortado pelo `limit` de quem chegou
    primeiro, e os nove chamadores deste módulo pedem de 3 a 10 — então quem
    pediu 2 fixava 2 para todo mundo, por sete dias. Medido: `Queen` pedido com
    `limit=8` devolvia 2 (`Freddie Mercury`, `Roger Taylor`) enquanto a API
    crua devolvia 8, e a fila de uma estação parava em 8 faixas por falta de
    vizinhos.
    """
    artist = (artist or "").strip()
    if not artist:
        return []
    track = (track or "").strip()

    ck = _cache_key("track" if track else "artist", artist, track)
    cached = await _read_cache(ck)
    if cached is not None:
        log.info("lastfm_cache_hit", artist=artist[:40], track=track[:40])
        return cached[:limit]

    # O QUE SE BUSCA NÃO É O QUE O CHAMADOR PEDIU — ver o docstring. Pede-se o
    # teto e guarda-se inteiro; o corte por `limit` acontece na volta, para os
    # dois caminhos (cache e rede) igualmente.
    fetch = max(limit, _SIMILAR_FETCH_MAX)

    if track:
        data = await _call({
            "method": "track.getsimilar", "artist": artist, "track": track,
            "limit": str(fetch), "autocorrect": "1",
        })
        items = ((data or {}).get("similartracks") or {}).get("track") or []
        seeds = [
            f"{(t.get('artist') or {}).get('name', '')} - {t.get('name', '')}".strip(" -")
            for t in items if isinstance(t, dict) and t.get("name")
        ]
    else:
        data = await _call({
            "method": "artist.getsimilar", "artist": artist,
            "limit": str(fetch), "autocorrect": "1",
        })
        items = ((data or {}).get("similarartists") or {}).get("artist") or []
        seeds = [a.get("name", "").strip() for a in items if isinstance(a, dict) and a.get("name")]

    # GRAVA INTEIRO, DEVOLVE FATIADO. Inverter estes dois é o bug: gravar o
    # corte fixa o menor `limit` que já passou por aqui para todos os outros.
    seeds = [s for s in seeds if s][:fetch]
    await _write_cache(ck, seeds)
    log.info(
        "lastfm_similar_ok",
        artist=artist[:40], track=track[:40], count=len(seeds), asked=limit,
    )
    return seeds[:limit]


#: Quantas tags do artista considerar. Elas vêm ordenadas por peso; o fim da
#: lista é ruído de um usuário só ("seen live", "greek" para Marina Sena).
_TAGS_DO_ARTISTA = 15


async def cenas_do_artista(artista: str) -> set[str]:
    """As cenas que a comunidade associa a este artista, dobradas.

    Serve para uma pergunta só: quem aparece numa tag de cena PERTENCE àquela
    cena, ou só foi marcado por alguém? MEDIDO nas 25 mais ouvidas de `forro`,
    a tag do artista rejeita Lady Gaga, Lily Allen, Ney Matogrosso e Milton
    Nascimento, e mantém Falamansa, Luiz Gonzaga, Alceu Valença e Calcinha
    Preta.

    ⚠️ JAMAIS COMO FILTRO, e a mesma medida diz por quê: em `qawwali` ela não
    confirma Sukhwinder Singh nem Saeen Zahoor, que são legítimos e têm poucos
    ouvintes marcando tags. Cortar por ausência apagaria a cauda de toda cena
    pouco catalogada. Ela ORDENA — quem a cena confirma vem primeiro, o resto
    vem depois, e ninguém é descartado.

    Cacheada 30 dias, zero cota do YouTube.
    """
    artista = (artista or "").strip()
    if not artista:
        return set()
    ck = _cache_key("cenasdoartista", artista)
    cached = await _read_cache(ck)
    if cached is not None:
        return set(cached)
    data = await _call({
        "method": "artist.gettoptags", "artist": artista, "autocorrect": "1",
    })
    if data is None:
        return set()  # transporte falhou — não se grava um "não tem tag"
    itens = ((data or {}).get("toptags") or {}).get("tag") or []
    if isinstance(itens, dict):
        itens = [itens]
    fora = {
        _strip_accents(str(t.get("name") or "")).lower().strip()
        for t in itens[:_TAGS_DO_ARTISTA]
    }
    fora.discard("")
    await _write_cache(ck, sorted(fora))
    return fora


async def confirma_a_cena(
    artistas: list[str], cena: str, *, em_paralelo: int = 6
) -> set[str]:
    """Quais destes artistas a cena `cena` de fato reconhece.

    Devolve os nomes CRUS que confirmaram. Quem não confirmou não é rejeitado
    — ver `cenas_do_artista`: quem se cala é a fonte, nunca o app.
    """
    alvo = _strip_accents((cena or "").lower()).strip()
    if not alvo or not artistas:
        return set()
    porta = asyncio.Semaphore(em_paralelo)

    async def _um(nome: str) -> tuple[str, bool]:
        async with porta:
            return nome, alvo in await cenas_do_artista(nome)

    pares = await asyncio.gather(
        *(_um(a) for a in dict.fromkeys(artistas)), return_exceptions=True
    )
    return {
        nome for r in pares
        if not isinstance(r, BaseException) for nome, ok in [r] if ok
    }


async def artist_top_tag(artist: str) -> str | None:
    """The single most-representative genre/style tag for an artist, via
    ``artist.gettoptags`` (e.g. "Radiohead" → "alternative rock"). Used to
    CLUSTER a user's loved artists into Daily-Mix-style groups (Phase 16.4) —
    Last.fm's own community tags are exactly the kind of loose genre affinity
    that makes for a good "these go together" grouping. ``None`` when unkeyed,
    the artist has no tags, or on any error. Cached 30 days (tags for an
    established artist are effectively permanent)."""
    artist = (artist or "").strip()
    if not artist:
        return None
    ck = _cache_key("toptag", artist)
    cached = await _read_cache(ck)
    if cached is not None:
        return (cached[0] if cached else None)
    data = await _call({"method": "artist.gettoptags", "artist": artist, "autocorrect": "1"})
    items = ((data or {}).get("toptags") or {}).get("tag") or []
    # Tags are pre-sorted by weight (most representative first); skip
    # near-meaningless meta-tags ("seen live", "spotify") that don't cluster.
    _SKIP = {"seen live", "spotify", "favorites", "favourite", "beautiful", "awesome"}
    tag = next(
        (t.get("name", "").strip() for t in items
         if isinstance(t, dict) and t.get("name") and t["name"].strip().lower() not in _SKIP),
        None,
    )
    await _write_cache(ck, [tag] if tag else [])
    log.info("lastfm_toptag_ok", artist=artist[:40], tag=tag)
    return tag


async def tag_top_artists(tag: str, *, limit: int = 12) -> list[str]:
    """Top artists for a GENRE/tag (e.g. "jazz" → Miles Davis, John Coltrane, …)
    via ``tag.gettopartists``.

    This is the RIGHT seed expansion for a GENRE station: ``artist.getsimilar``
    returns garbage when fed a genre PHRASE ("jazz standards" → a random metal
    band), whereas the genre's real top artists, once YouTube-resolved by their
    NAME, give a clean on-genre station (searching "Miles Davis" returns Miles
    Davis; searching "jazz" returns lofi-ambient livestreams). Popular-leaning by
    construction (top artists). Empty on unkeyed / error / unknown tag. Cached 7d."""
    tag = (tag or "").strip()
    if not tag:
        return []
    # ALWAYS FETCH THE FULL LIST, then slice for this caller.
    #
    # The key deliberately does NOT carry `limit`, so one cache row serves
    # every caller — but that only works if the row holds the WIDEST answer.
    # It did not: the row stored whatever the first caller asked for, and
    # `canonical_artist` asks with `limit=1` to test "is this word a genre?".
    #
    # So one search for the WORD "sertanejo" cached a single artist under
    # `tag|sertanejo` for 7 days, and every genre station afterwards got one
    # artist instead of twelve. Measured live: Last.fm returned 10 artists for
    # sertanejo and 10 for mpb while our cache served exactly 1 of each — a
    # one-artist "genre" station, on the two biggest Brazilian genres.
    #
    # Fetching `_TAG_FETCH_LIMIT` regardless of the caller costs nothing extra
    # (one keyless, uncapped Last.fm call either way) and makes the shared row
    # correct for the widest asker.
    ck = _cache_key("tag", tag)
    cached = await _read_cache(ck)
    if cached is not None:
        log.info("lastfm_tag_cache_hit", tag=tag[:40])
        return cached[:limit]

    seeds = await _fetch_tag_artists(tag)

    # ACCENT FALLBACK. Last.fm's tag index is keyed on the UNACCENTED spelling,
    # so an accented genre name comes back all but empty while its folded form
    # returns a full canon. Measured live against the real API:
    #
    #     forró                       3     forro                       100
    #     axé                         2     axe                         100
    #     reggaetón                   0     reggaeton                   100
    #     música popular brasileira   0     musica popular brasileira   100
    #     sertanejo universitário     5     sertanejo universitario      93
    #     musique française           0     musique francaise           100
    #
    # Every one is Portuguese, Spanish or French — the tags that fail are
    # exactly the non-Anglophone catalogue this product exists to reach, which
    # is the same shape as the popularity heuristics this module records
    # testing and rejecting. `forró` returning 3 meant a shipped Brazilian
    # shelf repeated the identical three-artist seed set on every refill.
    #
    # ONLY WHEN THE ACCENTED FORM CAME BACK THIN. `chanson française` and
    # `fado` return 100 accented, and replacing a good answer with a folded
    # one risks answering a different tag's question — so this is a rescue,
    # never a normalisation. Costs one extra keyless call on the tags that are
    # broken today and nothing at all on the rest.
    folded = _strip_accents(tag)
    if len(seeds) < _TAG_MIN_USEFUL and folded != tag:
        rescued = await _fetch_tag_artists(folded)
        if len(rescued) > len(seeds):
            log.info(
                "lastfm_tag_accent_fallback",
                tag=tag[:40], folded=folded[:40],
                before=len(seeds), after=len(rescued),
            )
            seeds = rescued

    # THE SAME RESCUE FOR A HYPHENATED GENRE NAME.
    #
    # Last.fm treats "k pop" and "k-pop" as different tags, and the spaced form
    # is a long tail of obscure acts while the hyphenated one is the genre:
    #
    #     k pop    32 artists   Happy Pledis, F.T Triple, Lee Jae Young…
    #     k-pop   100 artists   LE SSERAFIM, TWICE, BTS, NewJeans
    #     j pop    57 artists   Tao Tsuchiya, FINAL SPANK HAPPY…
    #     j-pop   100 artists   YOASOBI, Lisa, 米津玄師, Ado
    #
    # A shipped K-pop shelf was therefore seeded from artists almost nobody
    # asked for. Note the count alone does not reveal this — 32 clears
    # `_TAG_MIN_USEFUL` — which is why this uses a HIGHER bar: a genre tag that
    # returns well under a full page has usually matched something narrower
    # than the genre.
    #
    # ONLY WHEN THE SPACED FORM CAME BACK SHORT, and only ever replacing it
    # with a LONGER answer, so this cannot damage a tag that is legitimately
    # spaced. Measured across 14 tags: it fires on exactly the two broken ones.
    # "hip hop", "trip hop", "new wave" and "synth pop" return 100 either way
    # and are never retried; "chanson francaise", "bossa nova", "drum and bass"
    # and "musica popular brasileira" return 100 spaced and 0-36 hyphenated,
    # and keep their own answer because the rescue only replaces on MORE.
    hyphenated = tag.replace(" ", "-")
    if len(seeds) < _TAG_FULL_PAGE and hyphenated != tag:
        rescued = await _fetch_tag_artists(hyphenated)
        if len(rescued) > len(seeds):
            log.info(
                "lastfm_tag_hyphen_fallback",
                tag=tag[:40], hyphenated=hyphenated[:40],
                before=len(seeds), after=len(rescued),
            )
            seeds = rescued

    await _write_cache(ck, seeds)
    log.info("lastfm_tag_ok", tag=tag[:40], count=len(seeds))
    return seeds[:limit]


# Below this a tag has not really answered: it cannot fill even one refill's
# seed window, so the station repeats the same artists every time. Deliberately
# small — this only decides whether to spend one extra free call, and a tag
# that legitimately has few artists simply keeps its own answer.
_TAG_MIN_USEFUL = 12

#: Quantas MÚSICAS pedir por cena.
#:
#: ⚠️ MIL, E A LARGURA É O PONTO desde que esta lista virou EVIDÊNCIA DE FAMA
#: e não só uma fonte de alvos. Cada faixa que a cena lista é uma música que
#: alguém reconhece; cortar em 100 descarta evidência de graça — a chamada
#: custa o mesmo e é cacheada 7 dias.
#:
#: Medido, o que cada cena realmente tem: `80s`, `new wave`, `jazz`, `samba` e
#: `fado` devolvem 1.000; `enka` 522, `forró` 507, `qawwali` 204, `maracatu`
#: 86. O teto não corta nenhuma delas.
_TAG_TRACKS_LIMIT = 1000

# A full page of tag artists. Below this, a MULTI-WORD tag has usually matched
# something narrower than the genre it names — "k pop" returns 32 obscure acts
# while "k-pop" returns the 100 that define it. Only ever triggers one extra
# free call, and only ever accepts a strictly longer answer.
_TAG_FULL_PAGE = 100


def _strip_accents(text: str) -> str:
    """Fold accents off LATIN, CYRILLIC and GREEK letters. "forró" -> "forro".

    NOT `identity.normalise`: that also strips punctuation and decoration,
    which would turn "r&b" into "r b" and "chanson française" into a different
    query than the one Last.fm indexes. The only difference that matters here
    is the accent.

    SCRIPT-LIMITED, and that limit is the whole correctness argument. In these
    three scripts a combining mark is a diacritic on a base letter, so removing
    it yields an alternative SPELLING of the same word — which is exactly the
    variant Last.fm indexes under. In much of the world a combining mark is a
    LETTER, and removing it destroys the word:

        ジェイポップ (j-pop)  -> シェイホッフ    dakuten are combining marks
        ลูกทุ่ง (luk thung) -> ลกทง          Thai vowels are combining marks
        கர்நாடக (carnatic)  -> கரநாடக        Tamil vowel signs likewise

    An unrestricted fold would quietly search those mangled strings on any tag
    that came back thin — a silent, market-shaped failure of exactly the kind
    this module already records four times over. Returning the input unchanged
    for those scripts costs nothing: the caller only uses the folded form when
    it returns MORE artists than the original.
    """
    out: list[str] = []
    for ch in unicodedata.normalize("NFD", text or ""):
        if unicodedata.combining(ch):
            continue
        out.append(ch)
    folded = unicodedata.normalize("NFC", "".join(out))
    return folded if _is_accent_foldable(text or "") else text


def _is_accent_foldable(text: str) -> bool:
    """True when every letter is Latin, Cyrillic or Greek.

    Checked on the LETTERS rather than the marks: a tag mixing scripts
    ("J-Pop ジェイポップ") must not be folded on the strength of its ASCII half.
    """
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    return all(
        unicodedata.name(c, "").startswith(("LATIN", "CYRILLIC", "GREEK"))
        for c in letters
    )


async def _fetch_tag_artists(tag: str) -> list[str]:
    """One `tag.gettopartists` call, parsed. Always asks for the widest answer."""
    data = await _call(
        {"method": "tag.gettopartists", "tag": tag, "limit": str(_TAG_FETCH_LIMIT)}
    )
    items = ((data or {}).get("topartists") or {}).get("artist") or []
    names = [a.get("name", "").strip() for a in items if isinstance(a, dict) and a.get("name")]
    return [s for s in names if s][:_TAG_FETCH_LIMIT]


async def _fetch_tag_tracks(tag: str) -> list[tuple[str, str]]:
    """One `tag.gettoptracks` call, parsed into `(artista, título)`."""
    data = await _call(
        {"method": "tag.gettoptracks", "tag": tag, "limit": str(_TAG_TRACKS_LIMIT)}
    )
    items = ((data or {}).get("tracks") or {}).get("track") or []
    fora: list[tuple[str, str]] = []
    for t in items:
        if not isinstance(t, dict):
            continue
        titulo = (t.get("name") or "").strip()
        artista = ((t.get("artist") or {}).get("name") or "").strip()
        if titulo and artista:
            fora.append((artista, titulo))
    return fora[:_TAG_TRACKS_LIMIT]


async def musicas_da_cena(tag: str, *, limit: int = 1000) -> set[tuple[str, str]]:
    """As MÚSICAS que uma cena reconhece, como pares `(artista, título)`.

    ⚠️ SÓ COMO EVIDÊNCIA POSITIVA. Estar na cena prova que a música é
    reconhecida; não estar não prova nada — medido em nove hits de nicho, a tag
    encontra quatro, e 大月みやこ "白い海峡" e Umm Kulthum "Alf Leila Wa Leila"
    são famosas e não estão em tag nenhuma.

    As chaves voltam DOBRADAS (`identity.artist_key`/`clean_title`), porque é
    assim que quem lê procura.
    """
    from hearqa_ai.home.discovery import identity

    faixas = await tag_top_tracks(tag, limit=limit)
    return {
        (identity.artist_key(a), identity.clean_title(t, artist=a))
        for a, t in faixas
        if a and t
    }


#: AS CENAS QUE FORMAM O MUNDO. Amplas de propósito e de vários continentes e
#: décadas — não uma lista do gosto de ninguém. Uma cena a mais só acrescenta
#: evidência; nenhuma delas decide sozinha (ver `EM_QUANTAS_CENAS`).
CENAS_DO_MUNDO = (
    "rock", "pop", "hip hop", "jazz", "blues", "soul", "funk", "reggae",
    "country", "electronic", "classical", "metal", "punk", "folk", "rnb",
    "disco", "house", "techno", "indie", "alternative", "80s", "90s", "60s",
    "70s", "2000s", "dance", "latin", "salsa", "cumbia", "tango", "samba",
    "bossa nova", "mpb", "forro", "sertanejo", "pagode", "axe", "fado",
    "flamenco", "chanson", "schlager", "kpop", "jpop", "enka", "bollywood",
    "qawwali", "afrobeat", "highlife", "reggaeton", "ska", "gospel", "opera",
    "ambient", "grunge", "new wave", "post-punk", "synthpop",
    "progressive rock", "classic rock", "hard rock", "psychedelic", "motown",
    "doo wop", "rockabilly", "surf", "trap", "drill",
)


#: `{(artista, título dobrado): o título como a cena o escreve}`.
#:
#: ⚠️ SEPARADO DA CONTAGEM DE PROPÓSITO. A contagem é o veredito e viaja por
#: todo o motor; o título cru só interessa a quem vai PERGUNTAR ao modelo.
#: Misturá-los faria um dicionário `{título: int}` carregar strings, e foi
#: exatamente esse tipo de mistura (`_completo` valendo bool ou float) que já
#: vazou por um filtro `isinstance` neste projeto.
TITULOS_CRUS: dict[tuple[str, str], str] = {}


async def em_quantas_cenas(
    musicas: set[tuple[str, str]] | None = None,
) -> dict[tuple[str, str], int]:
    """`{(artista, título): quantas cenas reconhecem}` — a medida da MÚSICA.

    ⚠️ É ABSOLUTA. Contar cenas independentes não é relativo a nada: nem ao
    catálogo de quem canta, nem ao tamanho de uma cena. Uma posição dentro de
    uma lista sempre é — "Seamus", lado-B do Pink Floyd, fica em 52º em `blues`
    porque quase nenhum fã do Floyd usa essa tag.

    Custo: uma chamada por cena, cacheada 7 dias, ZERO cota do YouTube.
    """
    from hearqa_ai.home.discovery import identity

    fora: dict[tuple[str, str], int] = {}
    for cena in CENAS_DO_MUNDO:
        try:
            faixas = await tag_top_tracks(cena, limit=_TAG_TRACKS_LIMIT)
        except Exception:  # noqa: BLE001 - uma cena muda não derruba as outras
            continue
        for artista, titulo in faixas:
            if not artista or not titulo:
                continue
            limpo = identity.clean_title(titulo, artist=artista)
            chave = (identity.artist_key(artista), limpo)
            if musicas is not None and chave not in musicas:
                continue
            fora[chave] = fora.get(chave, 0) + 1
            # ⚠️ O TÍTULO CRU FICA GUARDADO, e não é detalhe. Quem pergunta ao
            # modelo "este upload é a música grande embrulhada?" precisa das
            # DUAS strings cruas: com as dobradas o mesmo modelo erra o par
            # (`'the reaper'` × `'don t fear the reaper'` → False), porque a
            # normalização apagou os parênteses que carregavam a evidência.
            TITULOS_CRUS.setdefault(chave, titulo)
    return fora


async def tag_top_tracks(tag: str, *, limit: int = _TAG_TRACKS_LIMIT) -> list[tuple[str, str]]:
    """As MÚSICAS mais ouvidas de uma cena — `(artista, título)`, em ordem.

    A fonte que responde "o que esta cena reconhece?" sem passar por quem toca.
    Cacheada 7 dias, zero cota do YouTube.

    ⚠️ QUEM SE CALA É A FONTE, NUNCA O APP. Uma cena que o Last.fm não
    cataloga devolve pouco ou nada aqui, e a cadeia SEGUE — os alvos por
    artista valem, a busca por nome vale, a colheita vale. O produto entrega
    20 músicas famosas para qualquer pedido. Nenhuma linha desta função pode
    ser lida como permissão para entregar menos.
    """
    tag = (tag or "").strip()
    if not tag:
        return []
    chave = _cache_key("tagtracks", tag.casefold())
    guardado = await _read_cache(chave)
    if guardado is not None:
        return [tuple(x.split("\x1f", 1)) for x in guardado if "\x1f" in x][:limit]

    faixas = await _fetch_tag_tracks(tag)
    dobrada = _strip_accents(tag)
    if dobrada != tag:
        # ⚠️ O GATILHO É A VARIEDADE DE ARTISTAS, E NÃO A CONTAGEM DE FAIXAS.
        #
        # `tag_top_artists` resgata quando vieram POUCOS nomes, e para artistas
        # isso basta. Para MÚSICAS não: medido, `forró` devolve 88 faixas — bem
        # acima de qualquer piso de quantidade — e são 25 artistas com Pabllo
        # Vittar ocupando o topo, enquanto `forro` devolve 54 artistas com
        # Falamansa, Clara Nunes e Ney Matogrosso. A resposta acentuada não é
        # PEQUENA, é ESTREITA.
        #
        #     tag                        acent.  dobrada   artistas
        #     forró                          88      100   25 vs 54
        #     axé                            51      100   18 vs 28
        #     sertanejo universitário        12      100    3 vs 47
        #     música popular brasileira       0       73    0 vs 54
        #
        # ⚠️ E É RESGATE, NUNCA NORMALIZAÇÃO: `fado` e `jazz` devolvem 27 e 43
        # artistas nas DUAS grafias, então nada muda para elas. Trocar sempre
        # arriscaria responder à pergunta de outra tag — a mesma prudência que
        # `tag_top_artists` documenta logo acima.
        de_agora = len({a for a, _ in faixas})
        resgatadas = await _fetch_tag_tracks(dobrada)
        if len({a for a, _ in resgatadas}) > de_agora:
            log.info(
                "lastfm_tag_tracks_accent_fallback",
                tag=tag[:40], folded=dobrada[:40],
                artistas_antes=de_agora,
                artistas_depois=len({a for a, _ in resgatadas}),
            )
            faixas = resgatadas

    if faixas:
        await _write_cache(chave, [f"{a}\x1f{t}" for a, t in faixas])
    log.info("lastfm_tag_tracks", tag=tag[:40], tracks=len(faixas))
    return faixas[:limit]


# The module's real surface. This listed THREE names while eight were imported
# from outside — including `_track_listeners`, called from `party/jukebox.py`
# across a package boundary. An `__all__` that understates the surface is worse
# than none: it says "these are the supported names" while callers depend on
# others, so a rename looks safe and is not.
__all__ = [
    "artist_top_tag",
    "artist_top_tracks",
    "cached_canonical_artist",
    "canonical_artist",
    "performs_track",
    "remember_attribution",
    "similar_seeds",
    "tag_top_artists",
    "CENAS_DO_MUNDO",
    "TITULOS_CRUS",
    "cenas_do_artista",
    "confirma_a_cena",
    "nome_da_musica",
    "audiencia_da_musica",
    "audiencia_de",
    "em_quantas_cenas",
    "nome_canonico_do_ato",
    "musicas_da_cena",
    "tag_top_tracks",
    "track_listeners",
]


# A song title needs this many listeners on its top result before we believe
# the attribution. Calibrated live: real songs sit in the hundreds of thousands
# to millions (AC/DC "Thunderstruck" 1.76M, Michel Teló "Ai Se Eu Te Pego"
# 269k), while a genre phrase returns junk in the low thousands ("pop hits" ->
# a band literally called "Pop Hits", 1,680 listeners; "80s rock" -> 35). The
# gap is three orders of magnitude, so this threshold is not a fine-tuned edge.
_ATTRIBUTION_MIN_LISTENERS = 50_000


# How much more popular the top artist must be than the runner-up. Without it a
# genuinely ambiguous title would get a confident-looking wrong answer.
# Measured: canonical/second ratios run 1.6x (Hello: Adele over Lionel Richie)
# to 82x (Creep: Radiohead). 1.5x accepts the tightest real case while still
# rejecting a coin-flip.
_ATTRIBUTION_MIN_RATIO = 1.5


# Impostor catalogues DECLARE themselves. Measured across 20 top tracks each on
# 37 artists: every one of 27 genuine artists scored 0.00 — including tiny indie
# acts (EIX 26k listeners, Kuina 29k) — while 8 of 10 karaoke/cover labels
# scored 0.30–1.00 ("Dani California (as made famous by...)", "Yoga (Made
# Popular By...)"). Zero false positives is the property that matters: the cost
# of a false positive is refusing real music.
_COVER_CATALOGUE_RX = re.compile(
    r"\b(?:as\s+made\s+(?:famous|popular)\s+by|made\s+(?:famous|popular)\s+by"
    r"|in\s+the\s+style\s+of|originally\s+performed\s+by|karaoke|backing\s+track"
    r"|tribute\s+to)\b|\(\s*cover\s*\)",
    re.IGNORECASE,
)

# A third of a catalogue self-declaring is unambiguous. The lowest positive
# measured was 0.30 (The Rock Heroes) and the highest genuine was 0.00, so this
# sits in a gap with no observed values in it — not a tuned edge.
_COVER_CATALOGUE_FRACTION = 0.25

# NO POPULARITY RATIO. Three were tested against holdout data and all three
# were rejected, because every one encodes an assumption that is false for
# whole genres:
#
#   * absolute listener floor (50k)        — rejects Marília Mendonça (11,597)
#   * share of the title's best performer  — rejects Shreya Ghoshal (0.01,
#                                            Bollywood credits composers) and
#                                            Yo-Yo Ma (0.03, classical credits
#                                            the composer)
#   * share of the artist's own audience   — genuine spans 0.0001–0.61 and
#                                            impostors 0.0000–0.36: OVERLAP
#
# Popularity is not the axis these classes differ on. What remains is what can
# actually be known: does the pairing EXIST, and does the catalogue advertise
# itself as covers.


#: A decoração que o YouTube põe no título e que o Last.fm não conhece.
_DECORACAO_DO_UPLOAD = re.compile(
    r"\s*[\(\[][^)\]]*?(oficial|official|video|vídeo|clipe|audio|áudio|lyric|"
    r"letra|hd|4k|remaster|remasterizad|ao vivo|live|legendad|full)"
    r"[^)\]]*[\)\]]",
    re.I,
)


def nome_da_musica(titulo_cru: str, artista: str) -> str:
    """O nome da música COM a pontuação — o que o provedor entende.

    ⚠️ NÃO É `identity.clean_title`, e a diferença é enorme. Aquela dobra para
    virar CHAVE do nosso índice: apaga pontuação, acentos e maiúsculas, porque
    duas grafias têm de casar. O Last.fm faz o oposto — ele guarda o título
    como o artista o escreveu, e a pontuação é parte do nome:

        "old time rock roll"      ->        45 ouvintes
        "Old Time Rock & Roll"    ->   362.581
        "voodoo child"            ->   136.547
        "Voodoo Child (Slight Return)" ->  907.845

    Então aqui só sai a DECORAÇÃO do upload — o "Artista - " na frente e os
    parênteses de "(Official Video)". O resto fica como está.
    """
    from hearqa_ai.home.discovery import identity

    t = str(titulo_cru or "")
    chave = identity.artist_key(artista)
    for sep in (" - ", " – ", " — ", " | "):
        if sep in t:
            esquerda, direita = t.split(sep, 1)
            if chave and identity.artist_key(esquerda) == chave:
                t = direita
    t = _DECORACAO_DO_UPLOAD.sub("", t).strip(" -–—|·")
    # ⚠️ E O SUFIXO DE VERSÃO NO FIM, se o nome sobreviver sem ele. O upload
    # traz "(DVD Universos)", "(US Stereo Version)", "(Taylor Swift NOW)" — o
    # Last.fm cataloga a MÚSICA, não a edição:
    #
    #     "Xote dos Milagres (DVD Universos)"    ->        1 ouvinte
    #     "Xote dos Milagres"                    ->  157.893
    #     "You Won't See Me (US Stereo Version)" ->        2
    #     "You Won't See Me"                     ->  400.640
    #
    # ⚠️ SÓ SE SOBRAR NOME. "Voodoo Child (Slight Return)" é o nome inteiro da
    # música, e cortá-lo custaria 907.845 ouvintes — por isso quem decide é o
    # CHAMADOR, tentando as duas formas e ficando com a que a fonte reconhece.
    return t


#: Abaixo disto a fonte não reconheceu a grafia — não é uma medida de fama.
#: Um punhado de ouvintes é gente que escrobblou aquela edição exata.
_RECONHECEU = 100

_SUFIXO_DE_VERSAO = re.compile(r"\s*[\(\[][^)\]]*[\)\]]\s*$")


def sem_sufixo(titulo: str) -> str:
    """O título sem o `(...)` final, ou ele mesmo quando não sobra nome."""
    curto = _SUFIXO_DE_VERSAO.sub("", str(titulo or "")).strip()
    return curto or str(titulo or "")


async def audiencia_da_musica(
    artista: str, titulo: str
) -> tuple[int | None, int | None]:
    """`(listeners, playcount)` DESTA música. `(None, None)` = não sei.

    ⚠️ AUSENTE NÃO É ZERO, e a diferença é o produto inteiro. O `track.getInfo`
    devolve zero para uma string que ele não reconhece, e isso acontece com
    música mundialmente famosa — gravar zero ali a enterraria em qualquer
    ordenação por audiência. Uma falha de transporte também devolve `None`,
    nunca zero.

    ⚠️ `autocorrect=1` AQUI, ao contrário de `track_listeners`. Aquela função
    pergunta "este par existe?" e precisa da resposta literal; esta pergunta
    "quanta gente ouve esta música?", e a grafia do upload do YouTube quase
    nunca é a do Last.fm.

    Cacheada 7 dias, zero cota do YouTube.
    """
    # v2: a chave é versionada porque a REGRA de perguntar mudou (o
    # sufixo de versão passou a ser tentado). Sem versionar, as linhas
    # gravadas pela regra antiga serviriam o número errado por 7 dias —
    # "cache the output, version the code".
    ck = _cache_key("audiencia3", artista, titulo)
    cached = await _read_cache(ck)
    if cached is not None:
        try:
            return int(cached[0]), int(cached[1])
        except (IndexError, TypeError, ValueError):
            return None, None

    data = await _call({
        "method": "track.getInfo", "artist": artista, "track": titulo,
        "autocorrect": "1",
    })
    if data is None:
        return None, None  # transporte falhou — não se grava um "não sei"
    faixa = data.get("track") or {}
    try:
        ouvintes = int(faixa.get("listeners") or 0)
        execucoes = int(faixa.get("playcount") or 0)
    except (TypeError, ValueError):
        return None, None
    # ⚠️ SE A FONTE NÃO RECONHECEU, TENTE SEM O SUFIXO DE VERSÃO — e fique com
    # a resposta MAIOR. "Voodoo Child (Slight Return)" é o nome inteiro e
    # perde tudo se cortado; "Xote dos Milagres (DVD Universos)" só é
    # encontrado depois do corte. Tentar as duas e ficar com a que a fonte
    # reconhece resolve os dois sem escolher entre eles.
    # ⚠️ O PISO NÃO É ZERO. A fonte devolve 1 ou 2 ouvintes para a grafia com
    # sufixo — um punhado de gente que escrobblou aquela edição específica —
    # e isso é indistinguível de "não conheço". Medido: "Xote dos Milagres
    # (DVD Universos)" devolve 1, e sem o sufixo, 157.893.
    curto = sem_sufixo(titulo)
    if ouvintes < _RECONHECEU and curto != titulo:
        outros = await _call({
            "method": "track.getInfo", "artist": artista, "track": curto,
            "autocorrect": "1",
        })
        outra = (outros or {}).get("track") or {}
        try:
            o2 = int(outra.get("listeners") or 0)
            e2 = int(outra.get("playcount") or 0)
        except (TypeError, ValueError):
            o2 = e2 = 0
        if o2 > ouvintes:
            ouvintes, execucoes = o2, e2
    await _write_cache(ck, [str(ouvintes), str(execucoes)])
    return ouvintes, execucoes


async def audiencia_de(
    musicas: list[tuple[str, str]], *, em_paralelo: int = 6
) -> dict[tuple[str, str], tuple[int | None, int | None]]:
    """Os números de várias músicas, em paralelo e com teto.

    ⚠️ O TETO NÃO É EDUCAÇÃO, É CORREÇÃO. Um `gather` solto sobre um lote
    grande faz o Last.fm limitar a taxa, e a resposta limitada volta VAZIA —
    que é indistinguível de "esta música não existe". Já custou 148 abstenções
    falsas num pool de forró.
    """
    from hearqa_ai.home.discovery import identity

    porta = asyncio.Semaphore(em_paralelo)

    async def _um(par: tuple[str, str]):
        artista, titulo = par
        async with porta:
            # ⚠️ A MARCA DO CANAL SAI ANTES DE PERGUNTAR, e não só antes de
            # arquivar. Esta função dobrava o `artista` para montar a CHAVE do
            # resultado e mandava a string CRUA para o Last.fm — o mesmo
            # "dobrar de um lado só" que este projeto já registra duas vezes.
            #
            # O `subtitle` de um envelope é o nome do CANAL, e o Last.fm não
            # tem artista chamado "Legião Urbana - Topic". MEDIDO, a mesma
            # música em duas grafias:
            #
            #     "Legiao Urbana - Topic"  ->          1 ouvinte
            #     "Legiao Urbana"          ->    139.936 ouvintes
            #     "Barão Vermelho - Topic" ->          3
            #     "Barão Vermelho"         ->    165.219
            #
            # A mediana de `rock nacional dos anos 90` era 15 ouvintes numa
            # fila de Legião Urbana, Titãs e Cássia Eller — e qualquer decisão
            # por audiência lia essas faixas como desconhecidas.
            return par, await audiencia_da_musica(
                identity.strip_channel_branding(artista) or artista, titulo
            )

    pares = await asyncio.gather(
        *(_um(m) for m in musicas), return_exceptions=True
    )
    fora: dict[tuple[str, str], tuple[int | None, int | None]] = {}
    for r in pares:
        if isinstance(r, BaseException):
            continue
        (artista, titulo), numeros = r
        fora[(identity.artist_key(artista),
              identity.clean_title(titulo, artist=artista))] = numeros
    return fora


async def track_listeners(artist: str, title: str) -> int:
    """Listeners for THIS exact (artist, track) pairing. 0 when it does not exist.

    `autocorrect=0` is load-bearing. With autocorrect ON, Last.fm silently
    rewrites the artist and answers about someone else: asking for
    "Highway to Hell / Thunderstruck" returns AC/DC's **1,757,967**, which would
    wave through the exact impostor this check exists to stop. With it off, the
    truth: **3,467**.

    CACHED, because this runs once per candidate track: harvesting a 200-track
    channel is 200 lookups, and re-harvesting repeats every one. Uncached, a
    slow or rate-limited Last.fm would stall the whole harvest — turning an
    optimisation into a liability. Existence does not change, so the answer
    keeps for the standard 7 days like every other Last.fm fact here.
    """
    ck = _cache_key("tracklisteners", artist, title)
    cached = await _read_cache(ck)
    if cached is not None:
        try:
            return int(cached[0]) if cached else 0
        except (TypeError, ValueError):
            return 0

    data = await _call({
        "method": "track.getInfo", "artist": artist, "track": title, "autocorrect": "0",
    })
    if data is None:
        return 0  # transport failure — do NOT cache it as "does not exist"
    track = data.get("track") or {}
    try:
        count = int(track.get("listeners") or 0)
    except (TypeError, ValueError):
        count = 0
    # Stored as a string rather than an empty list so that "no such pairing" (0)
    # — the single most common answer here, returned by every karaoke label — is
    # a real cached VALUE rather than an abstention. `_write_cache` now persists
    # empties too, but `[]` and `["0"]` mean different things on the read side.
    await _write_cache(ck, [str(count)])
    return count


async def nome_canonico_do_ato(artista: str) -> str | None:
    """Como a fonte ESCREVE este ato. `None` quando ela não o reconhece.

    ⚠️ OUTRA PERGUNTA QUE `canonical_artist`, e confundi-las custou uma
    medição: aquela responde "QUEM TOCA esta música?" e devolve `None` para um
    nome de artista — corretamente, porque um artista não é uma música.

    Esta responde "como se escreve este ARTISTA?", e o Last.fm já sabe:

        queen                 -> Queen
        legiao urbana         -> Legião Urbana
        chitaozinho e xororo  -> Chitãozinho & Xororó
        beatles               -> The Beatles

    Importa porque o texto CRU do usuário vira chave de índice: gravar sob
    "queen" e sob "Queen" cria dois atos onde há um — o defeito que `identity`
    existe para impedir.

    Cacheada como todo fato do Last.fm: o nome de um ato não muda.
    """
    artista = (artista or "").strip()
    if not artista:
        return None
    ck = _cache_key("nomedoato", artista)
    guardado = await _read_cache(ck)
    if guardado is not None:
        return (guardado[0] or None) if guardado else None

    dados = await _call({"method": "artist.getcorrection", "artist": artista})
    if dados is None:
        # ⚠️ SEM RESPOSTA NÃO SE GRAVA. Uma falha de transporte gravada como
        # "não existe" congelaria o nome errado pelos 7 dias do cache.
        return None
    correcao = ((dados.get("corrections") or {}).get("correction") or {})
    if not isinstance(correcao, dict):
        correcao = {}
    nome = ((correcao.get("artist") or {}).get("name") or "").strip()
    await _write_cache(ck, [nome] if nome else [])
    return nome or None


async def artist_top_tracks(artist: str, *, limit: int = 8) -> list[str]:
    """An artist's best-known songs, by real listening counts. Cached 7 days.

    The companion to `similar_seeds`: that answers "who else would they like",
    this answers "which of that artist's songs would a room actually sing".
    Ordering is Last.fm's play counts, which is exactly the "songs people sing
    together, not deep cuts" signal a party needs — and it is measured rather
    than guessed, which is the whole reason to ask a listening database instead
    of a language model.

    Empty on any failure, like everything else here: a suggestion rail degrades
    to fewer suggestions, never to an error.
    """
    artist = (artist or "").strip()
    if not artist:
        return []

    # ALWAYS FETCH THE FULL LIST, then slice for this caller — the same repair
    # `tag_top_artists` carries above, for the same reason, in the one place it
    # was never applied.
    #
    # The key deliberately does NOT carry `limit`, so one row serves every
    # caller. That only works if the row holds the WIDEST answer, and it did
    # not: it stored whatever the FIRST caller asked for. `party/for_you.py`
    # asks with `limit=6` and `limit=5`, so any artist that surfaced in a For
    # You rail cached five names for 7 days — and a genre station's fame
    # ranking, asking for twelve, silently got five.
    #
    # Measured: warming an artist at limit=5 and immediately asking for 15
    # returned 12, capped by the earlier narrow fetch rather than by Last.fm.
    #
    # Fetching `TOP_TRACKS_FETCH_LIMIT` regardless of the caller costs nothing
    # extra — it is one keyless Last.fm call either way — and makes the shared
    # row correct for the widest asker.
    # `v200` INVALIDA AS LINHAS RASAS, e sem isto a mudança de profundidade é
    # um no-op silencioso.
    #
    # A chave não carrega o `limit` — de propósito, para que uma linha sirva
    # todo mundo. A consequência é que uma linha gravada quando
    # `TOP_TRACKS_FETCH_LIMIT` era 30 continua devolvendo 30 para sempre, mesmo
    # a quem pede 200. Medido: `artist_top_tracks('Elvis Presley', limit=200)`
    # devolvia 30, e o filtro que decide "esta faixa é famosa?" seguia cortando
    # "My Way" (rank 76) como se ela não existisse.
    #
    # Versionar o método é o mesmo mecanismo que `station_pool._POOL_VERSION` e
    # `youtube_budget`'s `#v2` usam: as linhas antigas ficam inalcançáveis e
    # expiram no TTL que já têm.
    ck = _cache_key("toptracks-v200", artist)
    cached = await _read_cache(ck)
    if cached is not None:
        return cached[:limit]

    data = await _call({
        "method": "artist.getTopTracks", "artist": artist,
        "limit": str(TOP_TRACKS_FETCH_LIMIT), "autocorrect": "1",
    })
    tracks = ((data or {}).get("toptracks") or {}).get("track") or []
    if isinstance(tracks, dict):
        tracks = [tracks]
    names = [
        str(t.get("name") or "").strip()
        for t in tracks
        if isinstance(t, dict) and t.get("name")
    ]
    await _write_cache(ck, names)
    log.info("lastfm_top_tracks_ok", artist=artist[:40], count=len(names))
    return names[:limit]


async def has_cover_catalogue(artist: str) -> bool:
    """True when an artist's OWN catalogue advertises itself as covers.

    The structural tell that separates a karaoke label from a real artist, and
    the one signal here that does not depend on audience size — so it works on
    an obscure genuine artist, where every popularity threshold fails.
    """
    artist = (artist or "").strip()
    if not artist:
        return False

    ck = _cache_key("covercat", artist)
    cached = await _read_cache(ck)
    if cached is not None:
        return cached == ["1"]

    data = await _call({
        "method": "artist.getTopTracks", "artist": artist,
        "limit": "20", "autocorrect": "0",
    })
    tracks = ((data or {}).get("toptracks") or {}).get("track") or []
    if isinstance(tracks, dict):
        tracks = [tracks]
    names = [str(t.get("name") or "") for t in tracks]
    if not names:
        return False  # unknown, not innocent — the caller still checks pairing

    hits = sum(1 for n in names if _COVER_CATALOGUE_RX.search(n))
    verdict = (hits / len(names)) >= _COVER_CATALOGUE_FRACTION
    await _write_cache(ck, ["1" if verdict else "0"])
    if verdict:
        log.info("lastfm_cover_catalogue", artist=artist[:40], fraction=hits / len(names))
    return verdict


async def performs_track(artist: str, title: str) -> bool:
    """Does `artist` genuinely perform `title`?

    The question HARVEST needs, which is NOT the question `canonical_artist`
    answers. `canonical_artist` asks "who is most famous for this title?" — a
    global popularity contest that a channel-verification step must not run,
    because it rejects any artist whose audience does not scrobble. Measured:
    it abstains on Marília Mendonça, Ana Vilela, Caetano Veloso and Arijit
    Singh, and mis-attributes "Idol" to BTS over YOASOBI.

    It asks the LOCAL question — does this recording exist and is this a real
    catalogue — and deliberately asks NOTHING about popularity. Measured on 28
    holdout cases: **genuine 14/14, self-declaring impostors 10/10**, with
    classical (Yo-Yo Ma, 60 listeners), Bollywood (Shreya Ghoshal, 185) and
    Brazilian long-tail (Liniker) all passing, where every popularity threshold
    tested rejected them.

    WHAT THIS DOES NOT CATCH, ON PURPOSE
    ------------------------------------
    A real, well-scrobbled artist covering someone else's song — 2CELLOS doing
    "Thunderstruck", Postmodern Jukebox doing "Creep". Those are indisputably
    real recordings by real artists, so no *existence* check can reject them,
    and every popularity rule that does also rejects Bollywood and classical.

    That case is already solved one layer up, where it belongs: `_is_cover` and
    `canonical_artist` demote a cover at RANKING time, when the query is known.
    "Play Thunderstruck" must give AC/DC; "play the 2CELLOS Thunderstruck"
    must give 2CELLOS. A harvest-time gate cannot make that distinction because
    there is no query yet — so trying to make one gate do both jobs is what
    produced the biased thresholds this function replaced.
    """
    artist, title = (artist or "").strip(), (title or "").strip()
    if not artist or not title:
        return False

    if await has_cover_catalogue(artist):
        return False

    # Existence is the whole remaining test. A karaoke label's uploads are not
    # scrobbled under that label at all (Party Tyme, Sing King, EdKara,
    # Stingray, Ameritz and Karaoke Universe all return literally 0), while
    # every genuine recording checked returns a positive count — even at 60.
    return await track_listeners(artist, title) > 0


async def canonical_artist(title: str) -> str | None:
    """Who actually performs this song? `None` when we cannot tell.

    THE PROBLEM THIS SOLVES: a cover uploaded to the covering artist's OWN
    official channel is indistinguishable from the original by title or channel
    alone — "2CELLOS - Thunderstruck [OFFICIAL VIDEO]" on the 2CELLOS channel
    carries no cover marker anywhere, so the ranker scored it 1.500 against the
    real AC/DC upload's 1.356 and served a guzheng-style cello cover to anyone
    asking for Thunderstruck.

    Separating them needs a fact no string comparison contains: that AC/DC
    performs this song and 2CELLOS does not. Last.fm's listener counts carry it,
    and it is already a wired dependency with no daily cap (unlike YouTube).

    MusicBrainz was tried first and rejected — its search returns covers ABOVE
    originals ("Wonderwall" -> a barbershop group and a string quartet before
    Oasis), every result scores 100, release counts do not separate them, and it
    is rate-limited to 1 req/s.

    Cached 7 days like every other Last.fm answer: a song's performer does not
    change, and a miss only costs one keyless call.
    """
    title = (title or "").strip()
    if not title:
        return None

    ck = _attribution_key(title)
    cached = await _read_cache(ck)
    if cached is not None:
        return cached[0] if cached else None

    data = await _call({"method": "track.search", "track": title, "limit": "5"})
    matches = (((data or {}).get("results") or {}).get("trackmatches") or {}).get("track") or []
    if isinstance(matches, dict):  # Last.fm collapses a single result
        matches = [matches]

    # MERGE ONE ARTIST'S ROWS BEFORE RANKING. Last.fm returns the same performer
    # several times under different spellings, and the runner-up ratio below then
    # compares an artist against THEMSELVES and calls it "too close to tell".
    # Measured live, all three abstained on their own most famous recording:
    #
    #   sodade             Cesária Evora 70,192 vs Cesária Évora 45,000
    #   o leaozinho        Caetano Veloso 67,696 vs Caetano Veloso 60,925
    #   garota de ipanema  Antônio Carlos Jobim 166,615 vs Tom Jobim 110,522
    #
    # `identity.artist_key` is the project's one answer to "are these the same
    # artist?" — it accent-folds and strips channel branding — so the split is
    # closed with the existing key rather than a second notion of sameness.
    #
    # Each artist keeps their BEST single row rather than the sum of their rows.
    # Summing looks natural but breaks the ratio in the other direction: Adele's
    # duplicate rows for "hello" added up to clear the 1.5x gap over Lionel
    # Richie, so a title the file deliberately abstains on started answering.
    # Deduplicating must remove a false rival, never manufacture a stronger
    # champion — the ratio is only meaningful between comparable measurements.
    from hearqa_ai.home.discovery import identity

    merged: dict[str, tuple[str, int]] = {}
    for m in matches:
        name = (m.get("artist") or "").strip()
        if not name:
            continue
        try:
            listeners = int(m.get("listeners") or 0)
        except (TypeError, ValueError):
            listeners = 0
        key = identity.artist_key(name)
        if not key:
            continue
        label, best = merged.get(key, (name, -1))
        if listeners > best:
            label, best = name, listeners
        merged[key] = (label, best)

    ranked = list(merged.values())

    if not ranked:
        return await _model_fallback(title, ck)

    ranked.sort(key=lambda p: -p[1])
    top_name, top_listeners = ranked[0]
    runner = ranked[1][1] if len(ranked) > 1 else 0

    # Not popular enough to be a recognisable song, or too close to call.
    if top_listeners < _ATTRIBUTION_MIN_LISTENERS:
        # Before paying a model call, ask the STRUCTURAL question instead of the
        # popularity one: does this artist actually perform this track? The floor
        # exists to reject genre phrases ("pop hits" -> a band called Pop Hits),
        # and those fail this check because no such recording exists — while a
        # genuine long-tail song passes on existence alone.
        #
        # This is the same reasoning `performs_track` was built on, and the block
        # at :293-304 already records that this exact 50k floor was TESTED AND
        # REJECTED for rejecting Marília Mendonça (11,597). It stayed live on
        # this path, where it was also the single biggest driver of per-item
        # model calls — a tax paid by non-Anglophone catalogues only.
        #
        # Measured: "Infiel" (11,597) and "Trem-Bala" (48,031) both resolve here
        # for free, and "Trem-Bala" is additionally CORRECTED — the popularity
        # sort returned Filipe Ret for Ana Vilela's song.
        #
        # GENRE PHRASES ARE EXCLUDED BY ASKING LAST.FM'S TAG DATABASE, not by a
        # listener threshold. "sertanejo" has a real band with a track by that
        # name (Porcas Borboletas, 600 listeners), so existence alone would
        # resolve a genre word to an obscure act. A count cannot separate them:
        # Chitãozinho & Xororó's "Evidências" — a genuine classic — scores 1,709
        # on the same measure, BELOW the noise. Any threshold that rejects the
        # band also rejects the classic, which is the exact bias just removed.
        #
        # The tag database answers structurally instead. Measured, clean split:
        #   sertanejo / pop hits / 80s rock / rock / mpb  -> all return artists
        #   infiel / trem-bala / evidencias / du hast     -> all return nothing
        if await tag_top_artists(title, limit=1):
            log.info("lastfm_attribution_is_genre_tag", title=title[:40])
            await _write_cache(ck, [])
            return None

        if await performs_track(top_name, title):
            await _write_cache(ck, [top_name])
            log.info(
                "lastfm_canonical_artist_by_performance",
                title=title[:40], artist=top_name[:40], listeners=top_listeners,
            )
            await _seed_phrasings(top_name, title)
            return top_name
        return await _model_fallback(title, ck)
    if runner and top_listeners / runner < _ATTRIBUTION_MIN_RATIO:
        # Deliberately NO model fallback here. Two comparably-popular artists
        # both really do perform this title, so the honest answer is "cannot
        # tell" — and the model agrees, abstaining on exactly these ("hello",
        # "angel", "believe"). Asking would spend a call to be told what the
        # listener counts already said.
        await _write_cache(ck, [])
        return None

    await _write_cache(ck, [top_name])
    log.info("lastfm_canonical_artist", title=title[:40], artist=top_name[:40])
    # Same reason as the model path: cache the other phrasings too, or asking
    # "rammstein du hast" leaves plain "du hast" re-paying a full search.
    await _seed_phrasings(top_name, title)
    return top_name


async def _model_fallback(title: str, ck: str) -> str | None:
    """Last.fm could not say. Ask the model before giving up.

    Last.fm measures who SCROBBLES a track, not who recorded it, so it abstains
    hardest on non-Anglophone music — the catalogue this product exists to
    reach. Measured live: it returns nothing for "du hast", "raga jog",
    "rolling in the deep" and "tum hi ho", all of which the model answers
    correctly.

    The empty-list cache write happens either way, so a title that neither
    source can attribute still costs at most one model call, ever.

    That last sentence was FALSE for the life of this function until 2026-08-07:
    `_write_cache` opened with `if not seeds: return`, so the abstention write
    below was a no-op and every unattributable title re-paid a model call on
    every request. Measured before the fix: 0 of 8,737 cached rows held a
    negative result. It is true now, and `tests/home/
    test_attribution_before_the_model.py` mutation-tests it so it stays true.
    """
    from hearqa_ai.home.discovery.attribute import ModelUnavailable, guess_artist

    try:
        guessed = await guess_artist(title)
    except Exception as exc:
        # A PROVIDER FAILURE IS NOT AN ANSWER, and must never be cached as one.
        #
        # This used to fall through to the write below, storing `[]` — the same
        # value a genuine abstention stores — so a rate-limit, an expired key or
        # a denied account silently became a PERMANENT "this song has no
        # artist". Nothing retries a cached negative, so the row could never be
        # attributed again, on any surface, forever.
        #
        # Seen at scale: an attribution sweep run against an account where
        # Bedrock was denied wrote ~100 of these in a few minutes. Returning
        # early leaves the key absent, so the next caller simply asks again.
        # CAUGHT BROADLY ON PURPOSE. `guess_artist` signals an outage with
        # `ModelUnavailable`, but this sits on the SEARCH path, and any escaping
        # exception — a bug, a monkeypatched double, a new error type — would
        # cost the user their search rather than just the artist name.
        # `test_a_dead_model_leaves_todays_behaviour` pins that, and caught this
        # exact regression when the catch was narrowed to `ModelUnavailable`.
        #
        # The FIX is not the catch, it is the `return`: leaving the cache key
        # absent so the next caller asks again.
        _ = ModelUnavailable
        log.warning("lastfm_model_fallback_failed", title=title[:40], error=str(exc))
        return None

    await _write_cache(ck, [guessed] if guessed else [])
    if guessed:
        log.info("lastfm_canonical_artist_by_model", title=title[:40], artist=guessed[:40])
        await _seed_phrasings(guessed, title)
    return guessed


async def _seed_phrasings(artist: str, queried: str) -> None:
    """Cache the OTHER ways to ask for the song we just attributed.

    `canonical_artist` caches under the exact string it was asked about, so
    attributing "rammstein du hast" leaves "du hast", "du hast rammstein" and
    "du hast by rammstein" all still unattributed — each re-paying 100 units for
    a track already in the index. Measured in production immediately after
    deploy: the track row was written, and only 1 of 6 real phrasings hit it.

    `remember_attribution` already writes every phrasing, but only the HARVEST
    path called it. Calling it here means a song learned through SEARCH is as
    reachable as one learned through harvest.

    Needs the bare title, which is the query minus the artist — and only when
    the artist is genuinely a prefix/suffix, so nothing is invented for a query
    that never named them.

    Best-effort: a failed seed costs a re-paid search later, never this one.
    """
    try:
        bare = strip_artist(queried, artist).strip()
        # `strip_artist` returns the text unchanged when the artist is absent.
        # Seeding then would key "du hast" as though the user had named the
        # band, which is already what `ck` covers — so there is nothing to add.
        if not bare or identity.normalise(bare) == identity.normalise(queried):
            return
        await remember_attribution(artist, bare)
    except Exception as exc:  # seeding is an optimisation, never a requirement
        log.debug("lastfm_seed_phrasings_failed", error=str(exc))


async def cached_canonical_artist(title: str) -> str | None:
    """The stored attribution for a song, WITHOUT calling Last.fm.

    Read-only counterpart to `canonical_artist`, for callers on a zero-cost
    path — a resolution-index hit answers without touching any provider, and
    adding a network round-trip there to catch a rare bad row would trade the
    common case for the uncommon one.

    `None` means "not attributed yet", never "no artist".
    """
    title = (title or "").strip()
    if not title:
        return None
    cached = await _read_cache(_attribution_key(title))
    return cached[0] if cached else None


async def remember_attribution(artist: str, title: str) -> None:
    """Record who performs a song, without asking Last.fm.

    WHY THIS EXISTS: harvesting a channel produces `(artist, title)` pairs that
    have ALREADY passed `performs_track` — we know the answer. But the search
    READ path builds its track keys from `cached_canonical_artist`, which is
    cache-only by design (it sits on the zero-cost index-hit path). So without
    this, a harvested row was written under `marilia mendonca|cuida bem dela`
    and the search never generated that key to look it up — measured: every
    harvested track still paid a full 100-unit search.

    Best-effort: a failed write just means the next search re-pays quota, so it
    must never propagate into the harvest.

    STORED UNDER TWO KEYS, and the second one is not redundant. The read path
    (`cached_canonical_artist`) hashes the WHOLE user utterance, so naming the
    artist changes the key: with only the bare title stored, "shallow" hit a
    harvested row for free while "lady gaga shallow" — the more specific, more
    confident phrasing — missed and paid a full 100-unit search. Measured on
    live data: of the four phrasings tested against real harvested rows, the
    two that named the artist both missed.

    `_track_keys_for` does have `_strip_artist` for exactly this, but it can
    only strip an artist it ALREADY knows, and knowing the artist is what this
    lookup is for. Writing both forms breaks that circularity at the only point
    where both halves are known for certain.

    THE OTHER ORDERING AND ITS CONNECTORS. Users also say the title first:
    "shallow lady gaga", "shallow by lady gaga", "sozinho de caetano veloso".
    Those cannot be recovered on the read side, because `_strip_artist` needs
    the artist that this very lookup exists to supply — so they are written
    here too, where both halves are certain. "by"/"de" are the two connectors
    that actually appear in this position across the languages the product
    ships in; the trailing-connector cleanup in `_strip_artist` is what makes
    the stored form land on the same key.

    Deliberately only these: bare title and "<artist> <title>". Free-form
    phrasings ("toca X da Y") are handled upstream by `_readings_for` verb
    stripping, and enumerating them here would be guessing at grammar.
    """
    artist, title = (artist or "").strip(), (title or "").strip()
    if not artist or not title:
        return

    # THE BARE TITLE IS SHARED PROPERTY; THE OTHER FORMS ARE NOT.
    #
    # "<artist> <title>" names its own artist, so two performers of one song
    # write two different keys and neither can take the other's. The bare title
    # has no such protection: whoever harvests last owns it for 7 days.
    #
    # MEASURED ON PRODUCTION, 2026-08-18. A channel called "FAKE MUSIC - Topic"
    # uploaded "Back in Black (Soul)". Its `clean_title` is `back in black`,
    # whose attribution key is byte-identical to AC/DC's, so the cache held
    # `back in black -> Fake Music` and the search served the wrong recording
    # with AC/DC's own row sitting in the index beside it. Last.fm ranks AC/DC
    # at 2,191,664 listeners; "Fake Music" is not in the top 6.
    #
    # A harvest write is a WEAK fact — one channel uploaded one file — while
    # `canonical_artist` is a ranked answer over listener counts. So the weak
    # write may create a bare-title attribution, but it must not overrule a
    # decisively-ranked one.
    #
    # NOT A NEW THRESHOLD. `_claims_bare_title` reuses `_ATTRIBUTION_MIN_RATIO`,
    # already calibrated here on real cases (1.6x Adele/Lionel Richie up to 82x
    # Radiohead/Creep). Sampled 17 harvested titles that had a live attribution:
    # 3 disagreed with the ranked answer, and the gaps say which is which —
    # back in black 184x, In Bloom 10x, zombie 9.5x are thefts; "Pessoa" (7x,
    # genuinely ambiguous) and "Nena" (every rival row is the same artist) are
    # not. A ratio test separates them; a blanket refetch does not.
    bare = _attribution_key(title)
    keys = {
        _attribution_key(f"{artist} {title}"),
        _attribution_key(f"{title} {artist}"),
        _attribution_key(f"{title} by {artist}"),
        _attribution_key(f"{title} de {artist}"),
    }
    if await _may_claim_bare_title(artist, title):
        keys.add(bare)

    for key in keys:
        try:
            await _write_cache(key, [artist])
        except Exception as exc:  # a cache write must never fail a harvest
            log.debug("lastfm_remember_attribution_failed", error=str(exc))


def _same_act(a: str, b: str) -> bool:
    """Are these two credits the same performing act?

    `identity.artist_key` folds accents and channel branding, which settles
    "AC/DC" / "AC-DC" / "AC DC". It does NOT settle the other shape this
    question keeps arriving in: one credit NAMING the other.

        Prince & The Revolution   vs  Prince
        Sergio Mendes ft. Gracinha vs Sérgio Mendes

    Found while sweeping the live cache: "Purple Rain" was flagged as stolen
    from Prince by "Prince & The Revolution", which is the same man's band. A
    strict key comparison would have deleted a perfectly good attribution.

    So a credit that CONTAINS the other as a whole word-run counts as the same
    act. Word-run, not substring — "AC" must not swallow "AC/DC", and a bare
    substring test would make every short name match half the catalogue.

    Deliberately not a general alias table: featured artists, backing bands and
    "&" pairings are open-ended, and this only has to be right about the case
    that matters — never call the same artist a thief.
    """
    ka, kb = identity.artist_key(a), identity.artist_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    short, long_ = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
    return f" {short} " in f" {long_} "


async def _ranked_performer(title: str) -> tuple[str | None, list[dict]]:
    """`(vencedor, resultados_crus)` — quem os ouvintes dizem que toca isto.

    Devolve TAMBÉM os resultados crus porque o chamador precisa de duas
    perguntas diferentes sobre a mesma resposta — "quem é o dono" e "este
    artista aparece na lista?" — e pagar duas chamadas para isso seria
    desperdício.

    CACHE-FREE.

    The ranking half of `canonical_artist`, without its cache read and without
    its model fallback. Exists because the cache is the thing being protected:
    a guard that consults the cached answer to decide whether the cached answer
    can be overwritten is circular, and measurably so (0 of 8, inverted).

    `None` means "no decisive winner" — nobody popular enough, or two artists
    too close to separate. Both are cases where there is no ranked answer worth
    protecting, so the caller may proceed.

    Deliberately NOT the model fallback: that exists to ATTRIBUTE a song nobody
    can rank, and this question is only "does a clearly bigger performer own
    this title", which a model guess cannot settle.
    """
    data = await _call({"method": "track.search", "track": title, "limit": "5"})
    matches = (((data or {}).get("results") or {}).get("trackmatches") or {}).get("track") or []
    if isinstance(matches, dict):  # Last.fm collapses a single result
        matches = [matches]

    # Same variant merge as `canonical_artist`: Last.fm lists one performer
    # under several spellings ("AC/DC", "AC DC", "AC-DC"), and comparing an
    # artist against themselves reads as "too close to tell".
    merged: dict[str, tuple[str, int]] = {}
    for m in matches:
        name = (m.get("artist") or "").strip()
        if not name:
            continue
        try:
            listeners = int(m.get("listeners") or 0)
        except (TypeError, ValueError):
            listeners = 0
        key = identity.artist_key(name)
        if not key:
            continue
        label, best = merged.get(key, (name, -1))
        if listeners > best:
            label, best = name, listeners
        merged[key] = (label, best)

    ranked = sorted(merged.values(), key=lambda p: -p[1])
    if not ranked:
        return None, matches
    top_name, top_listeners = ranked[0]
    if top_listeners < _ATTRIBUTION_MIN_LISTENERS:
        return None, matches
    runner = ranked[1][1] if len(ranked) > 1 else 0
    if runner and top_listeners / runner < _ATTRIBUTION_MIN_RATIO:
        return None, matches
    return top_name, matches


def _owns_the_title(matches: list[dict], artist: str) -> bool:
    """Is `artist` the act Last.fm puts FIRST for this title?

    POSITION, NOT POPULARITY, AND NOT MERE PRESENCE. Last.fm orders results by
    relevance to the title, and that one field separates three cases no
    listener count can. Measured live while sweeping the index:

        pos0    12,663   pos1   952,781    the small act owns the title
        pos0 2,554,072   pos2   267,500    the smaller act is a cover
        pos0 1,762,333   pos2    50,912    same shape again

    Sorting by listeners calls the big name the performer of the small act's
    song, and deleting on that basis destroys correct attributions. Testing
    mere presence fails the other way: a cover artist genuinely IS listed, so
    nothing is ever a theft and the poisoned rows survive.

    First position answers both. A title belongs to whoever Last.fm considers
    its primary performer; anyone else claiming the BARE title is claiming
    somebody else's song, whether they cover it or merely collide with it.

    Folded through `_same_act`, so an act listed under a variant of its own
    name still owns its title.
    """
    for m in matches:
        name = (m.get("artist") or "").strip()
        if not name:
            continue  # a row with no artist does not define first position
        return _same_act(name, artist)
    return False


def _matches_the_title(matches: list[dict], title: str) -> bool:
    """Did Last.fm actually match the TITLE, or just the artist's name?

    `track.search` matches either field, so a title that happens to be an
    artist's name returns that artist's whole catalogue with an unrelated song
    in first position. Measured on the live sweep, in three different shapes:

        searching a title that is also a band name -> pos0 is that band
        performing a COMPLETELY DIFFERENT song

    Reading first position there attributes the wrong song's performer, and the
    sweep would then delete a correct row for "disagreeing". The ownership
    question is only meaningful when the results are about this title at all.

    Compared through `identity.clean_title` so the two sides fold the same way
    — the same normalisation `song_key` applies, so accents and decoration
    cannot split a genuine match.
    """
    want = identity.clean_title(title or "", artist="")
    if not want:
        return False
    # THE FIRST ROW, not "anywhere in the list". The rule this gate protects is
    # about POSITION, so it is only meaningful when position 0 is about this
    # title. Measured: searching a title that is also an artist's name returns
    # that artist's catalogue with an unrelated song first and a genuine match
    # further down — "the title appears somewhere" was true there, and the
    # ownership test then read the wrong song's performer anyway.
    for m in matches:
        got = identity.clean_title(str(m.get("name") or ""), artist="")
        if not got:
            continue
        return got == want
    return False


async def _may_claim_bare_title(artist: str, title: str) -> bool:
    """May a harvest write `<title> -> artist` for the BARE title?

    Yes unless somebody decisively more famous performs that title. "Decisively"
    is `_ATTRIBUTION_MIN_RATIO`, the same gap `canonical_artist` requires before
    it will name a performer at all — below it that function abstains, so below
    it there is no ranked answer to protect.

    COSTS NOTHING IN THE COMMON CASE. `canonical_artist` reads its own cache
    first, and a harvest of one channel repeats the same titles the search path
    has usually already attributed. A cold title costs one Last.fm call, which
    has no daily cap (unlike YouTube's 100 searches for the whole product).

    FAILS OPEN, like every other network call on the harvest path. If Last.fm
    cannot be reached we allow the write: the old behaviour, which is wrong only
    for songs a more famous artist also performs, beats losing the attribution
    entirely and re-paying a 100-unit search for every harvested track.
    """
    # ASKS THE RANKING, NEVER `canonical_artist`. That function reads this very
    # cache first and returns the stored answer — so consulting it here would
    # ask the poisoned row whether it is poisoned, and answer yes. Measured:
    # the first version of this guard scored 0 of 8, inverted on every case,
    # with the log showing `ranked='Fake Music'` for a title whose ranked
    # answer is AC/DC by 184x.
    try:
        ranked, matches = await _ranked_performer(title)
    except Exception as exc:  # noqa: BLE001 - a harvest must never break here
        log.debug("lastfm_bare_title_check_failed", error=str(exc))
        return True

    # Nobody ranked decisively, or the ranked answer IS this artist.
    if not ranked:
        return True
    if _same_act(ranked, artist):
        return True
    # A RESPOSTA PRECISA SER SOBRE ESTE TÍTULO. `track.search` casa por título
    # OU por nome de artista, então um título que também é nome de banda volta
    # com uma música diferente em primeiro lugar — e ler a posição ali julgaria
    # o dono da música errada.
    if not _matches_the_title(matches, title):
        return True

    # DONO PELA POSIÇÃO. O `ranked` acima ordena por ouvintes, o que erra nos
    # dois sentidos: chama um artista popular de dono da música de um pequeno,
    # e não distingue um cover de uma colisão de títulos. A primeira posição do
    # Last.fm é relevância ao título e responde as duas coisas.
    if _owns_the_title(matches, artist):
        return True

    log.info(
        "lastfm_bare_title_kept",
        title=title[:40], ranked=ranked[:30], harvested=artist[:30],
    )
    return False
