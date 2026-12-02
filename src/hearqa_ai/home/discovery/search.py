"""Parallel multi-provider search for Home-mode discovery."""

from __future__ import annotations

import asyncio
import random
import re
import statistics
import time
from collections.abc import Awaitable
from typing import Any

from hearqa_ai.home.discovery import (
    e_musica,
    identity,
    relevance,
    song_key,
    song_store,
    verify,
)
from hearqa_ai.home.discovery.funil import passo
from hearqa_ai.home.discovery.query import (
    _drop_dangling_connector,
    _drop_orphan_collective,
    _fanout_query,
    _readings_for,
)
from hearqa_ai.home.discovery.query import (
    strip_artist as _strip_artist,
)
from hearqa_ai.home.discovery.search_cache import read_cached, write_cached
from hearqa_ai.home.discovery.version_kind import _classify_version
from hearqa_ai.home.providers import (
    resolve_youtube_ref,
    search_jamendo,
    search_youtube,
)
from hearqa_ai.home.providers.lastfm import (
    cached_canonical_artist,
    canonical_artist,
    performs_track,
)
from hearqa_ai.home.providers.youtube import (
    YOUTUBE_PROVIDER,
    enrich_videos,
)
from hearqa_ai.home.providers.youtube import (
    is_unavailable as youtube_unavailable,
)
from hearqa_ai.home.providers.youtube_oembed import filter_embeddable
from hearqa_ai.home.schemas import MediaEnvelope, MediaKind
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


_VERSION_LADDER = {
    "official_video": 1.0,
    "unknown": 0.72,         # a normal upload — assumed video-capable
    "audio_only": 0.70,      # a generic "(Audio)" upload — static image
    "official_audio": 0.80,  # official but static ("- Topic"/VEVO audio); lifted by the channel boost
    "lyric_video": 0.68,     # semi-static text-over-image
}


_DERIVATIVE_RX = re.compile(
    r"[\(\[\-–—]\s*[^\)\]]{0,30}?"
    r"\b(?:remix|rmx|bootleg|mashup|"
    r"cover|tribute|karaoke|instrumental|playback|"
    r"live|ao\s?vivo|en\s?vivo|en\s?directo|"
    r"acoustic|ac[uú]stico|unplugged|"
    r"sped\s?up|slowed|reverb|nightcore|8d\s?audio|"
    r"reaction|tutorial|lesson|"
    r"extended|radio\s?edit)\b",
    re.IGNORECASE,
)
_DERIVATIVE_PENALTY = 0.80

# How many readings get a track-key lookup. Each is one cached DynamoDB read,
# so this is cheap but not free, and the readings list is confidence-ordered —
# the useful ones are at the front.
_MAX_TRACK_KEY_READINGS = 3

_WRONG_PERFORMER_PENALTY = 0.60

_COVER_RX = re.compile(
    # A suffix tag: "Song (Cover)", "Song [Karaoke]", "Song - Tribute Band".
    r"[\(\[\-–—]\s*[^\)\]]{0,30}?\b(?:cover|tribute|karaoke)\b"
    # An explicit credit: "covered by X", "cover version".
    r"|\bcover(?:ed)?\s+by\b"
    r"|\b(?:cover|tribute|karaoke)\s+version\b",
    re.IGNORECASE,
)

_COVER_ASK_RX = re.compile(r"\b(?:cover|tribute|karaoke|remix|live|acoustic)\b", re.IGNORECASE)

_UNTRUSTWORTHY_RX = re.compile(
    r"\b(?:y?2?mate|ytmp3|savefrom|snapsave|4kdownload|clipconverter|flvto)\b"
    r"|\bpar[oó]d(?:y|ia|ie)\s+(?:of|de|do|da)\b"
    r"|[\(\[][^\)\]]{0,20}\bpar[oó]d(?:y|ia|ie)\b"
    r"|\b(?:downloaded?|ripped)\s+from\b"
    r"|[\(\[]\s*\d+[.,]?\d*\s*[MK]B\s*[\)\]]"
    r"|\bdownload\b[^\n]{0,40}\bmp\s?3?\b"
    r"|\bmp\s?3?\b[^\n]{0,20}\b(?:gratis|gr[aá]tis|free|descargar)\b",
    re.IGNORECASE,
)

# Multiplied, not subtracted, so it survives the version/channel boosts a
# polished rip also collects. 0.25 pushes it below any genuine result while
# leaving it reachable if it is genuinely all that exists.
_UNTRUSTWORTHY_PENALTY = 0.25


_UNCERTAIN_RX = re.compile(
    r"\b(?:remix|instrumental|acapella|live|cover|acoustic|karaoke|"
    r"edit|version|mix|tribute|sped|slowed|reverb|mashup)\b",
    re.IGNORECASE,
)


# A match good enough to trust without asking the model. Above this the
# query is essentially fully accounted for by the title/channel; below it
# something the user said is unexplained.
_CONFIDENT_MATCH = 0.75


def _needs_verification(
    query: str, winner: MediaEnvelope, match: float | None = None
) -> bool:
    """Are the deterministic rules uncertain about this winner?"""
    title = winner.title or ""
    if not title:
        return False
    if _UNCERTAIN_RX.search(title) and not _UNCERTAIN_RX.search(query or ""):
        return True
    if _COVER_ASK_RX.search(query or ""):
        return False
    return match is not None and match < _CONFIDENT_MATCH


async def _channel_disagrees_with_attribution(query: str, winner: MediaEnvelope) -> bool:
    """True when the winning channel is not who we believe performs this song."""
    channel = _MATCH_SUFFIX_RX.sub("", winner.subtitle or "").strip()
    if not channel:
        return False
    try:
        truth = await cached_canonical_artist(query)
    except Exception as exc:  # never let this break search
        log.debug("home_channel_attribution_failed", error=str(exc))
        return False
    if not truth:
        return False
    return not _artists_match(channel, truth)


def _looks_untrustworthy(title: str | None) -> bool:
    """True for a rip or a parody — an upload masquerading as the recording."""
    return bool(title) and bool(_UNTRUSTWORTHY_RX.search(title or ""))


