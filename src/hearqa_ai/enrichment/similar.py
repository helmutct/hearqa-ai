"""Netflix-grade "More like this" over the user's OWNED catalog.

The point of difference vs the old rail (raw TMDB `recommendations` ∩ owned, in TMDB
order, often 0–2 items): this RANKS the user's whole playable library against a seed
title by a blend of signals, so the rail is full, accurate, and ordered by how alike
the titles actually are — for movies AND series.

SOURCE / STRUCTURE / LANGUAGE-AGNOSTIC by design: the dominant signal is the content
EMBEDDING cosine (a 256-d Titan vector built from the enriched synopsis + metadata),
which captures style/theme/tone independent of the provider's naming, categories, or
the user's UI language. TMDB's own similarity lists, shared genres/keywords, the same
franchise, and rating refine the order. Nothing here parses a provider title string.

Every candidate is a title the user OWNS, so every card plays instantly — no dead ends.
"""

from __future__ import annotations

import math

from hearqa_ai.enrichment import catalog_store, store
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_items

log = get_logger(__name__)

# Blend weights. The embedding cosine (≈0..0.8 for alike titles) leads; being in TMDB's
# curated list is a strong precision floor; genre/keyword overlap and franchise refine;
# rating is a gentle quality nudge that only ever breaks near-ties.
_W_EMBED = 1.0
_W_TMDB = 0.40          # candidate appears in the seed's TMDB recommendations/similar
_W_GENRE = 0.08         # per shared genre id …
_GENRE_CAP = 3          # … capped (sharing 5 genres ≠ 5× as similar)
_W_KEYWORD = 0.05       # per shared keyword …
_KEYWORD_CAP = 4        # … capped
_W_COLLECTION = 0.30    # same franchise/collection
_W_ERA = 0.15           # same DECADE (cinematic period/movement) …
_W_ERA_ADJ = 0.06       # … or an adjacent decade (the 70s↔80s-tendency span)
_W_RATING = 0.02        # × rating/10 → ≤0.2

_CANDIDATE_CAP = 400    # bound the embedding read on huge libraries (ranked by cheap signals first)


