"""DynamoDB cache for Home-mode discovery results.

Why this exists: the discovery fan-out (``find_all``) hits the YouTube Data API
(~100 quota units per ``search``), which is a 10k/day pool SHARED across ALL
users. Without a cache, every "play <popular title>" — the same handful of songs
and films, asked over and over by different users — re-spends quota. That's the
same exhaustion that emptied the Live rails.

Caching the (winner, candidates) of a fan-out keyed by the *normalised query*
makes repeat/popular requests cost **zero** YouTube quota: the second person to
ask for "lofi hip hop" is served from DynamoDB. The fan-out is deterministic for
a given (query, kind, country) and not user-scoped, so the cache is safe to
share across users. `find_all` still refuses to cache a signed-in `live_tv`
lookup — a leftover from when that branch read the caller's own video sources;
see the note at its `cacheable` line.

Schema (single-table, shares the HearQA table):
    PK = HOME#SEARCH   SK = <sha256(query|kind|country)>
        → { resultJson, expiresAt, ttlSeconds, query }

Stored as a JSON STRING (``resultJson``) so we sidestep the float→Decimal trap
(MediaEnvelope carries ``durationSeconds: float | None``) and round-trip exactly.
DynamoDB TTL (``ttlSeconds``) eventually evicts stale rows, but eviction is lazy
(up to ~48 h), so reads also honour our own ``expiresAt`` for correctness.
"""

from __future__ import annotations

import hashlib
import json
import time

from hearqa_ai.home.schemas import MediaEnvelope, MediaKind
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

_PK = "HOME#SEARCH"
TTL_SECONDS = 3600  # 1 h — popular queries stay hot; results are stable enough.