_PARTIAL_RX = re.compile(
    r"[\(\[\-–—]\s*[^\)\]]{0,24}?"
    r"\b(?:preview|snippet|excerpt|teaser|clip|trailer|sample|"
    r"first\s+\d+\s+seconds|\d+\s*(?:sec|second)s?\s+preview)\b"
    r"|\b(?:multi-?tracks?|stems?\s+(?:only|pack|download)|"
    r"(?:vocals?|drums?|bass|guitar)\s+only|"
    r"(?:isolated|a\s?cappella|acapella)\s+(?:vocals?|track|stem))\b",
    re.IGNORECASE,
)


def _is_partial(envelope: MediaEnvelope) -> bool:
    """Is this a fragment rather than the whole recording?"""
    dur = envelope.durationSeconds
    if isinstance(dur, (int, float)) and 0 < dur < SHORT_MAX_SECONDS:
        return True
    return bool(_PARTIAL_RX.search(envelope.title or ""))

_EVENT_PERFORMANCE_RX = re.compile(
    r"(?:@|\bat\s+the\b|\bao\s+vivo\s+n[oa]\b)\s*\S",
    re.IGNORECASE,
)


_RELIABLE_ADAPTERS = frozenset({"youtube", "direct"})

_PROVIDER_FETCH = 25
# How many ranked candidates to persist in the shared cache (>= any caller limit;
# PlayRequest/radio cap limit at 30).
_CACHE_POOL = 30

_AUTOPLAY_FLOOR = 0.35

_RELEVANCIA_DO_ALVO = 0.8

# Kept as the shadow-log field name so existing log queries keep working.
_SHADOW_AUTOPLAY_FLOOR = _AUTOPLAY_FLOOR

_REMEMBER_FLOOR = 0.90


_NON_MUSIC_CATEGORY_PENALTY = 0.40  # categoryId != "10" (Music) → reaction/comedy/doc/edu
#: Reexportado de `e_musica`, a ÚNICA definição. Estava declarado aqui E em
#: `harvest.py` — duas cópias da mesma constante, que é como duas regras para a
#: mesma pergunta começam a divergir.
_MUSIC_CATEGORY = e_musica.MUSIC_CATEGORY
_NON_MUSIC_CATEGORIES = frozenset({
    "2",   # Autos & Vehicles
    "15",  # Pets & Animals
    "17",  # Sports
    "19",  # Travel & Events
    "20",  # Gaming
    "23",  # Comedy
    "25",  # News & Politics
    "26",  # Howto & Style
    "27",  # Education
    "28",  # Science & Technology
    "29",  # Nonprofits & Activism
})
#: Reexportado de `e_musica`, a ÚNICA definição desta constante — a regra que
#: a lê mora em L0, onde `station_pool` também alcança.
SHORT_MAX_SECONDS = e_musica.SHORT_MAX_SECONDS
_SHORT_PENALTY = 0.25
LONG_MIN_SECONDS = e_musica.LONG_MIN_SECONDS
_LONG_PENALTY = 0.45


# The same three conventions in the languages this catalogue actually contains.
#
# `_classify_version` e os padroes que ele le moram em `version_kind.py`.


_OFFICIAL_CHANNEL_BOOST = 1.30   # VEVO — posts real official VIDEO clips
_LIKELY_OFFICIAL_BOOST = 1.12    # channelTitle contains "official"
_TOPIC_AUDIO_BOOST = 1.12


def _channel_official_boost(subtitle: str | None) -> tuple[float, bool]:
    """`(multiplier, is_confirmed_official)` read from the YouTube channel name."""
    ch = (subtitle or "").strip().lower()
    if not ch:
        return 1.0, False
    # "- Topic" = static official AUDIO → modest boost (a video of the same song
    # must still win); VEVO = real official VIDEO → full boost.
    if ch.endswith("- topic") or ch.endswith("-topic"):
        return _TOPIC_AUDIO_BOOST, True
    if ch.endswith("vevo"):
        return _OFFICIAL_CHANNEL_BOOST, True
    if "official" in ch:
        return _LIKELY_OFFICIAL_BOOST, True
    return 1.0, False


def is_low_quality_track(envelope: MediaEnvelope) -> bool:
    """True for results a continuous music STATION should DROP outright."""
    return not e_musica.e_faixa_tocavel(
        is_live=envelope.isLive, duration_seconds=envelope.durationSeconds
    )
_ENTITY_STRONG_BOOST = 1.40   # query == channel name OR the "Artist -" title prefix
_ENTITY_WEAK_BOOST = 1.15     # all query tokens appear somewhere in the title

_MATCH_SUFFIX_RX = re.compile(
    r"\s*(?:-\s*topic|vevo|official|music|channel|tv|hd)\s*$", re.IGNORECASE
)
_LEADING_ARTICLE_RX = re.compile(
    r"^(?:the|a|an|los|las|el|la|le|les|o|os|as|um|uma)\s+", re.IGNORECASE
)
_NON_ALNUM_RX = re.compile(r"[^\w\s]", re.UNICODE)


def _norm_tokens(text: str) -> list[str]:
    """Tokens for MATCHING: accent-folded, punctuation stripped, single-spaced."""
    folded = identity.normalise(text or "")
    t = _NON_ALNUM_RX.sub(" ", folded).strip()
    t = _LEADING_ARTICLE_RX.sub("", t)
    return [w for w in t.split() if w]


def _entity_match_boost(query: str, envelope: MediaEnvelope) -> float:
    """BOOST-ONLY multiplier (>= 1.0) when the result is clearly BY the entity the listener named."""
    q_tokens = _norm_tokens(query)
    if not q_tokens:
        return 1.0
    q_set = set(q_tokens)
    q_join = "".join(q_tokens)

    ch_tokens = _norm_tokens(_MATCH_SUFFIX_RX.sub("", envelope.subtitle or ""))
    title = envelope.title or ""
    artist_prefix = title.split(" - ", 1)[0] if " - " in title else ""
    ap_tokens = _norm_tokens(artist_prefix)

    # STRONG: every query token IS the channel name, or the "Artist -" title prefix.
    if ch_tokens and q_set.issubset(set(ch_tokens)):
        return _ENTITY_STRONG_BOOST
    if ap_tokens and q_set.issubset(set(ap_tokens)):
        return _ENTITY_STRONG_BOOST
    # STRONG (de-spaced): concatenated channels (RollingStonesVEVO) lose the split.
    if len(q_join) >= 6 and (q_join in "".join(ch_tokens) or q_join in "".join(ap_tokens)):
        return _ENTITY_STRONG_BOOST
    # WEAK: all query tokens appear somewhere in the full title (covers feat./live
    #       and "Artist - Song" where the artist isn't a clean prefix). Uniform on
    #       every legit result for a song-title query, so it never reorders them.
    if q_set.issubset(set(_norm_tokens(title))):
        return _ENTITY_WEAK_BOOST
    return 1.0


