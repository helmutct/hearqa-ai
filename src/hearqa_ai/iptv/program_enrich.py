"""Enrich a LIVE channel's now-playing PROGRAM with movie/series art + synopsis by
pointing the EXISTING VOD TMDB engine at EPG programme titles. Turns a bare-title info
card ("Vingadores: Ultimato") into a poster billboard (poster + synopsis + ★ + year),
in the source's language.

Cheap by construction — the highest-leverage enrichment for the least cost:
  • ``enrichment.service.enrich`` is GLOBALLY cached by title (+ a NEGATIVE cache for
    non-matches like news/sport/channel-names), so a title resolves AT MOST ONCE
    platform-wide and a non-movie title is cheaply remembered as no-match. Cost scales
    with DISTINCT titles, not channels × refreshes × users.
  • NO new LLM on the common path: the matcher's deterministic TMDB title+year search
    resolves real movie/series titles with zero AI; the cached ``ai_judge`` fires only on
    the hard tail. Mojibake is already repaired at ingest (charset.decode_feed), no AI.
  • Region selects the TMDB language (BR→pt-BR …) so the synopsis comes back localized.

Served LAZILY, one title at a time, when the user RESTS on a channel — so the guide
never blocks on enrichment and only titles the user actually looks at get resolved.
"""

from __future__ import annotations

import logging
from typing import Any

from hearqa_ai.enrichment.service import enrich

log = logging.getLogger(__name__)

# App-locale → a default TMDB region, for sources that didn't record their own country.
# This is what keeps enrichment INTERNATIONAL: a region-less source localizes to the
# USER's app language anywhere on Earth, never to one hardcoded market. The source's own
# country always wins (it's the content's real region); this is only the fallback.
_LOCALE_REGION = {
    "en": "US", "pt": "BR", "es": "ES", "hi": "IN", "ja": "JP", "ko": "KR", "fr": "FR", "de": "DE",
}


def region_for(country: str | None, locale: str | None) -> str | None:
    """The TMDB region for matching + localized synopsis: the SOURCE's country (the
    content's real region) when known, else the USER's app locale mapped to a region,
    else None (the engine then uses its neutral en-US). Never hardcodes a single market."""
    if country and country.strip():
        return country.strip().upper()
    loc = (locale or "").strip().lower()[:2]
    return _LOCALE_REGION.get(loc)


def _slim(e: Any) -> dict[str, Any]:
    """A small projection of TitleEnrichment for the info hero (poster billboard)."""
    return {
        "tmdb_id": int(e.tmdb_id),
        "media_type": str(e.media_type or ""),
        "title": str(e.title or ""),
        "poster": e.poster or None,
        "backdrop": e.backdrop or None,
        "year": e.year or None,
        "rating": float(e.rating) if e.rating is not None else None,
        "age_rating": e.age_rating or None,
        "genres": list(e.genres or [])[:3],
        "overview": e.overview or None,
        "runtime": int(e.runtime) if e.runtime else None,
    }


async def enrich_program_title(title: str, region: str | None) -> dict[str, Any] | None:
    """Resolve ONE now-playing programme title to its TMDB art + synopsis, or None if it
    isn't a movie/series (news, talk, sport, a channel-name loop). Globally cached +
    negative-cached by the underlying engine; best-effort (never raises)."""
    t = (title or "").strip()
    if not t:
        return None
    try:
        # region may be None → the engine uses its neutral en-US default (NOT BR).
        #
        # ⚠️ `skip_embed=True` TIRA UM LLM DO CAMINHO DE LEITURA. Sem ele,
        # `enrich` chama `ensure_title_embed` → `cinematic_profile.get_or_make`,
        # que é uma chamada de modelo, numa requisição em que o usuário está
        # parado num canal esperando o card aparecer.
        #
        # E o card não usa nada disso: `_slim` (acima) projeta 11 campos do
        # TMDB — pôster, sinopse, nota, gêneros — e nenhum vem do perfil
        # cinematográfico, que existe só para "More like this"
        # (`service.py`: "powers the More-like-this rail"). O trabalho era
        # pago e descartado.
        #
        # O perfil continua sendo gerado onde pertence: a varredura de
        # `enrich-due` (a cada 3 h) faz o backfill sem ninguém esperando.
        e = await enrich(t, region=region, skip_embed=True)
    except Exception:
        log.debug("program_enrich_failed", exc_info=True)
        return None
    # Require a real identity AND something worth showing (a poster or a synopsis), so a
    # weak/none match never replaces the honest EPG title with an empty card.
    if e and getattr(e, "tmdb_id", None) and (e.poster or e.overview):
        return _slim(e)
    return None