#: Validade de uma ABSTENÇÃO (`winner is None`). Cinco minutos, e a assimetria
#: com `TTL_SECONDS` é deliberada: uma abstenção é uma NÃO-resposta, e mantê-la
#: por uma hora torna a música inalcançável nesse período — a próxima tentativa
#: nem chega a buscar. Cinco minutos ainda absorvem uma rajada de pedidos
#: iguais (que é o que o cache existe para pagar) e deixam a próxima varredura,
#: seis horas depois, tentar de novo com o mundo possivelmente diferente.
_ABSTENTION_TTL_SECONDS = 300
# Bump when the RANKER changes so stale-ranked cache rows don't serve old picks
# for up to an hour after a deploy (the key includes this, so old rows are simply
# never read again and expire on their own TTL).
#
# This includes changes to WHAT WE SEARCH FOR, not just how results are ordered.
# r5 covers three: the relevance floor (some winners are now withheld), verb
# stripping (a Portuguese command now searches the entity rather than the whole
# utterance), and readings-based resolution. Missing this bump on the deploy
# meant "toca pink floyd" kept serving a pre-fix row full of podcasts — the
# query had been cached under the old behaviour, and a cache hit short-circuits
# every one of those changes.
# r7: rips and parodies rank last alongside covers.
#
# BUMP THIS ON EVERY RANKING CHANGE. It has been missed three times in one
# day, and each time the fix looked broken in testing while the cache
# quietly served the old pick — hours lost debugging working code. If you
# touched _score_envelope, _rank, or anything they call, bump it.
# r15: wrong-performer penalty — a cover on the covering artist's own official
# channel is now demoted using Last.fm attribution. Ranked results cached under
# r14 still carry the old order (they served a cello cover for "thunderstruck"),
# so they must never be read again.
#
# NOTE: `test_rank_fingerprint.py` did NOT catch this one, and that is a real
# limitation worth knowing — the fingerprint replays the stored corpus, and the
# corpus rows carry no `canonicalArtist`, so the new signal is invisible to it.
# A ranking change that depends on data the corpus does not hold still needs
# this bump by hand.
# r21: the duration tie-break now needs an AUDIBLE gap (>=5s from consensus)
# before it reorders a winner. Below that the distance is upload noise and the
# swap cost a better row — measured on 4,527 catalogue songs, it displaced
# `CartolaVEVO` (the artist's own channel) over 5 seconds. Sweeping the floor:
# 5s keeps all 77 justified swaps and removes 14 of 15 churn swaps.
#
# ANOTHER ONE THE FINGERPRINT CANNOT SEE, exactly as the r15 note warns. The
# corpus is live SEARCH pools, where real scores differ and almost nothing
# ties — measured, 0 of 242 corpus winners change. The churn lives in stored
# SONG rows, whose candidates genuinely tie. Verified by hand instead: 92
# winner changes -> 78, with the 77 justified ones intact.
# r22 — `_classify_version` reads the SAME conventions in other languages.
# Measured over 6,801 stored candidates: English-only matching found 318
# official videos and missed 211 that say "Clipe Oficial" / "Video Oficial" /
# "M/V" just as plainly. +184 official_video, +27 correctly demoted to
# lyric_video, 0 lost. The fingerprint moves 6 of 242 corpus queries and only
# ONE winner: "Marília Mendonça" now leads with her "Vídeo Oficial" upload over
# an unlabelled one, which is the fix working.
# r23 — `videoSyndicated=true` is gone from the YouTube search request. It was
# removing embeddable official/VEVO videos for nothing (measured: it alone hides
# TotoVEVO's "Africa", michaeljacksonVEVO's "Billie Jean" and Anitta's own
# official videos, and 6 of 6 such drops report embeddable:true). Every cached
# fan-out was ranked over a pool that could not contain them, so the rows must
# be re-asked rather than served for another hour.
# r24 — the version classifier accepts a qualifier between "official" and
# "video" ("Official HD Video" etc). TotoVEVO's own clip was scoring `unknown`
# and losing to an unofficial re-upload titled "(Official Video)"; measured, the
# ranker now puts TotoVEVO first (0.770) instead of second (0.588).
# r25 — German official-video compounds are recognised ("Offizielles HD
# Musikvideo"). Nena's own upload of "99 Luftballons" was scoring `unknown`, so
# a BANKED row served a radio-show clip for that query; the row already held her
# video and only the classifier could not read it. Cached rows must re-rank.
# r26 — "X - 2015 Remaster" dobra para a mesma música que "X". A palavra
# "remaster" já era removida e o ANO ficava órfão ("fear of the dark 2015"),
# então a forma com TRAÇO não casava com o título nu, enquanto a forma entre
# PARÊNTESES casava — meia regra funcionando escondia a outra metade. Uma de
# 242 queries do corpus muda, e é a pretendida: "Queen 2024" para de OFERECER
# o remaster de 2024 como alternativa ao vencedor, porque agora se sabe que é
# a mesma música. Linhas em cache precisam re-ranquear.
_RANK_VERSION = "r26"