def _score_envelope(
    envelope: MediaEnvelope,
    hinted_kind: MediaKind | None,
    query: str = "",
    enrich: dict | None = None,
) -> float:
    """Per-envelope score. Higher = preferred for auto-play."""
    score = 1.0

    # Public-domain content gets a small boost since it's the highest-
    # value licensing posture for HearQA.
    if envelope.reason and "public domain" in envelope.reason.lower():
        score += 0.15

    if hinted_kind:
        if envelope.kind == hinted_kind:
            score += 0.20
        else:
            score *= 0.5

    # Music scoring — STRUCTURAL + enrichment signals, no open-ended keyword lists.
    if envelope.kind == "music":
        title = envelope.title or ""
        version = _classify_version(title)
        ch = (envelope.subtitle or "").strip().lower()
        if (ch.endswith("- topic") or ch.endswith("-topic")) and version in ("unknown", "audio_only"):
            version = "official_audio"
        score *= _VERSION_LADDER.get(version, _VERSION_LADDER["unknown"])
        envelope.version = version

        # Prefer OFFICIAL artist channels (VEVO / "- Topic" / "Official") — the
        # most reliable "real artist, not a fan upload" signal, free from the
        # channel name already in `subtitle`. Light up the result badge too.
        boost, official = _channel_official_boost(envelope.subtitle)
        score *= boost
        if official and (not envelope.reason or envelope.reason == "YouTube"):
            envelope.reason = "Official channel"

        if enrich:
            cat = enrich.get("categoryId")
            if cat and cat != _MUSIC_CATEGORY:
                score *= _NON_MUSIC_CATEGORY_PENALTY
            dur = enrich.get("durationSeconds")
            if isinstance(dur, (int, float)) and dur > 0:
                if dur < SHORT_MAX_SECONDS:
                    score *= _SHORT_PENALTY
                elif dur > LONG_MIN_SECONDS:
                    score *= _LONG_PENALTY

        score *= _entity_match_boost(query, envelope)

        q_text = query or ""
        is_derivative = _DERIVATIVE_RX.search(title) and not _DERIVATIVE_RX.search(q_text)
        is_event = _EVENT_PERFORMANCE_RX.search(title) and not _EVENT_PERFORMANCE_RX.search(q_text)
        if is_derivative or is_event:
            score *= _DERIVATIVE_PENALTY

        canonical = (enrich or {}).get("canonicalArtist") if enrich else None
        if canonical and not _COVER_ASK_RX.search(q_text):
            ctoks = set(_norm_tokens(canonical))
            hay = set(_norm_tokens(_MATCH_SUFFIX_RX.sub("", envelope.subtitle or "")))
            # Substring fallback for concatenated channels (acdcVEVO).
            joined = "".join(sorted(hay))
            if ctoks and not (ctoks & hay) and "".join(sorted(ctoks)) not in joined:
                score *= _WRONG_PERFORMER_PENALTY

    if envelope.kind == "music" and _looks_untrustworthy(envelope.title):
        score *= _UNTRUSTWORTHY_PENALTY

    if envelope.adapter in _RELIABLE_ADAPTERS:
        score += 0.12
    if envelope.src.lower().startswith("http://") and envelope.adapter != "youtube":
        score -= 0.25

    return score


_SONG_NOISE_RX = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_SONG_TAIL_RX = re.compile(
    r"\b(official|video|audio|lyrics?|hd|4k|mv|remaster\w*|feat\.?|ft\.?|prod\.?)\b",
    re.IGNORECASE,
)


def _is_cover(title: str, query: str) -> bool:
    """Is this explicitly labelled as someone else performing the song?"""
    if not title:
        return False
    if _COVER_ASK_RX.search(query or ""):
        return False
    return bool(_COVER_RX.search(title))


def _ambiguous_pair(
    query: str,
    hinted_kind: MediaKind | None,
    a: MediaEnvelope,
    b: MediaEnvelope,
) -> bool:
    """Is a quality tie between these two a REAL ambiguity worth asking about?"""
    if hinted_kind != "music" or not query:
        return True
    if relevance.looks_open_ended(query):
        return False
    ra = _best_relevance(query, a)
    rb = _best_relevance(query, b)
    # One is a materially better match — no choice to make.
    if abs(ra - rb) >= 0.15:
        return False
    # Both answer the ask completely — any of them is correct.
    if ra >= 0.95 and rb >= 0.95:
        return False
    return True


def _titulo_para_ler(nome_musica: str, titulo_bruto: str, artista: str) -> str:
    """O título como o ouvinte deve LER, a partir da linha guardada."""
    if nome_musica.strip():
        return nome_musica.strip()
    limpo = identity.clean_display_title(titulo_bruto)
    chave_artista = identity.artist_key(artista)
    if chave_artista and " - " in limpo:
        prefixo, _, resto = limpo.partition(" - ")
        if resto.strip() and identity.artist_key(prefixo) == chave_artista:
            return resto.strip()
    return limpo or titulo_bruto


def envelope_from_stored_song(row: dict) -> MediaEnvelope:
    """Rebuild a playable envelope from a stored song candidate — no provider call."""
    duration = row.get("durationSeconds")
    return MediaEnvelope(
        id=f"yt-{row['videoId']}",
        kind="music",
        adapter="youtube",
        title=_titulo_para_ler(
            str(row.get("nomeMusica") or ""),
            str(row.get("title") or ""),
            str(row.get("artist") or ""),
        ),
        subtitle=str(
            row.get("nomeArtista") or row.get("artist") or ""
        ) or None,
        artwork=f"https://i.ytimg.com/vi/{row['videoId']}/hqdefault.jpg",
        src=str(row["videoId"]),
        durationSeconds=float(duration) if duration else None,
        isLive=False,
        provider=YOUTUBE_PROVIDER,
    )


