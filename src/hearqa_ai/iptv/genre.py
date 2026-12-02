"""Canonical-genre classification for IPTV groups/categories — the size-aware
LLM lever.

A source can have thousands of channels + tens of thousands of VOD items (you
can NEVER LLM those per-item). But it has only DOZENS of distinct provider GROUP
/ category strings ("DESENHOS 24H", "XXX: ADULTOS", "REDE GLOBO - CAPITAIS", in
any language). So we LLM the small set: each distinct group → one canonical genre
+ is_adult, classified ONCE by the cheapest model (Nova Micro) and cached
GLOBALLY (shared across every user, forever). That gives clean, consistent,
multilingual navigation for ANY source/language, and reliable adult detection —
at a cost that scales with distinct categories (dozens), not items (tens of
thousands).

Deterministic + Unicode-safe normalization still handles the items; this handles
the categories. Mirrors `enrichment/ai_match.py` (Nova Micro + pydantic-ai +
structured output + global cache, best-effort).
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.iptv.adult import is_adult as _kw_is_adult
from hearqa_ai.iptv.cache import get_genre_cache, put_genre_cache
from hearqa_ai.iptv.charset import fold_text
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Fixed, language-agnostic vocabulary. Navigation + filters key off these, never
# the raw provider strings — so two sources in two languages share categories.
GENRE_VOCAB: tuple[str, ...] = (
    "sports", "movies", "series", "kids", "news", "documentary", "entertainment",
    "music", "religious", "local", "international", "adult", "ppv_events", "radio",
    "other",
)
_VALID = frozenset(GENRE_VOCAB)
_BATCH = 40  # groups per LLM call (a source has ~dozens of distinct groups)

# Bumped when the genre VOCAB or the stamping logic changes. The refresh's
# body-hash skip re-stamps a source's channels once when its META genre-version
# is behind this — so an unchanged source still picks up genre improvements.
GENRE_SCHEMA_VERSION = 3  # v3: re-stamp channels to clear stale adult mis-flags
#   v2: group-less channels classify by dominant EPG category
#   v3: paired with GENRE_CACHE_VERSION=2 — an early prompt/model mis-classified
#       some legit brands (e.g. the "TELECINE" movie group) as adult and that
#       verdict was cached globally + stamped onto channel rows. Bumping BOTH
#       versions forces a fresh re-classification (now correct) + a channel
#       re-stamp on the next refresh. General self-heal: no per-brand hardcoding.

_PROMPT = """\
You classify IPTV channel GROUP / category names into ONE canonical genre.
Allowed genres (use EXACTLY one, lowercase): sports, movies, series, kids, news,
documentary, entertainment, music, religious, local, international, adult,
ppv_events, radio, other.

Group names come in ANY language (Portuguese, Spanish, Arabic, Russian, Turkish,
French...). Judge by MEANING, not spelling. Examples:
  "DESENHOS 24H" / "ANIMES" / "INFANTIS" -> kids
  "XXX: ADULTOS" / "+18" / "PORNO" -> adult (is_adult=true)
  "FILMES 24H" / "CINEMA" -> movies ;  "SERIES 24H" -> series
  "NOTICIAS" / "NEWS" -> news ;  "MUSICAIS" / "RADIO TV" -> music or radio
  "REDE GLOBO - CAPITAIS" / "ABERTOS" / "REGIONAIS" -> local
  "ESTADOS UNIDOS" / "PORTUGAL" / "ESPANHA" -> international
  "NFL GAME PASS" / "ESPORTES" / "PREMIERE" -> sports
  "PPV" / pay-per-view one-off events -> ppv_events
  "DOCUMENTARIOS" / "DISCOVERY" -> documentary ;  "RELIGIOSOS" -> religious