def _cache_key(
    query: str,
    hinted_kind: MediaKind | None,
    country: str | None,
    lang: str | None = None,
    published_within_days: int | None = None,
) -> str:
    """Stable key for a fan-out request. Normalises the query (case/whitespace)
    so trivial variations share a cache row. ``lang`` (relevanceLanguage hint)
    is part of the key so a pt-biased and an en-biased search of the same word
    don't cross-contaminate the SHARED cache.

    ``published_within_days`` is in the key for the same reason and it is NOT
    optional-in-spirit: a recency-filtered fan-out returns a deliberately
    narrower result set (last 90 days, ranked by views). Leaving it out would
    let a discover-station row be served to an ordinary search of the same
    words — the user asks for "sertanejo" and silently gets only what was
    uploaded this quarter. The reverse is worse: a discover station reading an
    unfiltered row would show the recency parameter having no effect at all,
    which looks like a broken feature rather than a cache collision.
    """
    norm = " ".join(query.lower().split())
    recency = f"|p{published_within_days}" if published_within_days else ""
    blob = (
        f"{norm}|{hinted_kind or ''}|{(country or '').lower()}"
        f"|{(lang or '').lower()}|{_RANK_VERSION}{recency}"
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


async def read_cached(
    query: str,
    hinted_kind: MediaKind | None,
    country: str | None,
    lang: str | None = None,
    published_within_days: int | None = None,
) -> tuple[MediaEnvelope | None, list[MediaEnvelope]] | None:
    """Return the cached (winner, candidates), or None on miss/expiry/error.

    Never raises — a storage hiccup degrades to a cache miss (the caller does
    the live fan-out)."""
    sk = _cache_key(query, hinted_kind, country, lang, published_within_days)
    try:
        row = await get_item(_PK, sk)
    except Exception as exc:  # storage hiccup must not break discovery
        log.warning("home_search_cache_read_failed", error=str(exc))
        return None
    if not row:
        return None
    if float(row.get("expiresAt") or 0) < time.time():
        return None  # logically expired even if DDB hasn't evicted it yet
    try:
        payload = json.loads(row.get("resultJson") or "")
        winner_d = payload.get("winner")
        winner = MediaEnvelope.model_validate(winner_d) if winner_d else None
        candidates = [MediaEnvelope.model_validate(c) for c in payload.get("candidates") or []]
        return winner, candidates
    except (ValueError, TypeError) as exc:
        log.warning("home_search_cache_decode_failed", error=str(exc))
        return None


async def write_cached(
    query: str,
    hinted_kind: MediaKind | None,
    country: str | None,
    winner: MediaEnvelope | None,
    candidates: list[MediaEnvelope],
    lang: str | None = None,
    published_within_days: int | None = None,
) -> None:
    """Persist a fan-out result. Non-fatal — a write failure just means the next
    identical query pays the quota again."""
    # Don't cache an empty result — a transient all-provider blip (e.g. quota
    # trip) shouldn't pin "nothing found" for an hour.
    if winner is None and not candidates:
        return

    # UMA ABSTENÇÃO VALE MUITO MENOS TEMPO QUE UMA RESPOSTA.
    #
    # Uma abstenção é legítima e vale guardar: ela pagou a mesma busca e evita
    # que o próximo pedido igual pague de novo. Mas ela é uma NÃO-RESPOSTA, e
    # tratá-la como um resultado por uma hora inteira tem um custo que a
    # resposta não tem — enquanto ela viver, aquela música é inalcançável e
    # nem uma nova tentativa chega a buscar.
    #
    # Medido na tabela real: 237 de 401 linhas eram abstenções, e entre elas
    # "john lennon Woman" — música que existe, artista que existe, com 3
    # alternativas guardadas. A varredura de catálogo pedia exatamente esses
    # pares, recebia o "não" instantâneo e bancava zero: `searched=15,
    # banked=0`.
    #
    # POR QUE TEMPO E NÃO UM CLASSIFICADOR: a distinção que importaria é
    # "pedido específico" vs "pedido aberto", e nenhum sinal existente a faz —
    # medido, `looks_open_ended` e `is_station_seed` dizem ambos NÃO para
    # "Coldplay greatest hits" e para "john lennon Woman". Inventar um terceiro
    # classificador para o caminho quente seria adivinhar; encurtar a validade
    # acerta os dois casos sem precisar distingui-los.
    ttl = _ABSTENTION_TTL_SECONDS if winner is None else TTL_SECONDS
    sk = _cache_key(query, hinted_kind, country, lang, published_within_days)
    now = int(time.time())
    payload = {
        "winner": winner.model_dump() if winner else None,
        "candidates": [c.model_dump() for c in candidates],
    }
    try:
        await put_item(
            _PK,
            sk,
            {
                "resultJson": json.dumps(payload, ensure_ascii=False),
                "expiresAt": now + ttl,
                "ttl": now + ttl,  # native DynamoDB TTL attribute
                "query": query[:120],
            },
        )
    except Exception as exc:
        log.warning("home_search_cache_write_failed", error=str(exc))

__all__ = ["TTL_SECONDS", "read_cached", "write_cached"]