def _best_relevance(query: str, winner: MediaEnvelope) -> float:
    """Relevance of the winner to the best READING of the query."""
    best = relevance.relevance_of(query, winner).score
    try:
        for reading in _readings_for(query, None):
            if reading == query:
                continue
            best = max(best, relevance.relevance_of(reading, winner).score)
    except Exception as exc:  # pragma: no cover — defensive
        log.debug("home_best_relevance_failed", error=str(exc))
    return best


_DURATION_OUTLIER_FRACTION = 0.08
_DURATION_OUTLIER_FLOOR_SECONDS = 20.0

# What an outlier keeps. A DEMOTION, never a filter — the same rule the rest of
# this module follows, because a live cut is a legitimate thing to want and a
# thin catalogue may hold nothing else. It only stops being the default pick.
_DURATION_OUTLIER_FACTOR = 0.55

_DURATION_TIE_EPSILON = 1e-9

_DURATION_MIN_SWAP_SECONDS = 5.0

_DURATION_CONSENSUS_FRACTION = 0.5


def _break_duration_ties(
    scored: list[tuple[MediaEnvelope, float]],
    query: str = "",
) -> list[tuple[MediaEnvelope, float]]:
    """Among candidates the ranker rates EQUALLY, prefer the consensus length."""
    if relevance.looks_open_ended(query):
        return scored

    durations = [
        float(e.durationSeconds)
        for e, _ in scored
        if e.durationSeconds and e.durationSeconds > 0
    ]
    if len(durations) < 3:
        return scored

    median = statistics.median(durations)
    if median <= 0:
        return scored

    tolerance = max(
        _DURATION_OUTLIER_FLOOR_SECONDS, median * _DURATION_OUTLIER_FRACTION
    )
    agreeing = sum(1 for d in durations if abs(d - median) <= tolerance)
    if agreeing < len(durations) * _DURATION_CONSENSUS_FRACTION:
        return scored

    best = max((sc for _, sc in scored), default=0.0)
    tied = [(e, sc) for e, sc in scored if sc >= best - _DURATION_TIE_EPSILON]
    if len(tied) < 2:
        return scored

    if abs(float(tied[0][0].durationSeconds or 0) - median) < _DURATION_MIN_SWAP_SECONDS:
        return scored

    # An unknown duration sorts LAST among the tied rows rather than being
    # dropped: `float(None or 0)` is furthest from any real median, which is
    # the honest ordering for a row we failed to measure.
    tied.sort(key=lambda pair: abs(float(pair[0].durationSeconds or 0) - median))
    rest = [(e, sc) for e, sc in scored if sc < best - _DURATION_TIE_EPSILON]
    log.info(
        "rank_duration_tiebreak",
        median=round(median), tied=len(tied), of=len(scored),
    )
    return tied + rest


def _rank(
    results: list[MediaEnvelope],
    hinted_kind: MediaKind | None,
    limit: int,
    query: str = "",
    enrich: dict | None = None,
) -> tuple[MediaEnvelope | None, list[MediaEnvelope]]:
    if not results:
        return None, []
    enrich = enrich or {}
    scored = [
        (envelope, _score_envelope(envelope, hinted_kind, query, enrich.get(envelope.src)))
        for envelope in results
    ]
    scored = _break_duration_ties(scored, query)
    scored.sort(key=lambda pair: pair[1], reverse=True)
    # Collapse same-song duplicates (music) — keep the highest-scored upload per
    # song (iterating in descending score order means the first seen IS the best).
    deduped: list[tuple[MediaEnvelope, float]] = []
    seen_songs: set[str] = set()
    for envelope, s in scored:
        if envelope.kind == "music":
            k = identity.song_key(envelope.subtitle or "", envelope.title or "")
            if k:
                if k in seen_songs:
                    continue
                seen_songs.add(k)
        deduped.append((envelope, s))
    if hinted_kind == "music" and query and not relevance.looks_open_ended(query):
        def _order(pair: tuple[MediaEnvelope, float]) -> tuple:
            env, quality = pair
            title = env.title or ""
            _boost, official = _channel_official_boost(env.subtitle)

            info = enrich.get(env.src) or {}
            canonical = info.get("canonicalArtist")
            if canonical:
                ctoks = set(_norm_tokens(canonical))
                hay = set(_norm_tokens(_MATCH_SUFFIX_RX.sub("", env.subtitle or "")))
                joined = "".join(sorted(hay))
                is_the_artist = bool(ctoks) and (
                    bool(ctoks & hay)
                    or "".join(sorted(ctoks)) in joined
                )
                official = is_the_artist
            is_cover = _is_cover(title, query)
            untrusted = _looks_untrustworthy(title)
            derivative = bool(_DERIVATIVE_RX.search(title)) and not _DERIVATIVE_RX.search(query or "")
            rel = relevance.relevance_of(query, env)
            return (
                0 if (is_cover or untrusted or derivative) else 1,
                round(rel.score, 1),
                # Official next: among equally-matching results the artist's
                # own upload always wins.
                1 if official else 0,
                quality,
            )

        deduped.sort(key=_order, reverse=True)


    if hinted_kind == "music":
        music_only = [p for p in deduped if p[0].kind == "music"]
        if music_only:
            deduped = music_only
        playable = [p for p in deduped if not _is_partial(p[0])]
        if playable:
            deduped = playable
        else:
            # Everything we found is a fragment — offer, never auto-play.
            _log_relevance_shadow(query, hinted_kind, deduped, auto_played=False)
            log.info("home_all_results_partial", query=query[:60])
            return None, [pair[0] for pair in deduped[:limit]]

    winner = deduped[0][0]

    tie = len(deduped) > 1 and deduped[1][1] >= deduped[0][1] * 0.95
    if tie and _ambiguous_pair(query, hinted_kind, deduped[0][0], deduped[1][0]):
        _log_relevance_shadow(query, hinted_kind, deduped, auto_played=False)
        return None, [pair[0] for pair in deduped[:limit]]

    if (
        hinted_kind == "music"
        and query
        and not relevance.looks_open_ended(query)
        and _best_relevance(query, winner) < _AUTOPLAY_FLOOR
    ):
        _log_relevance_shadow(query, hinted_kind, deduped, auto_played=False)
        log.info(
            "home_relevance_blocked",
            query=query[:60],
            winner=(winner.title or "")[:60],
            relevance=round(relevance.relevance_of(query, winner).score, 3),
            floor=_AUTOPLAY_FLOOR,
        )
        # Hand back what we found so the user can pick. They are below the
        # bar for PLAYING unasked, not below the bar for being shown — a
        # wrong card costs a glance, a wrong autoplay costs trust.
        return None, [pair[0] for pair in deduped[:limit]]

    candidates = [pair[0] for pair in deduped[1:limit]]
    _log_relevance_shadow(query, hinted_kind, deduped, auto_played=True)
    return winner, candidates