def _decade(year: object) -> int | None:
    """The DECADE (e.g. 1970) of a 4-digit year string/int, or None. Era is a real
    similarity signal — cinematic movements cluster by period — so two films of the same
    (or an adjacent) decade get a nudge toward each other, on top of theme + genre."""
    s = str(year or "")[:4]
    return (int(s) // 10) * 10 if s.isdigit() else None


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def _int_set(csv: object) -> set[int]:
    out: set[int] = set()
    for tok in str(csv or "").split(","):
        tok = tok.strip()
        if tok:
            try:
                out.add(int(tok))
            except ValueError:
                pass
    return out


def _kw_set(piped: object) -> set[str]:
    return {k.strip().lower() for k in str(piped or "").split("|") if k.strip()}


def _genre_keys(genre_ids: object, genre_names: object) -> set[str]:
    """A genre fingerprint that tolerates STALE enrichment. Older titles often have the
    genre NAMES populated but an empty `genreIds` (the id field was added later) — matching
    on ids alone then yields ZERO candidates and an empty rail (the "obscure movie has
    nothing related" bug). We key on ids AND lowercased names: ids are language-stable,
    names are language-consistent WITHIN one user's library (every title enriched in the
    same region), so the union matches regardless of which field a given title happens to
    carry. General — no genre, language, or source is special-cased."""
    keys: set[str] = set()
    if isinstance(genre_ids, (list, set, tuple)):
        keys |= {str(int(i)) for i in genre_ids if str(i).strip().lstrip("-").isdigit()}
    else:
        keys |= {str(i) for i in _int_set(genre_ids)}
    if isinstance(genre_names, (list, set, tuple)):
        keys |= {str(g).strip().lower() for g in genre_names if str(g).strip()}
    else:
        keys |= {g.strip().lower() for g in str(genre_names or "").split(",") if g.strip()}
    return keys


async def build_similar(
    user_id: str,
    seed_tmdb_id: int,
    seed_media_type: str,
    *,
    limit: int = 25,
    owned: dict[tuple[int, str], dict] | None = None,
) -> list[dict]:
    """Ranked, owned-only "More like this" cards for `seed_tmdb_id`. Empty only when the
    user owns nothing comparable (or we can't identify the seed). `owned` may be passed
    in so a detail page's rails share one catalog read. ``seed_media_type`` disambiguates
    the seed — TMDB numbers movies and TV shows independently, so the same numeric id can
    be a DIFFERENT movie and show (see enrichment/store.py's module docstring); every
    downstream key in this function is (tmdb_id, media_type), never a bare id."""
    seed_media = store.norm_media_type(seed_media_type)
    owned = owned if owned is not None else await catalog_store.get_owned_map(user_id)
    if not owned:
        return []

    seed = await store.get_any_enrichment(seed_tmdb_id, seed_media)
    if seed is None:
        # No global enrichment for the seed → no signals to rank by. (The caller only
        # reaches here with a real tmdb_id/media_type; a cold seed simply yields no rail this time.)
        return []
    seed_keys = _genre_keys(seed.genre_ids, seed.genres)  # ids ∪ names (stale-tolerant)
    seed_keywords = {k.strip().lower() for k in (seed.keywords or []) if k.strip()}
    seed_collection = seed.collection_id
    seed_decade = _decade(seed.year)
    # TMDB's own `similar` list is always the SAME media type as the seed.
    tmdb_similar = {int(t) for t in (seed.similar or []) if t}

    seed_emb_row = await store.get_title_embed(seed_tmdb_id, seed_media)
    seed_vec = seed_emb_row[0] if seed_emb_row else None

    # One batched read of the flat facets row for the whole owned library → cheap signals
    # (genres/keywords/collection/rating) + display fields. get_items auto-chunks at 100.
    owned_ids = [k for k in owned if k != (seed_tmdb_id, seed_media)]
    facets = await get_items([(store.title_pk(t, mt), "META") for t, mt in owned_ids])
    fmap = {k: (facets.get((store.title_pk(k[0], k[1]), "META")) or {}) for k in owned_ids}

    def _keys(m: dict) -> set[str]:
        return _genre_keys(m.get("genreIds"), m.get("genres"))

    # Candidate generation: shares a genre (id OR name), is in the seed's TMDB list, or is
    # a franchise sibling. The genre match is now name-tolerant, so a title with stale/empty
    # genreIds (very common for older/obscure titles) still finds its same-genre siblings.
    cand: dict[tuple[int, str], dict] = {}
    for k in owned_ids:
        t, mt = k
        m = fmap[k]
        if (seed_keys and _keys(m) & seed_keys) or (mt == seed_media and t in tmdb_similar) \
           or (seed_collection and str(m.get("collectionId") or "") == str(seed_collection)):
            cand[k] = m

    # NEVER-EMPTY fallback: if the seed itself carries no usable genre/TMDB/collection signal
    # (a bare enrichment), don't return nothing — offer same-type owned titles so the user
    # always has somewhere to go. Embedding/rating below still orders them sensibly.
    if not cand and not seed_keys:
        cand = {k: m for k, m in fmap.items() if k[1] == seed_media}
    if not cand:
        return []

    # Bound the embedding read on very large libraries: keep the candidates with the most
    # cheap-signal overlap first (genre count + TMDB membership), then embed-rank those.
    def _cheap(k: tuple[int, str], m: dict) -> float:
        return len(_keys(m) & seed_keys) + (2.0 if (k[1] == seed_media and k[0] in tmdb_similar) else 0.0)

    cand_ids = sorted(cand, key=lambda k: _cheap(k, cand[k]), reverse=True)[:_CANDIDATE_CAP]

    embeds = await store.get_title_embeds(cand_ids) if seed_vec else {}

    scored: list[tuple[float, tuple[int, str], dict]] = []
    for k in cand_ids:
        t, mt = k
        m = cand[k]
        score = 0.0
        if seed_vec is not None and k in embeds:
            score += _W_EMBED * _cosine(seed_vec, embeds[k])
        if mt == seed_media and t in tmdb_similar:
            score += _W_TMDB
        gshared = len(_keys(m) & seed_keys)
        if gshared:
            score += _W_GENRE * min(gshared, _GENRE_CAP)
        kshared = len(_kw_set(m.get("keywords")) & seed_keywords)
        if kshared:
            score += _W_KEYWORD * min(kshared, _KEYWORD_CAP)
        if seed_collection and str(m.get("collectionId") or "") == str(seed_collection):
            score += _W_COLLECTION
        if seed_decade is not None:
            cd = _decade(m.get("year"))
            if cd is not None:
                if cd == seed_decade:
                    score += _W_ERA
                elif abs(cd - seed_decade) == 10:
                    score += _W_ERA_ADJ
        try:
            rating = float(m.get("ratingStr") or 0.0)
        except (TypeError, ValueError):
            rating = 0.0
        score += _W_RATING * (rating / 10.0)
        if score <= 0.0:
            continue
        scored.append((score, k, m))

    scored.sort(key=lambda s: s[0], reverse=True)

    out: list[dict] = []
    for _score, k, m in scored[:limit]:
        h = owned[k]
        try:
            rating = float(m.get("ratingStr") or 0.0) or None
        except (TypeError, ValueError):
            rating = None
        out.append({
            "tmdb_id": h["tmdb_id"],
            "media_type": h["media_type"],
            "title": str(m.get("title") or "") or h["name"],
            "year": str(m.get("year") or "") or None,
            "poster": str(m.get("poster") or "") or h["icon"],
            "rating": rating,
            "age_rating": str(m.get("ageRating") or "") or None,
            "kind": h["kind"],
            "source_id": h["source_id"],
            "play_id": h["play_id"],
            "ext": h["ext"],
        })
    return out
