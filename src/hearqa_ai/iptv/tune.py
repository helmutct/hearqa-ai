"""Adi iptv.tune — channel-search across the user's IPTV sources.

When the home_play intent classifier emits kind=live_tv (e.g. "tune to
CNN", "flip to BBC News", "switch to ESPN"), the home discovery fan-out
calls this module with the user's sub + query. We range over their
registered sources and rank channels by name match.

Returns a MediaEnvelope (adapter=hls or dash, kind=live_tv) so the
existing player chain plays it without any new wiring. The ranker
picks one clear winner when the top score is > 0.85 and ahead of the
runner-up by > 0.10; otherwise we surface candidates for
disambiguation.
"""

from __future__ import annotations

import asyncio
import re
from difflib import SequenceMatcher

import httpx

from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef
from hearqa_ai.home.stream_proxy import proxied_channel_url
from hearqa_ai.iptv.adult import is_adult as _group_is_adult
from hearqa_ai.iptv.cache import list_user_sources, load_channels
from hearqa_ai.iptv.charset import fold_text
from hearqa_ai.iptv.creds_store import get_creds
from hearqa_ai.iptv.xtream import unmask_password
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Unicode-safe: keep word chars (any script — re.UNICODE) + spaces, drop
# punctuation. The old ASCII `[^a-z0-9 ]+` deleted every Cyrillic/Arabic/CJK
# letter (→ "" → unmatchable) and dropped accents instead of folding them.
_NORMALIZE = re.compile(r"[^\w ]+", re.UNICODE)

# An http:// stream can't play inside the https PWA (Chromium hard-blocks
# mixed-content media), so for "play X" we nudge https channels above
# otherwise-equal http ones — the user gets a channel that actually plays.
_HTTP_SCHEME_PENALTY = 0.08

# Liveness probe budget. We only probe the small top-N candidate set (≤5),
# in parallel, so the worst-case added latency on the "play X" path is one
# probe timeout — not N×.
_PROBE_TIMEOUT_SECONDS = 3.0
_PROBE_USER_AGENT = "Mozilla/5.0 (compatible; HearQA/1.0)"
# Status codes that mean the channel is DEFINITIVELY gone (drop it). Other
# failures (timeouts, connldns, odd codes) are treated as "unknown" and kept
# fail-open — many live servers reject probes yet stream fine in a player.
_DEAD_STATUS = frozenset({401, 402, 403, 404, 410, 451, 500, 502, 503, 504})


async def _probe_alive(client: httpx.AsyncClient, url: str) -> bool | None:
    """Best-effort liveness probe. Returns True (confirmed reachable),
    False (definitively dead → drop), or None (unknown → keep fail-open).

    Uses a tiny ranged GET (not HEAD — many stream origins 405 HEAD) and
    closes immediately; we only need the response status, never the body."""
    if not url:
        return None
    try:
        resp = await client.get(
            url,
            headers={"Range": "bytes=0-1", "User-Agent": _PROBE_USER_AGENT},
        )
        if resp.status_code < 400:
            return True
        if resp.status_code in _DEAD_STATUS:
            return False
        return None
    except Exception:
        return None


def _normalize(text: str) -> str:
    # fold_text: NFKD + drop combining marks + lowercase (São → sao), Unicode-safe.
    return _NORMALIZE.sub("", fold_text(text)).strip()


def _score(query_norm: str, channel_name: str, channel_group: str) -> float:
    """Higher = better match. Combines:
      - exact substring (e.g. 'CNN' in 'CNN HD' → 1.0)
      - SequenceMatcher ratio
      - group-title bonus when the query word also appears in the
        channel's category (so 'sports' query + 'Sports' group lifts
        ambiguous channels)."""
    name_norm = _normalize(channel_name)
    group_norm = _normalize(channel_group or "")
    if not name_norm:
        return 0.0
    score = 0.0
    # Exact-substring win: the query is a prefix or exact substring of
    # the channel name → near-perfect score.
    if query_norm in name_norm.split():
        score = max(score, 0.95)
    elif name_norm.startswith(query_norm):
        score = max(score, 0.90)
    elif query_norm in name_norm:
        score = max(score, 0.80)
    # Fuzzy fallback for typos / extra words.
    ratio = SequenceMatcher(None, query_norm, name_norm).ratio()
    score = max(score, ratio)
    # Group-title nudge — 'news' in group lifts a news-channel match.
    if query_norm in group_norm:
        score += 0.05
    return min(1.0, score)