def _log_relevance_shadow(
    query: str,
    hinted_kind: MediaKind | None,
    deduped: list[tuple[MediaEnvelope, float]],
    *,
    auto_played: bool,
) -> None:
    """SHADOW MODE — measure the relevance gate without enforcing it."""
    if hinted_kind != "music" or not query or not deduped:
        return
    if relevance.looks_open_ended(query):
        return
    try:
        top_rel = relevance.relevance_of(query, deduped[0][0])
        runner_rel = (
            relevance.relevance_of(query, deduped[1][0]).score
            if len(deduped) > 1
            else 0.0
        )
        log.info(
            "home_relevance_shadow",
            query=query[:60],
            top_title=(deduped[0][0].title or "")[:60],
            top_relevance=round(top_rel.score, 3),
            top_tier=top_rel.tier,
            top_coverage=round(top_rel.coverage, 3),
            runner_relevance=round(runner_rel, 3),
            relevance_margin=round(top_rel.score - runner_rel, 3),
            quality_score=round(deduped[0][1], 3),
            auto_played=auto_played,
            # The proposed policy, evaluated but NOT applied.
            would_block=auto_played and top_rel.score < _SHADOW_AUTOPLAY_FLOOR,
        )
    except Exception as exc:  # pragma: no cover — instrumentation only
        log.debug("home_relevance_shadow_failed", error=str(exc))


_REVERIFY_AFTER_SECONDS = 30 * 86400

_REVERIFY_REPLACE_RATIO = 1.3

# Bounds concurrent background re-checks so a burst of indexed queries cannot
# fan out into an unbounded pile of searches (and quota).
_REVERIFY_SEMAPHORE = asyncio.Semaphore(2)




