"""Discovery rails for the user's OWNED library — powers the TV's adaptive Home
and the Movies/Series sections.

Built entirely from the owned-catalog index (one query) plus ONE batched read of
the global TITLE# rows for the most-recent slice (for posters + genre grouping),
so composing the Home costs two reads regardless of library size. Continue-watching
is NOT here — that's composed client-side from the TV's local resume store.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time

from hearqa_ai.enrichment import catalog_store, library_categories, store
from hearqa_ai.enrichment.cinematic_profile import CINE_VERSION, CineProfile
from hearqa_ai.logging_config import get_logger
from hearqa_ai.prefs.store import get_content_prefs

log = get_logger(__name__)

_RAIL_CAP = 30          # items per rail
_CATEGORY_SLICE = 600   # representative sample for category building (was 300). Bigger =
                        # broader, more library-wide categories; affordable because the
                        # assembled rails are CACHED (build_rails, stale-while-revalidate), so
                        # the scan is paid once per key then refreshed in the background.
_MAX_GENRE_RAILS = 3
_MAX_CATEGORY_RAILS = 4  # fewer, distinct AI rows (was 5 + noisy overlapping mood rows)
_MAX_DECADE_RAILS = 1
_MIN_RAIL_ITEMS = 4
_TOP_RATED_FLOOR = 7.0  # ★ threshold for the top-rated rail
_BAYES_M = 200.0        # prior vote count — pulls low-vote titles toward the global mean
_BAYES_C = 6.5          # prior mean rating (TMDB global ≈ 6.5)
_LEAD_DEDUPE_DEPTH = 6  # how far down a rail we'll look for a not-yet-featured lead
_MAX_RAILS_PER_TITLE = 2  # a single title shows in at most this many category/genre rails


def _representative_slice(owned: list[dict], n: int) -> list[dict]:
    """A stable, UNIFORM sample of the library for building categories — NOT the newest-N.

    `added_at` is unreliable as recency: a bulk import (or any re-index) stamps thousands of
    titles within minutes, so `owned[:n]` becomes an arbitrary alphabetical clump (e.g. all
    "C" titles) → categories built from one slice of the alphabet, the same few titles filling
    every rail, and everything else invisible. Sampling by a stable hash of the tmdb id spreads
    the slice EVENLY across the whole library (every letter, era, genre, both kinds) at zero
    extra cost — deterministic, so the Home doesn't reshuffle each load. Small libraries
    (≤ n) are unaffected (the whole library IS the slice)."""
    if len(owned) <= n:
        return owned
    return sorted(owned, key=lambda o: hashlib.md5(str(o["tmdb_id"]).encode()).hexdigest())[:n]


def _num(value: object) -> float | None:
    try:
        return float(value) if value else None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _quality(rating: float | None, votes: int, popularity: float | None) -> float:
    """A 'how good + how known' score for ranking rail items best-first. Bayesian weighted
    TMDB rating — shrinkage applies ALWAYS (a ★10.0 with 0 votes shrinks to the ~6.5 prior,
    so an obscure no-vote title can't top a well-voted 8.x) — plus a log-damped, capped
    popularity nudge. Unrated → a below-prior floor. Ties keep recency via the stable sort."""
    if rating is None:
        return _BAYES_C - 1.0 + min(0.5, math.log10(1.0 + (popularity or 0.0)) * 0.12)
    v = max(0, votes)
    wr = (v / (v + _BAYES_M)) * rating + (_BAYES_M / (v + _BAYES_M)) * _BAYES_C
    return wr + min(0.5, math.log10(1.0 + (popularity or 0.0)) * 0.12)


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter) if (a or b) else 0.0
_CURATE_TTL = 7 * 86400       # re-curate categories at most weekly (a stable library)
_CURATE_MIN_INTERVAL = 3600   # never re-curate more than hourly (avoid churn while a fresh
                              # library is still enriching + its tag signature drifts)


async def _curated_categories(user_id: str, locale: str, tag_counts: dict[str, int]) -> list[dict]:
    """The user's AI-curated categories `[{label, tags}]` for `locale` — cached per user +
    locale, re-curated only when the library's tag SIGNATURE shifts (throttled). Best-effort:
    a stale set is reused if a fresh curation fails; [] means no AI categories this load."""
    sig = library_categories.tag_signature(tag_counts)
    if not sig:
        return []
    try:
        cached = await catalog_store.get_lib_categories(user_id, locale)
    except Exception:
        cached = None
    now = int(time.time())
    if cached and int(cached.get("ver") or 0) == library_categories.CATEGORY_SCHEMA_VERSION:
        age = now - int(cached.get("at") or 0)
        if age < _CURATE_MIN_INTERVAL or (str(cached.get("sig") or "") == sig and age < _CURATE_TTL):
            try:
                return json.loads(cached.get("data") or "[]")
            except (json.JSONDecodeError, TypeError):
                return []
    cats = await library_categories.curate(tag_counts, locale)
    if cats:
        try:
            await catalog_store.put_lib_categories(user_id, locale, {
                "sig": sig, "ver": library_categories.CATEGORY_SCHEMA_VERSION,
                "at": now, "data": json.dumps(cats, ensure_ascii=False),
            })
        except Exception:
            pass
        return cats
    if cached:  # curation failed but we have a prior set → keep showing it
        try:
            return json.loads(cached.get("data") or "[]")
        except (json.JSONDecodeError, TypeError):
            return []
    return []


def _rating(value: str | None) -> float | None:
    """Flat "8.2" string → float, or None for an unrated/missing facet."""
    try:
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def _decade(year: object) -> int | None:
    """Decade (e.g. 1980) of a 4-digit year, or None."""
    s = str(year or "")[:4]
    return (int(s) // 10) * 10 if s.isdigit() else None


def _card(owned: dict, *, title: str | None = None, year: str | None = None,
          poster: str | None = None, rating: float | None = None,
          age_rating: str | None = None) -> dict:
    """A poster card carrying the play handle (tap → play the user's own copy),
    plus the ★ rating + age badge the Home/Movies/Series cards show."""
    return {
        "tmdb_id": owned["tmdb_id"],
        "media_type": owned["media_type"],
        "title": title or owned["name"],
        "year": year,
        "poster": poster or owned["icon"],
        "rating": rating,
        "age_rating": age_rating,
        "kind": owned["kind"],
        "source_id": owned["source_id"],
        "play_id": owned["play_id"],
        "ext": owned["ext"],
    }


_RAILS_CACHE_TTL = 900  # 15 min — serve the pre-assembled rails, recompute at most this often


async def build_rails(user_id: str, locale: str = "en", kind: str | None = None,
                      include_adult: bool = True) -> list[dict]:
    """Cached front door for the discovery rails — this is the CATEGORY INDEX in practice.

    The expensive part (scan a large, representative slice of the library → curate + assemble
    ~13 rails) is done ONCE and its OUTPUT cached per `locale:kind:adult`. Serving then reads
    ONE small row, so the Home/Movies/Series stay fast even as the library grows into the tens
    of thousands, AND the compute can afford a MUCH larger slice (near-library-wide categories)
    without slowing every load. Best-effort: a cache miss/expiry recomputes; a cache error just
    falls through to a fresh compute. Recompute cadence is the TTL (recency is a touch soft;
    the underlying library is quasi-static)."""
    key = f"{locale}:{kind or 'all'}:{1 if include_adult else 0}"
    cached = None
    try:
        cached = await catalog_store.get_cached_rails(user_id, key)
    except Exception:
        cached = None
    if cached and cached.get("data"):
        # STALE-WHILE-REVALIDATE: devolve o cache IMEDIATAMENTE e, se estiver
        # vencido, recomputa antes de responder — LIMITADO no tempo.
        #
        # ⚠️ ISTO ERA UM `create_task` E NUNCA RODOU UMA VEZ. O serviço roda
        # atrás do AWS Lambda Web Adapter, que CONGELA o ambiente assim que a
        # resposta é liberada; uma tarefa solta na última instrução do handler
        # é suspensa e perdida. `tests/shared/test_deferred_work.py` já
        # registra quatro casos idênticos — este era o quinto, e o único ainda
        # vivo.
        #
        # Verificado em produção, e a evidência é inequívoca: as 6 linhas de
        # rails tinham 16, 26, 37, 39, 41 e 44 DIAS contra um TTL de 15 min.
        # TODAS permanentemente vencidas, ou seja, todo carregamento entrava
        # neste ramo e o `at` nunca avançava. Nada logava a diferença, e o
        # comentário anterior afirmava "so the NEXT load is fresh" — que era
        # falso desde sempre.
        #
        # ⚠️ E UM `wait_for` AQUI SERIA PIOR QUE O DEFEITO. `_refresh_rails`
        # grava o cache SÓ NO FIM, então um prazo menor que os 7,5 s descarta o
        # trabalho inteiro: toda requisição pagaria o prazo, nada seria escrito,
        # e o `at` continuaria parado — o mesmo resultado de hoje, agora com o
        # usuário esperando por ele. É a armadilha que este repositório já
        # registra: "um prazo descarta o trabalho que ele cronometra".
        #
        # A revalidação pertence a quem NÃO tem um usuário esperando. O
        # EventBridge já dispara varreduras deste serviço (`refresh-songs`), e
        # é o mesmo formato: um trabalho periódico que roda até o fim e grava.
        # Enquanto ele não existir, servir a versão anterior é CORRETO — a
        # biblioteca é quase estática — e o log abaixo torna visível a
        # defasagem que passou meses invisível.
        idade = int(time.time()) - int(cached.get("at") or 0)
        if idade >= _RAILS_CACHE_TTL:
            log.info("catalog_rails_stale", key=key, idade_s=idade)
        try:
            return json.loads(cached.get("data") or "[]")
        except (json.JSONDecodeError, TypeError):
            pass
    # SEM LINHA NENHUMA: alguém está olhando a tela AGORA. Computa a versão
    # barata e devolve — o cron traz a completa em segundo plano.
    #
    # ⚠️ `skip_ai=True` SÓ AQUI, e a medição é o argumento:
    #
    #     chave inédita COM o LLM   5.300 ms -> 12 trilhos
    #     chave inédita SEM o LLM   1.706 ms ->  8 trilhos
    #
    # Este é o único caminho em que o usuário PAGA o cálculo (uma chave que já
    # existe é servida do cache em ~110 ms, e o cron a recomputa sem ninguém
    # esperando). Aqui, 8 trilhos com pôsteres reais agora valem mais que 12
    # depois de dez segundos de tela parada — que é o que o fundador pediu:
    # "quero o melhor para o usuário, a Netflix não usa experiência ruim".
    #
    # Os 4 trilhos de IA chegam no carregamento seguinte. Nada é perdido de
    # forma permanente: com `skip_ai` a curadoria nem é chamada, então não há
    # como gravar um conjunto vazio por engano.
    return await _refresh_rails(
        user_id, locale, kind, include_adult, key, skip_ai=True,
    )


async def refresh_rails(user_id: str, *, locale: str, kind: str | None,
                        include_adult: bool, key: str) -> list[dict]:
    """Recomputa e grava — o ponto de entrada do cron `/internal/rails-due`.

    ⚠️ PÚBLICA DE PROPÓSITO, e este é o SEGUNDO chamador que `build_rails`
    jamais teve. O primeiro (e único, até agora) era a requisição do usuário,
    que é exatamente o defeito: quem pagava o recálculo era sempre quem estava
    esperando a tela abrir.

    ⚠️ NUNCA CHAMAR ISTO DE DENTRO DE UM HANDLER com um usuário esperando, nem
    envolver em `wait_for`: a gravação acontece só no fim, então um prazo
    descartaria o cálculo inteiro — a armadilha que este repositório já
    registra como "um prazo descarta o trabalho que ele cronometra".
    """
    return await _refresh_rails(user_id, locale, kind, include_adult, key)


async def _refresh_rails(user_id: str, locale: str, kind: str | None,
                         include_adult: bool, key: str, *,
                         skip_ai: bool = False) -> list[dict]:
    """Compute the rails fresh and write them to the cache; return them. Best-effort cache
    write — serving still works if the write fails."""
    rails = await _compute_rails(
        user_id, locale=locale, kind=kind, include_adult=include_adult, skip_ai=skip_ai,
    )
    # ⚠️ NUNCA GRAVAR UMA LISTA VAZIA. O leitor acima não revalida — ele serve a
    # linha em cache e só registra a defasagem — então um `[]` gravado aqui é
    # servido PARA SEMPRE: a tela inicial de alguém ficaria permanentemente sem
    # trilhos, e nada acusaria.
    #
    # `_compute_rails` devolve `[]` legitimamente quando a biblioteca está
    # vazia, mas também devolveria num momento ruim — durante um `prune_stale`
    # que apagou linhas antes de reescrevê-las, por exemplo. Hoje isso é raro
    # porque `_refresh_rails` só roda num miss de cache, com um usuário
    # esperando. Um cron chamando isto em varredura multiplica a exposição.
    #
    # Recomputar uma biblioteca vazia é barato (102 ms medidos com 0 títulos),
    # então não cachear o vazio não custa quase nada — e é exatamente o que
    # `_curated_categories` já faz com `if cats:`, pelo mesmo motivo.
    if rails:
        try:
            await catalog_store.put_cached_rails(user_id, key, {
                "at": int(time.time()), "data": json.dumps(rails, ensure_ascii=False),
            })
        except Exception:
            pass
    return rails


async def _compute_rails(user_id: str, locale: str = "en", kind: str | None = None,
                         include_adult: bool = True, *, skip_ai: bool = False) -> list[dict]:
    """`[{key, title, genre_id?, items[]}]` — empty when the user owns nothing (the Home
    then falls back to Continue + Live). `kind` ("movie"/"series") filters to one type for
    the Movies/Series browse pages (drops the redundant movies/series structural rails).
    LOCALIZATION contract: structural + top-rated + decade rails carry a stable `key` and an
    EMPTY `title` — the client localizes them by key (no hard-coded display words cross the
    wire). Genre rails carry the TMDB-localized genre NAME. AI-curated category rails carry a
    `title` already written in `locale`."""
    owned = await catalog_store.list_owned(user_id, kind=kind)
    # SafeSearch (browse): drop provider-flagged adult titles from the Home rails unless the
    # user opted in. Mirrors the Movies/Series browse pages; the signal is stamped at index
    # time from the provider's adult categories.
    if not include_adult:
        owned = [o for o in owned if not o.get("is_adult")]
    if not owned:
        return []

    # Categories are built from a REPRESENTATIVE sample of the whole library (see
    # _representative_slice) — never the arbitrary newest-N clump. The "recent" rail below
    # still uses true newest-first from `owned`.
    slice_ = _representative_slice(owned, _CATEGORY_SLICE)
    # Content identity is (tmdb_id, media_type) — NEVER the bare tmdb_id. TMDB numbers
    # movies and TV shows independently, so a movie and a show can share the same numeric
    # id (e.g. movie 1911 = "The 13th Warrior", tv 1911 = "Bones"); a bare-id key would
    # silently merge their metadata AND duplicate the shared id in `ids` — which is
    # exactly what caused the same card to render twice, back-to-back, in a rail whose
    # membership is filtered from `ids` (see store.py's module docstring).
    ids: list[tuple[int, str]] = [(o["tmdb_id"], o["media_type"]) for o in slice_]

    # One batched facet read over the slice → posters/genres/rating/year. A transient DDB
    # error must NOT blow up the Home — degrade to bare cards (never a 500).
    try:
        metas = await store.read_title_facets(ids)
    except Exception:
        log.warning("catalog_rails_meta_hydration_failed", exc_info=True)
        metas = {}

    # Warm cold titles (no facet row yet) from their cached enrichment; best-effort.
    missing = [key for key in ids if key not in metas]
    if missing:
        async def _warm(key: tuple[int, str]) -> tuple[tuple[int, str], dict] | None:
            tid, mt = key
            enr = await store.get_any_enrichment(tid, mt)
            if not enr:
                return None
            try:
                await store.write_title_facets(enr)
            except Exception:
                pass
            return key, {
                "title": enr.title, "year": enr.year or "", "poster": enr.poster or "",
                "genres": ",".join(enr.genres) if enr.genres else "",
                "genreIds": ",".join(str(i) for i in enr.genre_ids) if enr.genre_ids else "",
                "ratingStr": ("%.1f" % enr.rating) if enr.rating is not None else "",
                "ageRating": enr.age_rating or "",
                "popularity": ("%.3f" % enr.popularity) if enr.popularity is not None else "",
                "voteCount": enr.vote_count or 0,
            }
        for res in await asyncio.gather(*[_warm(key) for key in missing], return_exceptions=True):
            if isinstance(res, tuple):
                key, meta = res
                metas[key] = meta

    # AI cinematic-profile tags (themes/moods/movement) per title — the organic signal the
    # category curator reasons over. Best-effort batched read; cold titles just don't count.
    try:
        cine_rows = await store.get_cine_rows(ids)
    except Exception:
        cine_rows = {}
    tags_by_id: dict[tuple[int, str], set[str]] = {}
    tag_counts: dict[str, int] = {}
    for key in ids:
        row = cine_rows.get(key)
        if not row or int(row.get("ver") or 0) != CINE_VERSION:
            continue
        try:
            prof = CineProfile.model_validate_json(row.get("data") or "{}")
        except Exception:
            continue
        # Categories are built from THEMES + MOVEMENT only — the concrete, reliable signals
        # (subject + cinematic tradition). MOODS are deliberately EXCLUDED: they're
        # subjective and the LLM over-applies them (e.g. tagging a neo-western or dark-
        # fantasy series "erotic"), which both mis-sorted titles (Yellowstone → "Cinema
        # erótico") and spawned redundant near-identical mood rows (melancholic/gritty/dark).
        # Themes ("revenge", "sexual awakening") + movement ("commedia sexy", "neo-western")
        # place titles accurately. Moods still feed the similarity embedding, just not rows.
        raw = list(prof.themes) + ([prof.movement] if prof.movement else [])
        tset = {x.strip().lower() for x in raw if x and x.strip()}
        if tset:
            tags_by_id[key] = tset
            for x in tset:
                tag_counts[x] = tag_counts.get(x, 0) + 1

    year_by_id: dict[tuple[int, str], str | None] = {}
    rating_by_id: dict[tuple[int, str], float | None] = {}
    qual_by_id: dict[tuple[int, str], float] = {}        # composite quality score for ITEM ranking
    lang_by_id: dict[tuple[int, str], str | None] = {}   # original language (national-cinema rail)
    gids_by_id: dict[tuple[int, str], set[str]] = {}     # per-title genre ids (taste + diversity)
    card_by_id: dict[tuple[int, str], dict] = {}
    genre_buckets: dict[str, list[tuple[int, str]]] = {}  # genre NAME → member (tmdb_id, media_type)
    # Genre display uses the localized TMDB NAME; the stable id lets the client bias by
    # favourite genre in ANY language (names + ids are parallel lists in the facet row).
    genre_id_by_name: dict[str, str] = {}
    for o in slice_:
        key = (o["tmdb_id"], o["media_type"])
        m = metas.get(key) or {}
        poster = str(m.get("poster") or "") or o["icon"]
        year_by_id[key] = str(m.get("year") or "") or None
        rating = _rating(m.get("ratingStr"))
        rating_by_id[key] = rating
        try:
            votes = int(m.get("voteCount") or 0)
        except (TypeError, ValueError):
            votes = 0
        qual_by_id[key] = _quality(rating, votes, _num(m.get("popularity")))
        lang_by_id[key] = str(m.get("origLang") or "").lower() or None
        age = str(m.get("ageRating") or "") or None
        card = _card(o, title=str(m.get("title") or "") or o["name"], year=year_by_id[key],
                     poster=poster, rating=rating, age_rating=age)
        card_by_id[key] = card
        names = [x.strip() for x in str(m.get("genres") or "").split(",") if x.strip()]
        gids = [x.strip() for x in str(m.get("genreIds") or "").split(",") if x.strip()]
        gids_by_id[key] = set(gids)
        for i, gname in enumerate(names):
            genre_buckets.setdefault(gname, []).append(key)
            if i < len(gids) and gids[i]:
                genre_id_by_name.setdefault(gname, gids[i])

    def _enrich_card(o: dict) -> dict:
        return card_by_id.get((o["tmdb_id"], o["media_type"])) or _card(o)

    def _by_quality(tids: list[tuple[int, str]]) -> list[dict]:
        """Cards for these titles, best-first (stable → ties keep newest-added order)."""
        ordered = sorted((t for t in tids if t in card_by_id), key=lambda t: qual_by_id.get(t, 0.0), reverse=True)
        return [card_by_id[t] for t in ordered]

    # AI-curated categories for THIS library, labels in `locale` (cached, best-effort).
    try:
        # ⚠️ `skip_ai` É PARA A PRIMEIRA ABERTURA, e a medição diz por quê:
        #
        #     chave inédita COM o LLM   5.300 ms -> 12 trilhos
        #     chave inédita SEM o LLM   1.706 ms ->  8 trilhos
        #
        # A curadoria é 2/3 do custo e vale 4 trilhos. Numa chave que JÁ existe
        # o cron a recomputa em segundo plano e ninguém espera — mas quando não
        # há linha nenhuma (usuário novo, idioma novo) alguém está olhando a
        # tela, e 10 s de espera é pior que 8 trilhos agora + 12 no próximo
        # carregamento.
        #
        # Não perde nada permanentemente: `_curated_categories` não é chamada,
        # então nada é gravado como vazio, e a próxima passada do cron traz os
        # 4 trilhos que faltam.
        cats = [] if skip_ai else (
            await _curated_categories(user_id, locale, tag_counts) if tag_counts else []
        )
    except Exception:
        log.warning("catalog_rails_curate_failed", exc_info=True)
        cats = []

    # The user's favourite genre ids (one point-read) — orders categories by TASTE. No taste
    # is a valid state (→ ordering falls back to size + diversity below).
    try:
        prefs = await get_content_prefs(user_id)
        fav = {str(g) for g in (prefs.get("genres") or [])}
    except Exception:
        fav = set()

    rails: list[dict] = []

    # 1. AI CATEGORY RAILS. Build candidates: members quality-sorted (best first), plus the
    #    category's tag set + genre-id profile for taste + diversity ordering.
    candidates: list[dict] = []
    for idx, c in enumerate(cats):
        ctags = {str(x).strip().lower() for x in (c.get("tags") or []) if str(x).strip()}
        label = str(c.get("label") or "").strip()
        if not ctags or not label:
            continue
        members = [t for t in ids if t in card_by_id and (tags_by_id.get(t) or set()) & ctags]
        if len(members) < _MIN_RAIL_ITEMS:
            continue
        members.sort(key=lambda t: qual_by_id.get(t, 0.0), reverse=True)  # best first
        gprofile: set[str] = set()
        for t in members:
            gprofile |= gids_by_id.get(t, set())
        candidates.append({"key": f"cat:c{idx}", "label": label, "tids": members, "tags": ctags, "g": gprofile})

    # RELEVANCE (taste + a size floor) + DIVERSITY (greedy max-marginal-relevance): lead with
    # the most taste-relevant category; penalise each next pick for resembling one already
    # placed, so near-identical rows (e.g. two "drama" categories) don't sit adjacent.
    def _relevance(cand: dict) -> float:
        n = len(cand["tids"])
        taste = sum(1 for t in cand["tids"] if gids_by_id.get(t, set()) & fav) / n if n else 0.0
        return taste + 0.15 * min(1.0, n / 20.0)

    def _sim(a: dict, b: dict) -> float:
        return 0.5 * _jaccard(a["tags"], b["tags"]) + 0.5 * _jaccard(a["g"], b["g"])

    selected: list[dict] = []
    pool = list(candidates)
    while pool and len(selected) < _MAX_CATEGORY_RAILS:
        best = max(pool, key=lambda c: _relevance(c) - 0.5 * max((_sim(c, s) for s in selected), default=0.0))
        selected.append(best)
        pool.remove(best)

    cat_rail_dicts = [
        {"key": c["key"], "title": c["label"], "items": [card_by_id[t] for t in c["tids"][:_RAIL_CAP]]}
        for c in selected
    ]

    # LEAD-DEDUPE: ensure different category rails lead with DIFFERENT titles (the newest,
    # highest-quality title otherwise heads several rails). Only rotates a head up from
    # within the rail — never drops an item or empties a rail; a tiny library where every
    # head already led keeps its best head (repeat unavoidable). Keyed by (tmdb_id,
    # media_type) — a movie and a same-numbered show are different titles, not a repeat.
    led: set[tuple[int, str]] = set()
    for rail in cat_rail_dicts:
        items = rail["items"]
        if items and (items[0]["tmdb_id"], items[0]["media_type"]) in led:
            for j in range(1, min(_LEAD_DEDUPE_DEPTH, len(items))):
                if (items[j]["tmdb_id"], items[j]["media_type"]) not in led:
                    items.insert(0, items.pop(j))
                    break
        if items:
            led.add((items[0]["tmdb_id"], items[0]["media_type"]))
    rails.extend(cat_rail_dicts)

    # NATIONAL / own-language cinema — titles in the user's OWN language (the stable
    # original-language code), e.g. Brazilian/Portuguese films for a pt user, Japanese for a
    # ja user. General for any source + language; the client localizes the "national" key.
    loc_lang = (locale or "").replace("_", "-").split("-")[0].lower()
    if loc_lang and ids:
        nat = [t for t in ids if lang_by_id.get(t) == loc_lang]
        # Show ONLY when national is a meaningful MINORITY: enough to fill a rail, but not so
        # dominant it's basically the whole library. A monolingual source in the user's own
        # language (e.g. an all-Brazilian line for a pt user) makes "national" == everything —
        # the distinction is pointless there, and genres/categories already cover it. This
        # keeps the rail relevant on a MIXED international source and silent on a single-language
        # one — no per-source assumptions.
        if _MIN_RAIL_ITEMS <= len(nat) <= 0.6 * len(ids):
            rails.append({"key": "national", "title": "", "items": _by_quality(nat)[:_RAIL_CAP]})

    # 2. Top rated (objective; client localizes by key) — best composite quality, floored on
    #    a real ★ so it's genuinely good (not just popular). Hero-seed source.
    top = [t for t in ids if (rating_by_id.get(t) or 0.0) >= _TOP_RATED_FLOOR]
    if len(top) >= _MIN_RAIL_ITEMS:
        rails.append({"key": "top_rated", "title": "", "items": _by_quality(top)[:_RAIL_CAP]})

    # 3. Recently added (client localizes by key) — the one rail that stays recency-ordered.
    rails.append({"key": "recent", "title": "", "items": [_enrich_card(o) for o in owned[:_RAIL_CAP]]})

    # 4. Decade rails (objective; client FORMATS the number). Best-of-the-decade first.
    decade_buckets: dict[int, list[tuple[int, str]]] = {}
    for o in slice_:
        key = (o["tmdb_id"], o["media_type"])
        d = _decade(year_by_id.get(key))
        if d is not None and key in card_by_id:
            decade_buckets.setdefault(d, []).append(key)
    for d, tids in sorted(decade_buckets.items(), key=lambda kv: len(kv[1]), reverse=True)[:_MAX_DECADE_RAILS]:
        if len(tids) >= _MIN_RAIL_ITEMS:
            rails.append({"key": f"decade:{d}", "title": "", "items": _by_quality(tids)[:_RAIL_CAP]})

    # 5. Movies / Series (best first). Kind-ADAPTIVE: on a kind-filtered VOD page (`kind`
    #    set) these are redundant → skip. On the home, only show them for a MIXED library
    #    (so each kind has a clear entry); a single-kind library's whole catalog is that kind
    #    (categories/genres cover it) → skip the redundant structural rail.
    has_movies = any(o["kind"] == "movie" for o in owned)
    has_series = any(o["kind"] == "series" for o in owned)
    if kind is None and has_movies and has_series:
        rails.append({"key": "movies", "title": "", "items": _by_quality([(o["tmdb_id"], o["media_type"]) for o in owned if o["kind"] == "movie"])[:_RAIL_CAP]})
        rails.append({"key": "series", "title": "", "items": _by_quality([(o["tmdb_id"], o["media_type"]) for o in owned if o["kind"] == "series"])[:_RAIL_CAP]})

    # 6. Genre rails (TMDB-localized NAME) — demoted below AI categories, best first.
    for genre, tids in sorted(genre_buckets.items(), key=lambda kv: len(kv[1]), reverse=True)[:_MAX_GENRE_RAILS]:
        if len(tids) >= _MIN_RAIL_ITEMS:
            rails.append({
                "key": f"genre:{genre}", "title": genre,
                "genre_id": genre_id_by_name.get(genre),
                "items": _by_quality(tids)[:_RAIL_CAP],
            })

    # PER-TITLE SPREAD CAP: a single strong title (a "Coringa"/"Creed") otherwise matches many
    # categories AND genres AND ranks high in each → it fills half the page. Cap each title to
    # at most _MAX_RAILS_PER_TITLE category/genre rails: walking those rails in priority order
    # (AI categories first, so a title stays in its most-relevant rows), drop a title from a
    # rail once it has already appeared in the cap — but only while the rail keeps ≥ the
    # minimum (never empty a rail; a tiny library legitimately repeats). Objective rails
    # (top_rated/recent/decade/movies/series) are exempt — they're meant to overlap. Keyed by
    # (tmdb_id, media_type) — a movie and a same-numbered show are counted independently.
    appearances: dict[tuple[int, str], int] = {}
    _capped = ("cat:", "genre:", "decade:")
    kept: list[dict] = []
    for rail in rails:
        if not rail["key"].startswith(_capped):
            kept.append(rail)  # top_rated/recent/national/movies/series — exempt, may overlap
            continue
        under = [c for c in rail["items"] if appearances.get((c["tmdb_id"], c["media_type"]), 0) < _MAX_RAILS_PER_TITLE]
        # If a rail can only be filled with titles that ALREADY appear in the cap elsewhere,
        # it's pure repetition → DROP it (don't pad). This self-scales: a large library has
        # plenty of distinct titles so every rail survives; a tiny one collapses to a few clean,
        # non-repetitive rows instead of the same handful of titles reshuffled across a dozen.
        if len(under) < _MIN_RAIL_ITEMS:
            continue
        rail["items"] = under
        for c in under:
            key = (c["tmdb_id"], c["media_type"])
            appearances[key] = appearances.get(key, 0) + 1
        kept.append(rail)
    return kept