async def resolve_channel_for_epg(
    user_sub: str, query: str,
) -> tuple[str, str, str] | None:
    """Find the single best (source_id, tvg_id, channel_name) for a "what's on"
    query across the user's sources. Only channels WITH a tvg-id qualify (no
    tvg-id → no guide to read). Returns None when nothing matches."""
    sources = await list_user_sources(user_sub)
    if not sources:
        return None
    query_norm = _normalize(query)
    if not query_norm:
        return None
    best: tuple[float, str, str, str] | None = None  # (score, source_id, tvg_id, name)
    for src in sources:
        source_id = str(src.get("sourceId") or "")
        if not source_id:
            continue
        for ch in await load_channels(source_id):
            tvg_id = str(ch.get("tvgId") or "")
            if not tvg_id:
                continue
            name = str(ch.get("name") or "")
            score = _score(query_norm, name, str(ch.get("group") or ""))
            if score >= 0.6 and (best is None or score > best[0]):
                best = (score, source_id, tvg_id, name)
    if best is None:
        return None
    return best[1], best[2], best[3]


async def search_user_iptv(
    user_sub: str, query: str, country: str | None = None,
) -> list[MediaEnvelope]:
    """Rank-search the user's IPTV channels. Returns 0..5 envelopes.

    Empty list when the user hasn't registered any source — Adi falls
    back to the regular discovery fan-out and tells the user to register
    an M3U if they want IPTV results."""
    sources = await list_user_sources(user_sub)
    if not sources:
        return []

    query_norm = _normalize(query)
    if not query_norm:
        return []

    # Maturity gate — honor the account-level "show adult" setting here too (the browse
    # grids already do). Without this, an adult channel surfaces on a name match even when
    # the account has adult OFF. When ON, adult is returned normally.
    from hearqa_ai.prefs.store import get_content_prefs
    try:
        show_adult = bool((await get_content_prefs(user_sub)).get("showAdult"))
    except Exception:
        show_adult = False

    scored: list[tuple[float, dict, str]] = []  # (score, channel_row, source_id)
    # Per-(xtream)-source decrypted password, for unmasking stream URLs + skipping
    # the liveness probe (a masked URL would always probe dead → wrongly dropped).
    xtream_pw: dict[str, str] = {}
    # Stalker sources whose channel `url` is a raw cmd — resolved to a real URL at
    # play time (skip the probe; resolve the chosen ones when building envelopes).
    stalker_ids: set[str] = set()
    for src in sources:
        source_id = str(src.get("sourceId") or "")
        if not source_id:
            continue
        kind = str(src.get("kind") or "m3u")
        if kind == "xtream":
            creds = await get_creds(user_sub, source_id)
            if creds:
                xtream_pw[source_id] = creds.password
        elif kind == "stalker":
            stalker_ids.add(source_id)
        channels = await load_channels(source_id)
        for ch in channels:
            name = str(ch.get("name") or "")
            group = str(ch.get("group") or "")
            # SafeSearch: skip adult channels unless the account allows adult. Uses the
            # LLM-stamped `isAdult` flag (falling back to the group-name heuristic).
            if not show_adult and (bool(ch.get("isAdult")) or _group_is_adult(group)):
                continue
            ch_country = (ch.get("country") or "").upper()
            if country and ch_country and ch_country != country.upper():
                # Slight penalty for cross-country matches (keep them in
                # the list but lower).
                penalty = 0.10
            else:
                penalty = 0.0
            score = _score(query_norm, name, group) - penalty
            if str(ch.get("url") or "").lower().startswith("http://"):
                score -= _HTTP_SCHEME_PENALTY
            if score >= 0.55:
                scored.append((score, ch, source_id))

    if not scored:
        log.info("iptv_tune_miss", query=query[:40], sources=len(sources))
        return []

    scored.sort(key=lambda t: t[0], reverse=True)
    top = scored[:5]

    # Liveness probe the small candidate set in parallel and drop the
    # definitively-dead channels so "play CNN" never auto-tunes to a 404.
    # Fail-open on unknowns (timeouts / probe-hostile servers) so we don't
    # hide channels that actually stream.
    try:
        async with httpx.AsyncClient(
            timeout=_PROBE_TIMEOUT_SECONDS, follow_redirects=True,
        ) as client:
            async def _maybe_probe(ch: dict, source_id: str) -> bool | None:
                # Skip the probe for Xtream (password-masked URL would 404) and for
                # Stalker (the stored value is a cmd, not a probe-able URL — it's
                # resolved at play time). Both also cap concurrent connections.
                if source_id in xtream_pw or source_id in stalker_ids:
                    return None
                return await _probe_alive(client, str(ch.get("url") or ""))

            verdicts = await asyncio.gather(
                *(_maybe_probe(ch, sid) for _, ch, sid in top),
            )
        alive = [t for t, verdict in zip(top, verdicts) if verdict is not False]
        dropped = len(top) - len(alive)
        if dropped:
            log.info("iptv_tune_dropped_dead", dropped=dropped, query=query[:40])
        # If every candidate probed dead, fall back to the original set
        # rather than returning nothing — the probe can be wrong, and a
        # maybe-dead channel beats "no result" for the user.
        top = alive or top
    except Exception:
        log.warning("iptv_tune_probe_failed", query=query[:40], exc_info=True)

    from hearqa_ai.iptv.stalker_session import resolve_cmd
    envelopes: list[MediaEnvelope] = []
    for score, ch, source_id in top:
        url = str(ch.get("url") or "")
        if not url:
            continue
        if source_id in stalker_ids:
            # `url` is a raw portal cmd → resolve it to a real, short-lived URL now
            # (PWA gets the secure proxy). Drop the channel if the portal won't mint
            # a link — better no candidate than an unplayable one.
            try:
                real = await resolve_cmd(user_sub, source_id, url, country=country)
            except Exception:
                real = None
            if not real:
                continue
            play_src = proxied_channel_url(real, secure=True) or real
            is_dash = real.split("?", 1)[0].lower().endswith(".mpd")
            envelopes.append(
                MediaEnvelope(
                    id=f"iptv-{source_id}-{ch.get('tvgId') or ch.get('name')}",
                    kind="live_tv",
                    adapter="dash" if is_dash else "hls",
                    title=str(ch.get("name") or "Channel"),
                    subtitle=str(ch.get("group") or "Live TV"),
                    artwork=ch.get("logo"),
                    src=play_src,
                    durationSeconds=None,
                    isLive=True,
                    provider=ProviderRef(
                        id="iptv", label=str(ch.get("group") or "Your IPTV"),
                        logo=ch.get("logo"), origin="user",
                    ),
                    reason=f"Live TV · score {score:.2f}",
                )
            )
            continue
        is_dash = url.lower().endswith(".mpd")
        # Relay EVERY channel through the proxy so it plays in the secure PWA —
        # https channels often carry mixed-content / CORS-broken segments that
        # only the manifest-rewriting proxy fixes. The proxy stays active
        # (never disable). Falls back to the direct url only if the proxy can't
        # build a signed url.
        password = xtream_pw.get(source_id)
        if password:
            # Re-inject the password server-side, then ENCRYPT the target so it's
            # opaque to the browser (the password never leaves the backend).
            real = unmask_password(url, password)
            play_src = proxied_channel_url(real, secure=True) or ""
        else:
            play_src = proxied_channel_url(url) or url
        envelopes.append(
            MediaEnvelope(
                id=f"iptv-{source_id}-{ch.get('tvgId') or ch.get('name')}",
                kind="live_tv",
                adapter="dash" if is_dash else "hls",
                title=str(ch.get("name") or "Channel"),
                subtitle=str(ch.get("group") or "Live TV"),
                artwork=ch.get("logo"),
                src=play_src,
                durationSeconds=None,
                isLive=True,
                provider=ProviderRef(
                    id="iptv",
                    label=str(ch.get("group") or "Your IPTV"),
                    logo=ch.get("logo"),
                    origin="user",  # the caller's own BYO playlist
                ),
                reason=f"Live TV · score {score:.2f}",
            )
        )
    log.info("iptv_tune_hit", query=query[:40], count=len(envelopes), top_score=top[0][0])
    return envelopes