async def _find_all(
    query: str,
    *,
    hinted_kind: MediaKind | None = None,
    country: str | None = None,
    limit: int = 12,
    user_sub: str | None = None,
    lang: str | None = None,
    alternatives: list[str] | None = None,
    llm_alternatives: list[str] | None = None,
    want_choices: bool = False,
    exclude: list[str] | None = None,
    interactive: bool = True,
    published_within_days: int | None = None,
    seed_is_artist: bool = False,
    #: `(artista, título)` quando o chamador CONSTRUIU esta consulta a partir
    #: de um alvo conhecido. A escrita usa isto em vez de tentar redescobrir a
    #: atribuição a partir da string — ver `_dual_write_song` abaixo.
    atribuicao: tuple[str, str] | None = None,
) -> tuple[MediaEnvelope | None, list[MediaEnvelope]]:
    """Run every provider in parallel, dedup, rank, return (winner, candidates).

    Até 2026-12 havia um ATALHO antes de tudo isto: um modo "só os canais do
    próprio usuário" desviava a busca e devolvia sem passar por provedor, dedup
    ou ranking. Saiu em 2026-12 com as fontes de vídeo do usuário — agora todo
    chamador percorre o mesmo caminho, que é o que o mapa descreve.
    """
    # A pasted YouTube link is an explicit "play exactly this" — the reliable
    # path for content auto-discovery can't surface (e.g. a CazéTV live URL).
    direct = await resolve_youtube_ref(query)
    if direct is not None:
        log.info("home_discovery_youtube_ref", video_id=direct.src, is_live=direct.isLive)
        return direct, []

    # ⚠️ ESTA EXCLUSÃO PERDEU A RAZÃO, e sobra como custo. Ela existia porque
    # um `live_tv` de um usuário logado desviava para as fontes de vídeo DELE:
    # o resultado era por-usuário e não podia entrar num cache cross-user. Essas
    # fontes saíram em 2026-12 — hoje `live_tv` só devolve o catálogo curado de
    # canais 24/7 gratuitos (`providers/live_channels`), que é igual para todos.
    #
    # NÃO FOI REMOVIDA AQUI porque tirá-la é uma mudança de ESCRITA (passa a
    # gravar pool e cache para `live_tv`), e escrita decide o estoque de todos:
    # precisa de medição antes/depois, não de uma limpeza de comentário. O que
    # ela custa hoje: todo pedido de TV ao vivo gasta busca e não é cacheado.
    cacheable = not (hinted_kind == "live_tv" and user_sub)

    rejected = {s for s in (exclude or []) if s}

    if hinted_kind == "music" and cacheable and not rejected:
        merged = await _merged_lookup(
            query,
            alternatives,
            llm_alternatives,
            want_choices=want_choices,
            # Only for demoting what this listener JUST heard. Never written
            # anywhere — see `_artist_pick`.
            user_sub=user_sub,
        )
        if merged is not None:
            return merged


    # The 1h ranked fan-out cache. Reached only when the index above misses,
    # so it can no longer overrule a verified attribution — it now answers
    # the queries the index has nothing to say about, which is what it is for.
    if cacheable and not rejected:
        cached = await read_cached(query, hinted_kind, country, lang, published_within_days)
        if cached is not None:
            log.info("home_discovery_cache_hit", query=query[:40])
            c_winner, c_candidates = cached
            return c_winner, c_candidates[:limit]



    search_query = _fanout_query(query, alternatives, llm_alternatives)
    if search_query != query:
        log.info("home_discovery_query_rewritten", original=query[:40], searched=search_query[:40])

    awaitables: list[Awaitable[list[MediaEnvelope]]] = [
        search_youtube(search_query, limit=_PROVIDER_FETCH, country=country, music_only=(hinted_kind == "music"), lang=lang, interactive=interactive, published_within_days=published_within_days),
    ]

    if not seed_is_artist:
        awaitables.append(
            search_jamendo(search_query, limit=_PROVIDER_FETCH, country=country)
        )

    # Um `hinted_kind == "live_tv"` acrescentava aqui as fontes de vídeo do
    # próprio usuário. Saíram em 2026-12: TV ao vivo agora só existe pelo que
    # os provedores livres devolvem.
    log.info("home_discovery_fanout", query=query[:40], providers=len(awaitables))
    gathered = await asyncio.gather(*awaitables, return_exceptions=True)

    flat: list[MediaEnvelope] = []
    seen_ids: set[str] = set()
    for outcome in gathered:
        if isinstance(outcome, BaseException):
            log.error("provider_failed", error=str(outcome))
            continue
        for envelope in outcome:
            if envelope.id in seen_ids:
                continue
            seen_ids.add(envelope.id)
            flat.append(envelope)

    flat = await filter_embeddable(flat)

    if rejected:
        before = len(flat)
        flat = [e for e in flat if e.src not in rejected]
        log.info(
            "home_discovery_excluded",
            query=query[:40], rejected=len(rejected), dropped=before - len(flat),
        )

    yt_ids = [e.src for e in flat if e.adapter == "youtube" and e.src]
    enrich: dict[str, dict] = await enrich_videos(yt_ids) if yt_ids else {}

    if hinted_kind == "music" and query and not relevance.looks_open_ended(query):
        try:
            canonical = await canonical_artist(query)
        except Exception as exc:  # attribution is a bonus, never a blocker
            log.warning("canonical_artist_failed", query=query[:40], error=str(exc))
            canonical = None
        if canonical:
            for e in flat:
                if e.src:
                    enrich.setdefault(e.src, {})["canonicalArtist"] = canonical
    for e in flat:
        info = enrich.get(e.src) if e.adapter == "youtube" else None
        if info and info.get("durationSeconds") is not None:
            e.durationSeconds = float(info["durationSeconds"])
    if hinted_kind == "music" and enrich:
        kept = [
            e for e in flat
            if not (e.adapter == "youtube"
                    and (enrich.get(e.src) or {}).get("categoryId") in _NON_MUSIC_CATEGORIES)
        ]
        if kept:
            flat = kept

    pool_winner, pool_candidates = _rank(flat, hinted_kind, _CACHE_POOL, query, enrich)

    if pool_winner is not None and hinted_kind == "music" and not relevance.looks_open_ended(query):
        if _needs_verification(query, pool_winner, relevance.relevance_of(query, pool_winner).score) \
                or await _channel_disagrees_with_attribution(query, pool_winner):
            verified, answered = await verify.pick_best(query, [pool_winner, *pool_candidates])
            rules_also_doubt = bool(_DERIVATIVE_RX.search(pool_winner.title or "")) or (
                relevance.relevance_of(query, pool_winner).score < _CONFIDENT_MATCH
            )
            if answered and verified is None and rules_also_doubt:
                log.info(
                    "home_verify_rejected_all",
                    query=query[:60],
                    was=(pool_winner.title or "")[:50],
                )
                pool_candidates = [pool_winner, *pool_candidates]
                pool_winner = None
            elif verified is not None and verified is not pool_winner:
                log.info(
                    "home_verify_overrode",
                    query=query[:60],
                    was=(pool_winner.title or "")[:50],
                    now=(verified.title or "")[:50],
                )
                pool_candidates = [pool_winner] + [
                    c for c in pool_candidates if c is not verified
                ]
                pool_winner = verified
    if cacheable:
        degraded = youtube_unavailable()
        if rejected:
            log.info("home_discovery_cache_skipped_excluded", query=query[:40])
        elif not degraded:
            await write_cached(query, hinted_kind, country, pool_winner, pool_candidates, lang, published_within_days)
        else:
            log.info("home_discovery_cache_skipped_degraded", query=query[:40])

    if hinted_kind == "music" and cacheable and pool_winner and pool_winner.adapter == "youtube":
        misattributed = (
            relevance.relevance_of(query, pool_winner).title_covered == 0.0
            and await _names_a_real_song(query)
        )
        if misattributed:
            log.info(
                "home_resolution_write_skipped_song_name",
                query=query[:60], winner=(pool_winner.title or "")[:60],
            )
        if not rejected and not misattributed and _worth_remembering(query, pool_winner) and \
                await _channel_actually_performs_it(query, pool_winner):
            if atribuicao:
                artist = atribuicao[0]
            else:
                try:
                    artist = await cached_canonical_artist(search_query)
                except Exception as exc:  # a write-path defect must not fail search
                    log.debug("home_track_row_skipped", error=str(exc))
                    artist = None

            await _dual_write_song(
                artist=artist or (pool_winner.subtitle or ""),
                title=(
                    atribuicao[1] if atribuicao
                    else _strip_artist(search_query, artist) if artist
                    else (pool_winner.title or "")
                ),
                query=query,
                winner=pool_winner,
                candidates=pool_candidates,
                enrich=enrich,
            )
    return pool_winner, pool_candidates[:limit]


async def find_all(
    query: str,
    **kwargs: Any,
) -> tuple[MediaEnvelope | None, list[MediaEnvelope]]:
    """`_find_all`, com UM evento terminal — o que a busca concluiu."""
    alvo_nomeado = bool(kwargs.pop("alvo_nomeado", False))
    # O rastro por faixa (`docs/mapa`), que `_find_all` não aceita; o corte Y3
    # abaixo é quem o lê. `None` em produção.
    funil = kwargs.pop("funil", None)
    # ⚠️ LIDO SEM CONSUMIR: `_find_all` também o usa (decide se chama o Jamendo).
    semente_e_artista = bool(kwargs.get("seed_is_artist", False))
    winner, candidates = await _find_all(query, **kwargs)

    if (alvo_nomeado or semente_e_artista) and candidates:
        antes = len(candidates)
        candidatos_antes = list(candidates)
        no_alvo = [
            e for e in candidates
            if relevance.relevance_of(query, e).score >= _RELEVANCIA_DO_ALVO
        ]
        if no_alvo:
            candidates = no_alvo
        passo(funil, "Y3", candidatos_antes, candidates, motivo="fora_do_alvo")
        if antes != len(candidates):
            log.info(
                "home_search_fora_do_alvo",
                query=(query or "")[:60], antes=antes, depois=len(candidates),
                por=("alvo" if alvo_nomeado else "nome_de_artista"),
            )

    log.info(
        "home_search_done",
        query=(query or "")[:60],
        winner=(winner.title or "")[:60] if winner else None,
        candidates=len(candidates),
        # A pergunta que separa "a busca nao achou" de "a busca achou errado".
        achou=bool(winner or candidates),
    )
    return winner, candidates


