"""Owned-only IPTV recommendations for the phone remote (PWA).

Candidates come ONLY from what the user can actually play — their owned VOD
catalog, favorites, and what's live now — so a recommendation is always one tap
from playing. A deterministic content-based core (genre affinity over the
enrichment graph) builds the rails; an optional Nova-Micro ranker reorders the
"For you" shortlist + picks a hero (validated against the owned set, so it can
never surface a title the user doesn't own). Best-effort + cached ~1h, so cost is
≈0 and a failure degrades to the deterministic result. The whole surface is
phone-only — the TV keeps its deterministic /v1/catalog/rails.

Rail keys (titles are i18n'd client-side): continue · for_you · because ·
live_now · new_in_library. `because` carries `seed_title` for the "{title}" slot.
"""

from __future__ import annotations

import time
from functools import lru_cache

from pydantic import BaseModel, Field

from hearqa_ai.enrichment import catalog_store, store
from hearqa_ai.iptv import cache, watch_store
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_items

log = get_logger(__name__)

_RAIL_CAP = 20
_FORYOU_SHORTLIST = 40
_LIVE_PROBE = 28          # cap EPG look-ups for the live-now rail
_RECENT_EVENTS = 40

# Content-based taste (Wave 3). The cosine term COMPLEMENTS the proven genre
# scorer: at _SIM_WEIGHT=12 a strong match (~0.6) adds ~7.2 — less than one
# genre overlap (10), so genre affinity still leads, but it reorders titles
# sharing the same genre count (which today only `rating` breaks). The taste
# vector recency-weights recent watches (half-life ~10 events).
_SIM_WEIGHT = 12.0
_TASTE_HALF_LIFE = 10.0


# --- helpers -----------------------------------------------------------------

def _vod_item(o: dict, meta: dict | None = None, reason: str | None = None) -> dict:
    """A castable VOD rec item from an owned-catalog handle (+ optional TMDB meta
    + an optional LLM 'because you watched X' reason)."""
    meta = meta or {}
    return {
        "kind": o["kind"],                      # movie | series
        "source_id": o["source_id"],
        "play_id": o["play_id"],
        "ext": o.get("ext"),
        "tmdb_id": o["tmdb_id"],
        "title": meta.get("title") or o.get("name") or "",
        "poster": meta.get("poster") or o.get("icon"),
        "year": meta.get("year"),
        "reason": reason or None,
    }


def _dot(a: list[float], b: list[float]) -> float:
    """Dot product == cosine for L2-unit vectors (title embeds are normalized).
    Dimension-mismatch safe (truncates) so a stray legacy vector can't crash."""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    return sum(a[i] * b[i] for i in range(n))


def _build_taste_vector(
    watched_keys_newest_first: list[tuple[int, str]], embeds: dict[tuple[int, str], list[float]],
) -> list[float] | None:
    """Recency-weighted mean of the embeds of recently-watched titles, re-
    normalised to unit length. None when no watched title has an embed (cold
    start / un-embedded library) — callers then skip the taste term entirely
    and the deterministic scorer is unchanged. Keys are (tmdb_id, media_type) —
    see enrichment/store.py's module docstring for why a bare id isn't enough."""
    acc: list[float] | None = None
    total_w = 0.0
    for i, key in enumerate(watched_keys_newest_first):
        vec = embeds.get(key)
        if not vec:
            continue
        w = 0.5 ** (i / _TASTE_HALF_LIFE)
        if acc is None:
            acc = [0.0] * len(vec)
        for j in range(min(len(acc), len(vec))):
            acc[j] += w * vec[j]
        total_w += w
    if acc is None or total_w == 0.0:
        return None
    norm = sum(x * x for x in acc) ** 0.5
    if norm == 0.0:
        return None
    return [x / norm for x in acc]


def _resume_item(r: dict) -> dict:
    return {
        "kind": str(r.get("kind") or "movie"),
        "source_id": str(r.get("sourceId") or ""),
        "play_id": str(r.get("playId") or ""),
        "ext": str(r.get("ext") or "") or None,
        "tmdb_id": int(r.get("tmdbId") or 0),
        "title": str(r.get("name") or ""),
        "poster": str(r.get("poster") or "") or None,
        "position_ms": int(r.get("positionMs") or 0),
        "duration_ms": int(r.get("durationMs") or 0),
    }


def _channel_item(source_id: str, ch: dict, now_title: str | None) -> dict:
    return {
        "kind": "channel",
        "source_id": source_id,
        "channel_id": str(ch.get("tvgId") or ch.get("channelId") or ""),
        "title": str(ch.get("name") or "Channel"),
        "poster": ch.get("logo"),
        "subtitle": now_title,
    }