Set is_adult=true ONLY for pornographic/explicit-sexual groups (not violence,
not "mature drama"). For each input group return {group, genre, is_adult},
preserving the group string EXACTLY. If unsure, use "entertainment" or "other"."""


class _One(BaseModel):
    group: str = Field(description="the input group string, verbatim")
    genre: str = Field(description="exactly one canonical genre from the allowed list")
    is_adult: bool = Field(default=False)


class _Result(BaseModel):
    items: list[_One]


@lru_cache(maxsize=1)
def _agent() -> Agent:
    settings = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_tier1_model_id),
        system_prompt=_PROMPT,
        output_type=_Result,
        model_settings={"temperature": 0.0},
    )


def _coerce(genre: str | None, raw_group: str, is_adult: bool) -> tuple[str, bool]:
    """Validate the LLM genre against the vocabulary (anti-hallucination) and
    OR-in the keyword adult signal as a floor (never under-flag adult)."""
    g = (genre or "").strip().lower()
    if g not in _VALID:
        g = "other"
    adult = bool(is_adult) or _kw_is_adult(raw_group)
    if adult:
        g = "adult"
    return g, adult


async def _classify_llm(groups: list[str]) -> tuple[dict[str, tuple[str, bool]], set[str]]:
    """One Nova-Micro call per batch → ({raw_group: (genre, is_adult)}, guessed).

    Returns a SECOND value: the groups whose verdict is a fallback, not an answer
    — either the call failed, or it succeeded and simply didn't mention that
    group. The caller must not persist those (see `classify_groups`).

    ⚠️ THIS SPLIT IS THE POINT, and its absence was a live defect. A Bedrock
    timeout used to be indistinguishable from a real verdict: `_coerce(None,...)`
    returns "other", which the caller wrote to the GLOBAL cross-user cache with a
    180-day TTL. Nothing re-tested it — `refresher.py`'s body-hash skip returns
    before re-classifying, and the failure itself stamped `genreVersion`. So a
    transient network blip silently deleted channels from the sports rail
    (`live_now.py` only reads `sports`/`ppv_events`) for every user of that
    provider, permanently.

    That is exactly the TELECINE incident the v2/v3 version bumps above were
    written to clean up — bumps that repair the damage by hand and leave the
    mechanism intact. `epg_s3_store` and `live_now` both already cache ONLY
    success; this was the sole exception.
    """
    out: dict[str, tuple[str, bool]] = {}
    guessed: set[str] = set()
    for i in range(0, len(groups), _BATCH):
        chunk = groups[i:i + _BATCH]
        try:
            result = await _agent().run("GROUPS:\n" + "\n".join(chunk))
            by_group = {o.group: o for o in result.output.items}
        except Exception:
            log.warning("iptv_genre_llm_failed", exc_info=True)
            by_group = {}
        for g in chunk:
            o = by_group.get(g)
            if o is None:
                guessed.add(g)
            out[g] = _coerce(o.genre if o else None, g, o.is_adult if o else False)
    return out, guessed


async def classify_groups_checked(
    raw_groups: list[str],
) -> tuple[dict[str, tuple[str, bool]], int]:
    """`classify_groups`, plus a count of groups that stayed UNRESOLVED.

    ⚠️ THE COUNT EXISTS FOR ONE CALLER, and without it the fix upstream is only
    half a fix. Leaving a failed group uncached is necessary but not sufficient:
    `refresher.py` stamps `genreVersion` after classifying, and its next run
    SKIPS classification entirely while that stamp is current. So a source
    classified during a Bedrock outage would be marked done, never re-ask, and
    keep serving "other" — the cache is clean and the damage is permanent
    anyway. The caller must withhold the stamp when this is non-zero.

    Returns (map, unresolved_count). `unresolved_count == 0` means every group
    got a real answer — from cache or from the model."""
    distinct = [g for g in dict.fromkeys(raw_groups) if g and g.strip()]
    if not distinct:
        return {}, 0
    folded_of = {g: fold_text(g) for g in distinct}
    cached = await get_genre_cache(list(folded_of.values()))

    result: dict[str, tuple[str, bool]] = {}
    todo: list[str] = []
    for g in distinct:
        hit = cached.get(folded_of[g])
        if hit:
            result[g] = (str(hit.get("genre") or "other"), bool(hit.get("isAdult")))
        else:
            todo.append(g)

    if todo:
        fresh, guessed = await _classify_llm(todo)
        result.update(fresh)
        # Persist by folded key (dedup so two raw variants of one folded key write once).
        # ⚠️ NEVER persist a guess. A group the model didn't answer for gets used
        # for THIS response (as "other" — the caller needs some value) but is left
        # UNCACHED, so the next refresh asks again instead of inheriting a
        # 180-day global verdict produced by a timeout. A cache row must record an
        # answer, never the absence of one.
        to_write: dict[str, dict[str, object]] = {}
        for g, (genre, adult) in fresh.items():
            if g in guessed:
                continue
            to_write[folded_of[g]] = {"genre": genre, "isAdult": adult}
        if guessed:
            log.warning(
                "iptv_genre_unresolved", count=len(guessed), total=len(todo),
                sample=sorted(guessed)[:5],
            )
        try:
            if to_write:
                await put_genre_cache(to_write)
        except Exception:
            log.warning("iptv_genre_cache_write_failed", exc_info=True)
        return result, len(guessed)

    return result, 0


async def classify_groups(raw_groups: list[str]) -> dict[str, tuple[str, bool]]:
    """Map each RAW group string → (canonical_genre, is_adult). Global-cache first
    (keyed by folded group), LLM only the uncached residual, then persist. Returns
    a map keyed by the RAW group strings the caller passed in.

    Cheap at any source size: cost scales with DISTINCT groups (dozens), nearly
    all of which are cache hits once any user has seen that provider."""
    result, _ = await classify_groups_checked(raw_groups)
    return result


__all__ = ["GENRE_VOCAB", "classify_groups", "classify_groups_checked"]