async def _artist_pick(
    query: str, readings: list[str], user_sub: str | None
) -> tuple[MediaEnvelope | None, list[MediaEnvelope]] | None:
    """An ARTIST ask, answered from the artist's banked catalogue."""
    from hearqa_ai.home import artist as artist_page
    from hearqa_ai.shared import track_quality

    for reading in readings:
        artist_key = identity.artist_key(reading)
        if not artist_key:
            continue
        try:
            rows = await song_store.by_artist(artist_key, limit=40)
        except Exception as exc:  # noqa: BLE001 - never break the read path
            log.info("artist_pick_lookup_failed", error=str(exc)[:120])
            return None
        if not rows:
            continue

        # ONE CANDIDATE PER SONG, so the pool is ten different songs rather
        # than ten uploads of one — the same choice `artist.build_artist_page`
        # makes for the same reason.
        pool = [
            envelope_from_stored_song(song_store.o_tocavel(row.get("candidates")))
            for row in rows
            if row.get("candidates")
        ]
        # Belt and braces over a cross-user, permanent index: a row misfiled
        # under this artist once would otherwise answer forever.
        pool = artist_page.matching(reading, pool)
        if not pool:
            continue

        by_song: dict[str, MediaEnvelope] = {}
        for env in pool:
            fold = identity.clean_title(env.title or "", artist=reading) or env.id
            best = by_song.get(fold)
            if best is None or _score_envelope(env, "music", reading) > _score_envelope(
                best, "music", reading
            ):
                by_song[fold] = env
        pool = list(by_song.values())

        residuo = identity.clean_title(query, artist=reading)
        if residuo and residuo not in {
            identity.artist_key(reading), identity.normalise(reading)
        }:
            pedida = identity.musica_do_titulo(residuo, set(by_song))
            if pedida:
                log.info(
                    "artist_pick_skipped_specific",
                    query=query[:40], song=pedida[:40],
                )
                return None

        ordered = await artist_page.famous_first(reading, pool)
        rank = await artist_page.fame_ranks(reading, ordered)

        eligible = track_quality.top_tier(
            ordered, score_of=lambda env: track_quality.fame_score(rank.get(env.id))
        )

        recent: set[str] = set()
        if user_sub:
            try:
                from hearqa_ai.home.play_history import recent_env_ids

                recent = await recent_env_ids(user_sub)
            except Exception:  # noqa: BLE001 - variety is a bonus, never a gate
                recent = set()

        fresh = [env for env in eligible if env.id not in recent]
        heard = [env for env in eligible if env.id in recent]
        rng = random.Random()
        rng.shuffle(fresh)
        rng.shuffle(heard)
        # By id — `MediaEnvelope` is a Pydantic model, so `in` on a list of
        # them compares field by field rather than by identity.
        chosen = {env.id for env in eligible}
        rest = [env for env in ordered if env.id not in chosen]
        shuffled = fresh + heard + rest
        log.info(
            "artist_pick",
            query=query[:40],
            pool=len(shuffled),
            demoted=len([e for e in shuffled if e.id in recent]),
        )
        return shuffled[0], shuffled[1:]

    return None


async def _merged_lookup(
    query: str,
    alternatives: list[str] | None,
    llm_alternatives: list[str] | None = None,
    *,
    want_choices: bool,
    user_sub: str | None = None,
) -> tuple[MediaEnvelope | None, list[MediaEnvelope]] | None:
    """Answer from the merged store, or None to fall through to the fan-out."""
    try:
        readings = _readings_for(query, alternatives, llm_alternatives)[
            :_MAX_TRACK_KEY_READINGS
        ]

        picked = await _artist_pick(query, readings, user_sub)
        if picked:
            return picked

        candidates: list[dict] = []
        for reading in readings:
            keys = await song_store.resolve_alias(song_key.alias(reading))
            for key in keys:
                candidates.extend(
                    await song_store.get(key, alone=len(keys) == 1) or []
                )
            if candidates:
                break

        if not candidates:
            attributed = await cached_canonical_artist(query)
            for reading in readings:
                for artist in (attributed, ""):
                    title = (
                        _strip_artist(reading, artist) if artist else reading
                    )
                    derived = song_key.parts(artist or "", title)
                    if not derived:
                        continue
                    candidates = await song_store.get(derived) or []
                    if candidates:
                        break
                if candidates:
                    break

        if not candidates:
            return None

        canonical = None
        try:
            canonical = await cached_canonical_artist(query)
        except Exception:
            canonical = None

        envelopes: list[MediaEnvelope] = []
        enrich: dict[str, dict] = {}
        for c in candidates:
            vid = str(c.get("videoId") or "")
            if not vid:
                continue
            envelopes.append(envelope_from_stored_song(c))
            # `categoryId` was stored precisely so the ranker's non-music
            # penalty still applies without re-paying `videos.list`.
            info: dict = {"durationSeconds": c.get("durationSeconds")}
            if c.get("categoryId"):
                info["categoryId"] = c["categoryId"]
            if canonical:
                info["canonicalArtist"] = canonical
            enrich[vid] = info
        if not envelopes:
            return None

        winner, others = _rank(envelopes, "music", len(envelopes), query, enrich)
        log.info(
            "song_store_served",
            query=query[:40], candidates=len(envelopes), choices=want_choices,
        )

        if want_choices:
            # A party picks; there is no forced winner. Rebuild the full menu
            # in ranked order, winner included.
            menu = ([winner] if winner else []) + others
            menu = await _menu_performers_only(query, menu)
            return (None, menu) if len(menu) > 1 else None

        # An abstention must FALL THROUGH to the live search rather than
        # auto-playing a guess: the ranker declined for a reason, and the
        # fan-out may surface the upload it was missing.
        if not winner:
            return None

        promoted = await _first_performer_winner(query, winner, others)
        if promoted is not None:
            return promoted
        return winner, others
    except Exception as exc:  # a read defect must never break search
        log.info("song_store_read_failed", error=str(exc))
        return None