async def _metas(ids: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
    """Batch flat TMDB meta (title/year/poster/genres/rating) for a set of
    (tmdb_id, media_type) ids. Keyed by the pair (not the bare id) because TMDB
    numbers movies/TV independently — the same numeric id can be a DIFFERENT
    movie and show (see enrichment/store.py's module docstring)."""
    uniq = {(int(t), store.norm_media_type(mt)) for t, mt in ids if t}
    if not uniq:
        return {}
    rows = await get_items([(store.title_pk(t, mt), "META") for t, mt in uniq])
    out: dict[tuple[int, str], dict] = {}
    for k in uniq:
        t, mt = k
        m = rows.get((store.title_pk(t, mt), "META")) or {}
        rating_s = str(m.get("ratingStr") or "").strip()
        out[k] = {
            "title": str(m.get("title") or ""),
            "year": str(m.get("year") or "") or None,
            "poster": str(m.get("poster") or "") or None,
            "genres": [g for g in str(m.get("genres") or "").split(",") if g],
            "rating": float(rating_s) if rating_s else 0.0,
        }
    return out


def _key(o: dict) -> tuple[int, str]:
    """(tmdb_id, media_type) identity for an owned/event/resume record — derived
    from its `kind` field ("movie"/"series"/"channel", the provider-facing axis;
    "channel" has no TMDB id and maps to "movie" harmlessly since callers only use
    this on VOD-kind records)."""
    return (int(o.get("tmdb_id") or o.get("tmdbId") or 0), store.norm_media_type(o.get("kind")))


# --- engine ------------------------------------------------------------------

async def build_recommendations(
    user_id: str, source_id: str | None, *, use_cache: bool = True,
) -> dict:
    """`{rails: [{key, seed_title?, items: [...]}]}` — owned-only, phone-remote."""
    if use_cache:
        cached = await watch_store.get_cached_recs(user_id)
        if cached is not None:
            return cached

    owned = await catalog_store.list_owned(user_id)            # newest first, has play handle
    owned_map = {_key(o): o for o in owned}
    vod = [o for o in owned if o["kind"] in ("movie", "series")]
    events = await watch_store.recent_events(user_id, _RECENT_EVENTS)
    resume = await watch_store.resume_items(user_id)

    # Metadata for: owned shortlist + recent-event titles (one batch).
    meta_ids = [_key(o) for o in vod[: _FORYOU_SHORTLIST * 2]] + [_key(e) for e in events]
    metas = await _metas(meta_ids)

    # Taste = genre frequency over recently-watched titles.
    genre_counts: dict[str, int] = {}
    for e in events:
        for g in metas.get(_key(e), {}).get("genres", []):
            genre_counts[g] = genre_counts.get(g, 0) + 1
    resume_keys = {_key(r) for r in resume if r.get("tmdbId")}

    # Content-based taste vector (Wave 3): recency-weighted mean of the embeds of
    # recently-watched titles. Candidates rank by cosine to it — a tie-breaker
    # WITHIN a genre band, not a replacement for genre affinity. Cached ~1h with
    # the rec payload (no separate TASTE_VECTOR row). None at cold start.
    watched_keys_ordered = [_key(e) for e in events if e.get("tmdbId")]
    embed_ids = set(watched_keys_ordered) | {_key(o) for o in vod[: _FORYOU_SHORTLIST * 2]}
    try:
        title_embeds = await store.get_title_embeds(list(embed_ids))
    except Exception:
        title_embeds = {}
    taste_vec = _build_taste_vector(watched_keys_ordered, title_embeds)

    def _score(o: dict) -> float:
        m = metas.get(_key(o), {})
        # Genre affinity (taste); fall back to TMDB rating when there's no history.
        affinity = sum(genre_counts.get(g, 0) for g in m.get("genres", []))
        base = affinity * 10.0 + m.get("rating", 0.0)
        # Content-similarity nudge to what the user actually watched. Missing
        # candidate embed → term is 0 (cold start byte-identical to baseline).
        if taste_vec is not None:
            emb = title_embeds.get(_key(o))
            if emb:
                base += _SIM_WEIGHT * _dot(taste_vec, emb)
        return base

    rails: list[dict] = []

    # 1) Continue watching
    if resume:
        rails.append({"key": "continue", "items": [_resume_item(r) for r in resume[:_RAIL_CAP]]})

    # 2) For you — owned, taste-ranked (exclude in-progress + finished).
    pool = [o for o in vod if _key(o) not in resume_keys]
    shortlist = sorted(pool, key=_score, reverse=True)[:_FORYOU_SHORTLIST]
    hero_key, ordered_keys, reasons = await _llm_rank(events, shortlist, metas)
    if ordered_keys:
        by_key = {_key(o): o for o in shortlist}
        for_you = [by_key[k] for k in ordered_keys if k in by_key]
    else:
        for_you = shortlist
    if for_you:
        rails.append({"key": "for_you", "items": [
            _vod_item(o, metas.get(_key(o)), reasons.get(_key(o)))
            for o in for_you[:_RAIL_CAP]
        ]})

    # 3) Because you watched {title} — owned similar to the most-recent owned watch.
    because = await _because_rail(user_id, events, owned_map, metas)
    if because:
        rails.append(because)

    # 4) Live now — favorites + channels with a current programme.
    live = await _live_now_rail(user_id, source_id)
    if live:
        rails.append({"key": "live_now", "items": live})

    # 5) New in your library — recently added owned (not already shown).
    shown = resume_keys | {_key(o) for o in for_you[:_RAIL_CAP]}
    fresh = [o for o in vod if _key(o) not in shown][:_RAIL_CAP]
    if fresh:
        rails.append({"key": "new_in_library", "items": [_vod_item(o, metas.get(_key(o))) for o in fresh]})

    payload = {"rails": rails, "hero_tmdb_id": hero_key[0] if hero_key else 0}
    # Only cache a non-empty result — never poison the cache with an empty set
    # (e.g. before the owned index has warmed), which would hide real rails for an
    # hour once indexing completes.
    if use_cache and rails:
        await watch_store.put_cached_recs(user_id, payload)
    return payload


async def _because_rail(user_id: str, events: list[dict], owned_map: dict[tuple[int, str], dict], metas: dict[tuple[int, str], dict]) -> dict | None:
    """Owned titles similar to the user's most-recent owned watch."""
    for e in events:
        seed_id = int(e.get("tmdbId") or 0)
        if seed_id <= 0:
            continue
        seed_media = store.norm_media_type(e.get("kind"))
        enr = await store.get_any_enrichment(seed_id, seed_media)
        if not enr or not enr.similar:
            continue
        owned = await catalog_store.owned_by_ids(user_id, enr.similar, seed_media)
        owned = [o for o in owned if int(o.get("tmdb_id") or 0) != seed_id]
        if owned:
            return {
                "key": "because", "seed_title": enr.title,
                "items": [{
                    "kind": o["kind"], "source_id": o["source_id"], "play_id": o["play_id"],
                    "ext": o.get("ext"), "tmdb_id": o["tmdb_id"], "title": o["title"],
                    "poster": o.get("poster"), "year": o.get("year"),
                } for o in owned[:_RAIL_CAP]],
            }
    return None


async def _live_now_rail(user_id: str, source_id: str | None) -> list[dict]:
    """Favorite channels first, then channels with a current EPG programme."""
    if not source_id:
        return []
    now = int(time.time())
    items: list[dict] = []
    seen: set[str] = set()

    async def _now_title(ch_id: str) -> str | None:
        if not ch_id:
            return None
        try:
            progs = await cache.load_epg_window(source_id, ch_id, now - 6 * 3600, now + 3600)
        except Exception:
            return None
        for p in progs:
            if int(p.get("startEpoch") or 0) <= now < int(p.get("stopEpoch") or 0):
                return str(p.get("title") or "") or None
        return None

    try:
        favs = await cache.list_favorites(user_id)
    except Exception:
        favs = []
    for f in favs:
        if str(f.get("sourceId") or "") != source_id:
            continue
        cid = str(f.get("channelId") or "")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        items.append(_channel_item(source_id, {"tvgId": cid, "name": f.get("name"), "logo": f.get("logo")}, await _now_title(cid)))
        if len(items) >= _RAIL_CAP:
            return items

    # Fill from channels that currently have a programme (bounded EPG probes).
    try:
        channels = await cache.load_channels(source_id)
    except Exception:
        channels = []
    probed = 0
    for ch in channels:
        if probed >= _LIVE_PROBE or len(items) >= _RAIL_CAP:
            break
        cid = str(ch.get("tvgId") or "")
        if not cid or cid in seen:
            continue
        probed += 1
        nt = await _now_title(cid)
        if nt:
            seen.add(cid)
            items.append(_channel_item(source_id, ch, nt))
    return items


# --- optional Nova-Micro ranker (mirrors iptv/epg_llm_match) ------------------

class _Reason(BaseModel):
    id: int = Field(description="tmdb_id (from the candidates list)")
    reason: str = Field(description="short plain-language 'why', referencing a real recently-watched title")


class _RankResult(BaseModel):
    hero: int = Field(default=0, description="tmdb_id of the single best pick (from the list)")
    for_you: list[int] = Field(default_factory=list, description="tmdb_ids ordered best-first (from the list)")
    reasons: list[_Reason] = Field(
        default_factory=list,
        description="one-line 'because you watched X' for the TOP 6 picks only",
    )


_RANK_PROMPT = """\
You are a personal TV recommender. You are given the user's RECENTLY WATCHED
titles and a CANDIDATES list (each "tmdb_id | title | year | genres") — all
titles the user OWNS. Order the candidates best-first for THIS user based on what
they recently watched (genre/mood affinity, variety), and pick the single best
"hero". Rules:
  - Use ONLY tmdb_ids from the CANDIDATES list. Never invent ids.
  - Return every candidate id exactly once in for_you, best first.
  - hero must be one of the candidate ids.
  - For the FIRST 6 ids in for_you, add a `reasons` entry {id, reason}: a short
    (<=60 chars) plain-language why that names a REAL title from RECENTLY WATCHED
    (e.g. "Because you watched Inception"). No tmdb ids in the reason text.
    Omit reasons for the rest."""


@lru_cache(maxsize=1)
def _agent():
    from pydantic_ai import Agent
    from pydantic_ai.models.bedrock import BedrockConverseModel

    from hearqa_ai.config import get_settings
    return Agent(
        model=BedrockConverseModel(model_name=get_settings().bedrock_tier1_model_id),
        system_prompt=_RANK_PROMPT,
        output_type=_RankResult,
        model_settings={"temperature": 0.0},
    )


async def _llm_rank(
    events: list[dict], shortlist: list[dict], metas: dict[tuple[int, str], dict],
) -> tuple[tuple[int, str] | None, list[tuple[int, str]], dict[tuple[int, str], str]]:
    """Reorder the owned shortlist + pick a hero + emit per-id "because you
    watched X" reasons. Returns (hero_key, ordered_keys, reasons); (None, [], {}) on
    no-history or any failure (caller falls back to deterministic).

    The LLM prompt/schema still speaks bare tmdb_id (simpler for the model — it never
    needs to reason about movie/tv). To resolve its answer back to (tmdb_id, media_type)
    safely even when the shortlist has a movie/tv id collision (rare: both siblings would
    need to be independently owned AND both in the top-40 shortlist), each bare id is
    matched back to shortlist entries IN ORDER, one-by-one — so a repeated id in the
    model's output claims the next not-yet-used shortlist slot for that id, never
    silently collapsing two different titles onto one."""
    if not events or len(shortlist) < 4:
        return None, [], {}
    watched = [str(e.get("name") or "") for e in events[:12] if e.get("name")]
    if not watched:
        return None, [], {}
    # Preserve shortlist order per bare id, so a repeated id resolves deterministically.
    slots: dict[int, list[tuple[int, str]]] = {}
    for o in shortlist:
        k = _key(o)
        slots.setdefault(k[0], []).append(k)
    valid = set(slots)
    cand_block = "\n".join(
        f"{o['tmdb_id']} | {metas.get(_key(o), {}).get('title') or o.get('name')} | "
        f"{metas.get(_key(o), {}).get('year') or ''} | "
        f"{', '.join(metas.get(_key(o), {}).get('genres', []))}"
        for o in shortlist
    )
    prompt = f"RECENTLY WATCHED:\n{chr(10).join(watched)}\n\nCANDIDATES:\n{cand_block}"
    try:
        result = await _agent().run(prompt)
        out: _RankResult = result.output
    except Exception:
        log.warning("recommend_llm_rank_failed", exc_info=True)
        return None, [], {}

    def _next_key(tid: int) -> tuple[int, str] | None:
        q = slots.get(tid)
        return q.pop(0) if q else None

    ordered: list[tuple[int, str]] = []
    for i in out.for_you:
        if i not in valid:
            continue
        k = _next_key(i)
        if k is not None:
            ordered.append(k)
    # Append any candidates the model dropped, preserving the deterministic order.
    seen = set(ordered)
    ordered += [_key(o) for o in shortlist if _key(o) not in seen]
    hero_key = next((k for k in ordered if k[0] == out.hero), None) if out.hero in valid else None
    if hero_key is None:
        hero_key = ordered[0] if ordered else None
    reasons: dict[tuple[int, str], str] = {}
    for r in out.reasons:
        if r.id not in valid or not r.reason or not r.reason.strip():
            continue
        # Best-effort match to the same key the ranker assigned this id in `ordered`.
        match = next((k for k in ordered if k[0] == r.id and k not in reasons), None)
        if match is not None:
            reasons[match] = r.reason.strip()
    return hero_key, ordered, reasons


__all__ = ["build_recommendations"]