async def _dual_write_song(
    *,
    artist: str,
    title: str,
    query: str,
    winner: MediaEnvelope,
    candidates: list[MediaEnvelope],
    enrich: dict,
) -> None:
    """Mirror a resolved song into the merged store. Never raises."""
    if not title:
        return
    try:
        if identity.artist_key(title) == identity.artist_key(artist or ""):
            title = winner.title or title
        key = song_key.parts(artist, title)
        if not key:
            return

        now = int(time.time())
        pool: list[MediaEnvelope] = [winner] + [
            c for c in candidates if c.id != winner.id
        ]
        rows = []
        for env in pool[: song_store.MAX_CANDIDATES]:
            if env.adapter != "youtube" or not env.src:
                continue
            info = enrich.get(env.src) or {}
            if not e_musica.pode_gravar(info.get("categoryId")):
                continue
            rows.append({
                "videoId": env.src,
                "title": env.title or "",
                "artist": env.subtitle or "",
                "durationSeconds": env.durationSeconds,
                "srcKind": "youtube",
                "categoryId": info.get("categoryId"),
                # Free — `enrich_videos` already returned it, and it is what
                # lets the 100x-cheaper harvest path reach this artist later.
                "channelId": info.get("channelId"),
                "viewCount": info.get("viewCount"),
                "lastConfirmedAt": now,
            })
        if not rows:
            return

        await song_store.upsert(key, rows, artist_raw=artist, title_raw=title)
        await song_store.remember_alias(song_key.alias(query), [key])

        bare = song_key.alias(title)
        if bare and bare.sk != song_key.alias(query).sk:
            await song_store.remember_alias(bare, [key])
    except Exception as exc:  # a dual-write defect must never break search
        log.info("song_store_dual_write_failed", error=str(exc))





async def _names_a_real_song(query: str) -> bool:
    """Is this query the name of a SONG, as opposed to only an artist?"""
    try:
        truth = await cached_canonical_artist(query)
    except Exception as exc:  # never let this break a search
        log.debug("home_song_name_lookup_failed", error=str(exc))
        return False
    if not truth:
        return False
    return identity.normalise(truth) != identity.normalise(query)


def _worth_remembering(query: str, winner: MediaEnvelope) -> bool:
    """Is this pick certain enough to freeze permanently and globally?"""
    if relevance.looks_open_ended(query):
        return False
    from hearqa_ai.home.stations import is_station_seed

    if is_station_seed(query):
        return False

    reading = _fanout_query(query, None)
    return relevance.relevance_of(reading, winner).score >= _REMEMBER_FLOOR


async def _menu_performers_only(
    query: str, menu: list[MediaEnvelope]
) -> list[MediaEnvelope]:
    """Drop menu rows whose channel does not actually perform the song."""
    if len(menu) < 2:
        return menu

    verdicts = await asyncio.gather(
        *(_channel_actually_performs_it(query, env) for env in menu)
    )

    kept = [env for env, ok in zip(menu, verdicts) if ok]
    if not kept:
        log.info("party_menu_gate_would_empty", query=query[:40], count=len(menu))
        return menu
    if len(kept) != len(menu):
        log.info(
            "party_menu_gate_dropped",
            query=query[:40], kept=len(kept), dropped=len(menu) - len(kept),
        )
    return _menu_asked_for_only(query, kept)


def _menu_asked_for_only(
    query: str, menu: list[MediaEnvelope]
) -> list[MediaEnvelope]:
    """Keep only rows that ARE the song asked for, deduped by recording."""
    if len(menu) < 2:
        return menu

    # `_WRONG_SONG_CEILING` is relevance.py's own name for "this is a different
    # song" — reused rather than invented so the two layers cannot drift.
    asked = [
        env
        for env in menu
        if relevance.relevance_of(query, env).score > relevance._WRONG_SONG_CEILING
    ]
    if not asked:
        log.info("party_menu_asked_would_empty", query=query[:40], count=len(menu))
        asked = menu

    # One entry per RECORDING, keeping the best-ranked upload of each. Order is
    # the ranker's, so the first occurrence is the one worth keeping.
    seen: set[str] = set()
    deduped: list[MediaEnvelope] = []
    for env in asked:
        key = identity.song_key(env.subtitle or "", env.title or "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        deduped.append(env)

    if len(deduped) != len(menu):
        log.info(
            "party_menu_narrowed",
            query=query[:40], before=len(menu), after=len(deduped),
        )
    return deduped


async def _first_performer_winner(
    query: str, winner: MediaEnvelope, others: list[MediaEnvelope]
) -> tuple[MediaEnvelope, list[MediaEnvelope]] | None:
    """Swap in the best-ranked candidate that actually performs the song."""
    if await _channel_actually_performs_it(query, winner):
        return None

    for candidate in others:
        if await _channel_actually_performs_it(query, candidate):
            log.info(
                "home_winner_promoted_to_performer",
                query=query[:40],
                was=(winner.subtitle or "")[:40],
                now=(candidate.subtitle or "")[:40],
            )
            rest = [winner] + [e for e in others if e.id != candidate.id]
            return candidate, rest
    return None


async def _channel_actually_performs_it(query: str, winner: MediaEnvelope) -> bool:
    """Does the winning CHANNEL actually perform this song?"""
    channel = _MATCH_SUFFIX_RX.sub("", winner.subtitle or "").strip()
    if not channel:
        return True
    try:
        truth = await canonical_artist(query)
        if not truth:
            return True  # unattributable: not our call to make
        if _artists_match(channel, truth):
            return True
        performs = await performs_track(channel, _strip_artist(query, truth))
    except Exception as exc:  # the index is an optimisation, never a blocker
        log.debug("home_remember_attribution_failed", error=str(exc))
        return True
    if not performs:
        log.info(
            "home_remember_rejected_attribution",
            query=query[:40], channel=channel[:40], canonical=truth[:40],
        )
    return performs


def _artists_match(a: str, b: str) -> bool:
    """Identity, ignoring case, punctuation and ACCENTS."""
    na = "".join(c for c in identity.normalise(a or "") if c.isalnum())
    nb = "".join(c for c in identity.normalise(b or "") if c.isalnum())
    return bool(na) and bool(nb) and (na in nb or nb in na)
