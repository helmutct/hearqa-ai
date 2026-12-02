"""YouTube Data API v3 provider.

Free quota (10 000 units / day, 100 units per search) covers ~3 000 user
queries per day at zero cost — comfortably above HearQA's launch-phase
usage. Key lives in the YOUTUBE_API_KEY env var, populated via
hearqa-terraform/ai-service/main.tf Lambda environment block.

Playback via the YouTube IFrame Player API — adapter='youtube', src=videoId.
The frontend YouTubeAdapter wraps the IFrame so it satisfies the same
PlayerHandle contract as HLS / DASH / direct adapters.

ToS notes (per phase-06 doc):
  - Display the video title + channel name (we do, via subtitle).
  - No overlay obscuring the IFrame's native controls (frontend handles).
  - Provider badge required on every card (we set provider.label='YouTube').
"""

from __future__ import annotations

import datetime
import html
import os
import re
import time
from typing import Any

import httpx

from hearqa_ai.config import get_settings
from hearqa_ai.home.schemas import MediaEnvelope, MediaKind, ProviderRef
from hearqa_ai.logging_config import get_logger


def _text(value: str | None, fallback: str) -> str:
    """Decode a YouTube API text field.

    The Data API returns snippet strings HTML-ESCAPED — a title containing an
    apostrophe arrives as "Sweet Child O&#39; Mine". Nothing downstream
    unescapes it, so those entities were reaching the UI verbatim, and worse,
    were being written into the resolution index and the search cache as part
    of the stored title. Decode once, here, where the data enters the system.
    """
    return html.unescape(value) if value else fallback

log = get_logger(__name__)

API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_PROVIDER = ProviderRef(id="youtube", label="YouTube")

# ISO 3166-1 alpha-2 market → ISO 639-1 relevanceLanguage bias for YouTube search.
# Only single-dominant-language markets are mapped; multilingual / ambiguous ones
# (IN, CH, CA, BE, …) are intentionally left UNSET so the search stays language-
# neutral rather than guessing wrong. Replaces the old hardcoded "en" that
# penalised every non-English user searching local-language music.
_MARKET_LANGUAGE = {
    "US": "en", "GB": "en", "AU": "en", "NZ": "en", "IE": "en",
    "BR": "pt", "PT": "pt",
    "JP": "ja", "KR": "ko",
    "FR": "fr", "DE": "de", "AT": "de",
    "ES": "es", "MX": "es", "AR": "es", "CO": "es", "CL": "es", "PE": "es",
    "IT": "it", "NL": "nl", "RU": "ru",
}


def _chave_principal() -> str | None:
    """Read the key per-call so Lambda config reloads (e.g., after
    terraform apply) propagate without a cold-start reboot."""
    # os.environ first (Lambda), then Settings (which loads the repo .env by
    # absolute path) — otherwise a local run silently has no key and the
    # provider returns nothing instead of failing.
    if "YOUTUBE_API_KEY" in os.environ:
        # SET-BUT-EMPTY means deliberately disabled (the
        # terraform.tfvars-loss scenario the degradation tests
        # simulate). Falling back to Settings there would hide
        # exactly the outage those tests exist to catch.
        return os.environ["YOUTUBE_API_KEY"].strip() or None
    return (getattr(get_settings(), "youtube_api_key", "") or "").strip() or None


def _chave_reserva() -> str | None:
    """A segunda chave, de outro projeto Google — logo, outro balde de 100."""
    if "YOUTUBE_API_KEY_PROD" in os.environ:
        return os.environ["YOUTUBE_API_KEY_PROD"].strip() or None
    return (getattr(get_settings(), "youtube_api_key_prod", "") or "").strip() or None


def _api_key() -> str | None:
    """A chave a usar AGORA: a principal enquanto ela tiver balde, senão a
    reserva.

    ⚠️ POR QUE UMA RESERVA, E NÃO UMA CHAVE MAIOR: a cota é por PROJETO do
    Google, 100 buscas/dia cada. Duas chaves de projetos diferentes são dois
    baldes independentes — não uma cota de 200 que se esvazia junto. Então
    gastar a principal primeiro e só então tocar na reserva é o que faz o dia
    render o dobro, em vez de acabar na metade do tempo.
    `YOUTUBE_API_KEY_PROD` estava no `.env` com **100 de 100 intactas** e
    nenhuma linha de código a lia, enquanto o app dizia que não achava música.

    ⚠️ E É SÍNCRONA DE PROPÓSITO. `_api_key()` é chamada de dentro de código
    que não espera I/O, e ler o contador é assíncrono — então a decisão vem de
    um estado JÁ CALCULADO (`_reserva_ativa`), que `youtube_budget` liga quando
    o balde da principal acaba. Tentar consultar o banco aqui transformaria
    cinco pontos de chamada síncronos numa cascata de `await`.
    """
    principal = _chave_principal()
    if principal and not reserva_ativa():
        return principal
    return _chave_reserva() or principal


#: EM QUE DIA a principal esgotou — não um booleano.
#:
#: ⚠️ UM BOOLEANO FICARIA LIGADO PARA SEMPRE. A cota renova à meia-noite do
#: Pacífico e este processo roda por dias; um `True` cravado mandaria todo o
#: tráfego de amanhã para a reserva enquanto o balde da principal estivesse
#: cheio e intocado — exatamente o desperdício que esta funcionalidade existe
#: para evitar, com o sinal invertido.
#:
#: Guardar o DIA faz a expiração acontecer sozinha, pela mesma conta de data
#: que nomeia a linha do contador. Vive aqui, e não no `youtube_budget`,
#: porque é `_api_key()` quem o lê — e um import de volta faria um ciclo.
_reserva_desde: str | None = None


def _dia_do_pacifico() -> str:
    """O mesmo dia que `youtube_budget._today_key` usa para nomear a linha."""
    agora = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=8)
    return agora.strftime("%Y-%m-%d")


def usar_reserva(ativa: bool) -> None:
    """Liga ou desliga a reserva. Chamado por `youtube_budget`."""
    global _reserva_desde
    novo = _dia_do_pacifico() if ativa else None
    if _reserva_desde != novo:
        log.info("youtube_chave_reserva", ativa=ativa, dia=novo)
    _reserva_desde = novo


def reserva_ativa() -> bool:
    """A reserva vale só para o DIA em que foi ligada."""
    return _reserva_desde is not None and _reserva_desde == _dia_do_pacifico()


# ── Quota circuit-breaker ────────────────────────────────────────────────────
# The YouTube Data API quota is a 10k/day pool SHARED across ALL users (a single
# search costs ~100 units). Once it's exhausted, every further call 403s with
# reason=quotaExceeded — and (crucially) a quotaExceeded 403 does NOT itself
# consume quota. So when we see one we "trip" a breaker: subsequent calls skip
# the API entirely and return empty, letting the OTHER providers (Internet
# Archive, LibriVox, Jamendo) + cached results still answer — Adi never says
# "couldn't find it" merely because the shared quota ran out. We re-probe after
# a cooldown so the breaker self-heals across the daily reset (midnight Pacific)
# without us tracking timezones. Shared with the CazéTV resolver.
QUOTA_COOLDOWN_SECONDS = 1800  # 30 min — bounded, free re-probe (403 costs 0 units)

# A BURST limit is not an exhausted day, and treating them alike was costing
# ~37% of the product's uptime.
#
# `rateLimitExceeded` is a per-SECOND cap. It clears in about a second, and it
# fires on a brief concurrency spike — several Lambda containers answering at
# once is enough. `quotaExceeded` is the 10,000-unit DAILY pool, which does not
# come back until midnight Pacific.
#
# The old code gave both the same 30-minute cooldown, so one momentary burst
# disabled YouTube for half an hour. Measured on production logs: NINE trips in
# 12 hours, every one of them `rateLimitExceeded` — roughly 4.5 hours of
# needless degradation, during which stations fall back to archive.org and
# every search re-pays instead of resolving. The punishment was ~1800x the
# offence.
#
# Verified while diagnosing: the production key returned 429 on a station
# refill and answered a plain search seconds later, and the DEV key (separate
# GCP project) worked throughout — so these are bursts, not exhaustion.
BURST_COOLDOWN_SECONDS = 20

_quota_tripped_until: float = 0.0
# Daily-pool exhaustion: nothing works again until the reset.
_DAILY_REASONS = frozenset({"quotaExceeded", "dailyLimitExceeded"})
# Per-second throttling: back off briefly, then carry on.
_BURST_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
_QUOTA_REASONS = _DAILY_REASONS | _BURST_REASONS


def is_quota_tripped() -> bool:
    """True while the breaker is open — callers should skip the Data API."""
    return time.time() < _quota_tripped_until


def is_unavailable() -> bool:
    """True when the Data API cannot answer, for ANY reason.

    Callers that need a fallback want this, not `is_quota_tripped()`. A
    tripped quota is only one way YouTube goes away; a missing or invalid
    key is another, and it is not hypothetical — this repo has lost its
    provider keys once already (see the terraform.tfvars warning in
    CLAUDE.md), and an unset key merely DISABLES the provider silently
    rather than erroring. Radio checked only the quota breaker, so with the
    key gone it kept filtering to a provider that could never return
    anything and served an empty station.
    """
    return is_quota_tripped() or _api_key() is None


def note_quota_error(exc: httpx.HTTPError) -> bool:
    """Inspect a failed request; if it's a YouTube quota/rate error, open the
    breaker. Returns True iff it tripped. Safe to call on any httpx error."""
    global _quota_tripped_until
    resp = getattr(exc, "response", None)
    if resp is None or resp.status_code not in (403, 429):
        return False
    # 429 matters as much as 403 and was previously ignored. Observed live:
    # exhausting the per-day "Search Queries" limit returns
    #   429 "Quota exceeded for quota metric 'Search Queries'"
    # NOT the 403 quotaExceeded this function was written for. So the breaker
    # never opened, and every later request kept paying a full round-trip to
    # an API that could not answer — the reason a quota-exhausted key looks
    # like "search is just slow and empty" rather than a clean fallback.
    reasons: set[str] = set()
    try:
        errors = ((resp.json() or {}).get("error") or {}).get("errors") or []
        reasons = {e.get("reason", "") for e in errors}
    except Exception:
        pass
    # A 429 from this API is ALWAYS rate/quota, whatever the body says — and
    # the body's `errors[]` is often absent on 429, which is exactly how the
    # reason-set check silently failed.
    if resp.status_code == 429:
        reasons.add("rateLimitExceeded")
    if not reasons and "quota" in (getattr(resp, "text", "") or "").lower():
        reasons = {"quotaExceeded"}
    if reasons & _QUOTA_REASONS:
        # A daily exhaustion has to wait out the reset; a burst clears in about
        # a second. Only back off for the full 30 minutes when the day is
        # genuinely spent — otherwise a momentary spike costs half an hour of
        # degraded search for every user.
        # `rateLimitExceeded` is returned for BOTH a per-second burst AND an
        # exhausted per-day allowance — the reason code cannot separate them,
        # and only the human-readable message can:
        #
        #   burst : "...limit 'Queries per minute'..."
        #   daily : "...limit 'Search Queries per day'..."
        #
        # Verified live on the dev key: `search.list` 429s with the per-day
        # message while `videos.list` and `playlistItems` answer 200, which is
        # impossible for a burst (a burst throttles the project, not one
        # endpoint). Without this the breaker treats an exhausted day as a
        # 20-second blip and re-probes a dead endpoint ~180 times an hour,
        # each retry costing a user-visible round-trip.
        #
        # The message is PROSE, not a contract, so it may only ever ESCALATE
        # to the longer cooldown — never shorten one. If Google rewords it we
        # silently fall back to today's behaviour rather than under-waiting.
        body = (getattr(resp, "text", "") or "").lower()
        daily = bool(reasons & _DAILY_REASONS) or "per day" in body
        cooldown = QUOTA_COOLDOWN_SECONDS if daily else BURST_COOLDOWN_SECONDS
        _quota_tripped_until = time.time() + cooldown
        log.warning(
            "youtube_quota_tripped",
            cooldown_s=cooldown,
            kind="daily" if daily else "burst",
            reasons=list(reasons),
        )
        return True
    return False


# Matches a YouTube video id inside any of the link shapes a user might paste:
# watch?v=, youtu.be/, /live/, /embed/, /shorts/, /v/. The id is exactly 11
# chars of [A-Za-z0-9_-]. We only act on an explicit URL (not a bare token) so
# a normal search like "documentary" is never mistaken for an id.
_YT_URL_ID = re.compile(
    r"(?:youtube\.com/(?:watch\?(?:[^ ]*&)?v=|live/|embed/|shorts/|v/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})"
)


def extract_youtube_id(text: str) -> str | None:
    """Return the 11-char video id from a pasted YouTube URL, or None.

    Deliberately URL-only: a search that merely contains an 11-char word must
    not be hijacked into direct playback."""
    if not text or "youtu" not in text.lower():
        return None
    m = _YT_URL_ID.search(text)
    return m.group(1) if m else None


async def resolve_youtube_ref(query: str) -> MediaEnvelope | None:
    """If the query contains a pasted YouTube link, resolve it to a playable
    envelope via videos.list (one quota unit) so the title / live-ness /
    artwork are correct. The reliable escape hatch for "just play this exact
    video" — e.g. a CazéTV World-Cup live URL when auto-discovery can't find
    it. Returns None when there's no link or the key/lookup fails."""
    video_id = extract_youtube_id(query)
    if not video_id:
        return None
    key = _api_key()
    if not key or is_quota_tripped():
        # No key (or quota exhausted) to fetch metadata — still play the user's
        # explicit link with a neutral title rather than dropping it. Playback
        # via the IFrame is free, so a tripped breaker never blocks an explicit
        # "play this exact video".
        return MediaEnvelope(
            id=f"yt-{video_id}", kind="movie", adapter="youtube",
            title="YouTube video", subtitle="YouTube", src=video_id,
            durationSeconds=None, isLive=False, provider=YOUTUBE_PROVIDER,
            reason="YouTube",
        )
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                f"{API_BASE}/videos",
                params={"key": key, "id": video_id,
                        "part": "snippet,liveStreamingDetails"},
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
    except httpx.HTTPError as exc:
        note_quota_error(exc)
        log.error("youtube_ref_lookup_failed", error=str(exc), video_id=video_id)
        items = []
    if not items:
        # Lookup failed/empty (private/removed or transient) — play it anyway.
        return MediaEnvelope(
            id=f"yt-{video_id}", kind="movie", adapter="youtube",
            title="YouTube video", subtitle="YouTube", src=video_id,
            durationSeconds=None, isLive=False, provider=YOUTUBE_PROVIDER,
            reason="YouTube",
        )
    item = items[0]
    snippet = item.get("snippet") or {}
    live_details = item.get("liveStreamingDetails") or {}
    # Currently live = has streaming details but no actualEndTime yet.
    is_live = bool(live_details) and not live_details.get("actualEndTime")
    thumbs = snippet.get("thumbnails") or {}
    artwork = (
        thumbs.get("maxres") or thumbs.get("high") or thumbs.get("medium")
        or thumbs.get("default") or {}
    ).get("url")
    return MediaEnvelope(
        id=f"yt-{video_id}",
        kind="live_tv" if is_live else "movie",
        adapter="youtube",
        title=_text(snippet.get("title"), "YouTube video"),
        subtitle=_text(snippet.get("channelTitle"), "YouTube"),
        artwork=artwork,
        src=video_id,
        durationSeconds=None,
        isLive=is_live,
        provider=YOUTUBE_PROVIDER,
        reason="YouTube",
    )


def _classify_kind(query: str, video_title: str) -> MediaKind:
    """Lightweight intent inference. The frontend treats kind as a hint
    for which rail to surface the result in (music goes to Listen Now,
    everything else to From YouTube)."""
    blob = (query + " " + video_title).lower()
    if any(t in blob for t in ("song", "music", "lyric", "audio", "official audio", "official video")):
        return "music"
    if any(t in blob for t in ("audiobook", "story", "narrat")):
        return "audiobook"
    return "music"  # YouTube default is music — videos route via From YouTube rail


async def search_youtube(
    query: str,
    *,
    limit: int = 10,
    country: str | None = None,
    music_only: bool = False,
    lang: str | None = None,
    interactive: bool = True,
    published_within_days: int | None = None,
) -> list[MediaEnvelope]:
    """Search YouTube for embeddable videos matching ``query``.

    Returns up to ``limit`` envelopes. Filters to embeddable + non-live so
    the IFrame Player surfaces a normal play button. Falls back to empty
    list when the API key is missing (local dev / forgot terraform var).

    ``music_only`` restricts results to YouTube's Music category (id 10) so a
    music-intent query ("play <song>", "music like X") can't surface comedy /
    talk-show / reaction clips that otherwise win some searches.

    ``lang`` is an explicit ISO-639-1 ``relevanceLanguage`` override (the user's
    stated music language, or a regional chip's native language) — it takes
    precedence over the market-derived default so a Brazilian gets pt-relevant
    music even from a US/en market, and an English-rock fan in Spain isn't
    forced into Spanish results.

    ``interactive`` says whether a PERSON IS WAITING on this result. It defaults
    to True so a caller that has not thought about it is never silently starved,
    and background work — radio refills, harvest, prewarm — passes False so it
    yields once the day's budget is down to the interactive reserve. See
    ``youtube_budget``: the whole product gets ~99 uncached searches a day, and
    without this the first busy morning could spend all of them on refills
    before anybody sang.

    ``published_within_days`` asks YouTube for genuinely recent uploads, ranked
    by view count. This is a PARAMETER on a search we already make — the same
    100 units — and it replaces the literal years ("{seed} 2024") that used to
    sit in the discover ladder. A year in a query string decays on a clock: it
    is stale by January and wrong by the next, and it only works in languages
    that write years that way. A rolling window does not decay and needs no
    translation. Verified on the dev key: `sertanejo` + a 90-day window returned
    Gusttavo Lima, Ana Castela and Zé Neto e Cristiano, all published inside it.
    """
    key = _api_key()
    if not key:
        log.warning("youtube_skip_no_api_key")
        return []

    # CLAIM THE UNITS BEFORE SPENDING THEM.
    #
    # Placed inside this function rather than at the call site so every caller
    # is covered, including ones written later. The circuit breaker below is
    # reactive — it notices a 429 the quota has already paid for; this is the
    # only thing that can stop the day being exhausted in the first place.
    from hearqa_ai.home.providers.youtube_budget import try_spend

    if not await try_spend(interactive=interactive):
        log.warning("youtube_skip_budget_exhausted", interactive=interactive)
        return []
    if is_quota_tripped():
        # Quota exhausted — skip silently so the other providers still answer.
        log.info("youtube_skip_quota_tripped", query=query[:40])
        return []

    params = {
        "key": key,
        "q": query,
        "part": "snippet",
        "type": "video",
        # NO `videoSyndicated`, AND IT MUST NOT COME BACK.
        #
        # It shipped in this provider's first commit (41e47ab3) with no comment
        # and no stated reason — a default, never a decision — and it was
        # silently removing exactly the content this product most wants.
        #
        # Measured against the live API (dev key), the same query, one parameter
        # apart:
        #
        #   baseline                    25 results, TotoVEVO "Africa (Official
        #                               HD Video)" at #1
        #   + videoEmbeddable=true      25 results, still there
        #   + videoSyndicated=true      25 results, GONE
        #
        # Not a Toto quirk: the same filter drops michaeljacksonVEVO's "Billie
        # Jean", Anitta's own "Downtown" and "Paradinha", and Coldplay's
        # official "Yellow".
        #
        # And it buys nothing. Of the videos removed ONLY by this parameter,
        # 6 of 6 report `status.embeddable: true` — `videoEmbeddable` above
        # already guarantees we can play them, which is the property we
        # actually need. "Syndicated" additionally demands playability outside
        # youtube.com for every device class, which many label-delivered
        # official videos decline while remaining perfectly embeddable for us.
        #
        # The damage compounded: the harvester only enumerates channels that
        # radio already served (`radio.py` `harvest_channels.setdefault`), so a
        # channel filtered out of SEARCH can never enter the catalogue at all.
        # Measured before this fix: 7 VEVO candidates out of 6,845 (0.10%).
        "videoEmbeddable": "true",
        "maxResults": min(limit, 25),
        "safeSearch": "moderate",
    }
    if music_only:
        params["videoCategoryId"] = "10"  # YouTube "Music" category
    if published_within_days and published_within_days > 0:
        cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
            days=published_within_days
        )
        params["publishedAfter"] = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
        # Recency alone returns whatever was uploaded, most of it unwatched.
        # viewCount within the window is "what people actually played lately",
        # which is the question the discover ladder is really asking.
        params["order"] = "viewCount"
    if country and len(country) == 2:
        params["regionCode"] = country.upper()
    # relevanceLanguage is a soft bias. Forcing "en" for everyone penalised
    # non-English users searching local-language music. Precedence: an EXPLICIT
    # `lang` (the user's stated music language or a regional chip's native
    # language) wins; else derive it from the market; else leave UNSET (neutral)
    # for markets we don't map rather than defaulting to English. The query
    # string still dominates, so an English title asked by a BR user still
    # resolves to the English video.
    relevance = (lang or "").strip().lower() or (
        _MARKET_LANGUAGE.get(country.upper()) if country and len(country) == 2 else None
    )
    if relevance:
        params["relevanceLanguage"] = relevance

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(f"{API_BASE}/search", params=params)
            resp.raise_for_status()
            payload = resp.json()
    except httpx.HTTPError as exc:
        note_quota_error(exc)
        log.error("youtube_search_failed", error=str(exc))
        return []

    items: list[dict[str, Any]] = payload.get("items", [])
    envelopes: list[MediaEnvelope] = []
    for item in items:
        video_id = (item.get("id") or {}).get("videoId")
        snippet = item.get("snippet") or {}
        if not video_id:
            continue
        title = _text(snippet.get("title"), "Untitled")
        channel = _text(snippet.get("channelTitle"), "YouTube")
        # Prefer the highest-resolution thumbnail Google returns.
        thumbs = snippet.get("thumbnails") or {}
        artwork = (
            (thumbs.get("maxres") or thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {})
            .get("url")
        )
        kind = _classify_kind(query, title)
        envelopes.append(
            MediaEnvelope(
                id=f"yt-{video_id}",
                kind=kind,
                adapter="youtube",
                title=title,
                subtitle=channel,
                artwork=artwork,
                src=video_id,
                durationSeconds=None,  # YouTube API v3 search doesn't return duration
                isLive=False,
                provider=YOUTUBE_PROVIDER,
                reason="YouTube",
            )
        )
    log.info("youtube_search_ok", query=query[:40], count=len(envelopes))
    return envelopes


# ISO-8601 video duration ("PT3M20S" → 200s). videos.list returns durations in
# this format; a real single track is ~1–8 min, so duration is the ground-truth
# signal that separates a song from a multi-hour compilation or a <45s Short.
_ISO_DURATION_RX = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def _parse_iso_duration(value: str) -> int | None:
    m = _ISO_DURATION_RX.match((value or "").strip())
    if not m:
        return None
    h, mn, sec = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mn * 60 + sec


def _int_ou_none(v: object) -> int | None:
    """⚠️ AUSENTE É `None`, JAMAIS ZERO. O YouTube omite `viewCount` em vídeo
    com contagem escondida, e zero ali significaria "ninguém assistiu" — a
    confusão de "uma resposta, dois fatos" que este projeto já pagou. Quem
    escolhe entre candidatos precisa saber a diferença entre não medido e
    medido baixo."""
    try:
        return int(str(v))
    except (TypeError, ValueError):
        return None


async def enrich_videos(video_ids: list[str]) -> dict[str, dict]:
    """Batch ``videos.list`` for ground-truth ranking signals — **1 quota unit**
    for up to 50 ids (vs the 100 a search already cost), so this is a ~1% overhead
    that the result-cache pays once per query.

    Returns ``{videoId: {durationSeconds, categoryId, topics, channelId}}``.
    These let the ranker DEFINITIVELY drop multi-hour compilations / <45s Shorts
    (by real duration), and demote reactions / analysis / documentaries
    (categoryId != 10 "Music", or non-music topicDetails) — instead of guessing
    from the title.

    ``channelId`` is free: ``snippet`` is already in the ``part`` list above, so
    the field arrives in this response and used to be dropped on the floor. It
    is the seed for channel enumeration — ``UC…`` → ``UU…`` (a pure string
    transform) gives the uploads playlist, and ``playlistItems.list`` then costs
    **1 unit per 50 tracks** against ``search.list``'s 100 per ~25 mixed
    results. Never guess a channel from a handle instead: ``queenofficial`` and
    ``ColdplayOfficial`` do not resolve, and a wrong guess costs a quota unit to
    discover.

    Graceful: ``{}`` on missing key / tripped quota / any error, so ranking
    degrades to the title-only heuristics rather than failing."""
    ids = [v for v in (video_ids or []) if v][:50]
    if not ids:
        return {}
    key = _api_key()
    if not key or is_quota_tripped():
        return {}
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                f"{API_BASE}/videos",
                params={"key": key, "id": ",".join(ids),
                        # ⚠️ `statistics` VEM DE GRAÇA — mesma chamada, mesma
                        # 1 unidade por 50 ids. Ele é a única medida que
                        # compara DUAS GRAVAÇÕES DA MESMA MÚSICA, que é como
                        # se escolhe o upload canônico em vez do DVD ao vivo.
                        #
                        # ⚠️ E NÃO SERVE PARA JULGAR FAMA. Medido no índice:
                        # "Dancing Queen" tinha 4.303 views e "Wish You Were
                        # Here" 41.275, porque o upload bancado era obscuro.
                        # Ele mede o VÍDEO, nunca a música — quem julga fama é
                        # `discovery.fame`, contando cenas.
                        "part": "contentDetails,snippet,topicDetails,statistics"},
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
    except httpx.HTTPError as exc:
        note_quota_error(exc)
        log.warning("youtube_enrich_failed", error=str(exc), count=len(ids))
        return {}
    out: dict[str, dict] = {}
    for it in items:
        vid = it.get("id")
        if not vid:
            continue
        cd = it.get("contentDetails") or {}
        sn = it.get("snippet") or {}
        td = it.get("topicDetails") or {}
        out[vid] = {
            "durationSeconds": _parse_iso_duration(cd.get("duration") or ""),
            "categoryId": str(sn.get("categoryId") or ""),
            "topics": list(td.get("topicCategories") or []),
            "channelId": str(sn.get("channelId") or ""),
            "title": str(sn.get("title") or ""),
            "claimedArtist": claimed_artist(sn.get("description")),
            "channelTitle": str(sn.get("channelTitle") or ""),
            "viewCount": _int_ou_none((it.get("statistics") or {}).get("viewCount")),
            # ⚠️ JÁ ESTAVA PAGO. O `snippet` desta mesma chamada traz as
            # miniaturas, e nós as descartávamos — o app desenhava um quadrado
            # colorido gerado do id enquanto o YouTube oferecia 1280x720 de
            # graça. Custo zero de cota: nenhuma chamada nova, nenhuma `part`
            # nova (`decisoes-medidas §4.80`).
            "artwork": _melhor_miniatura(sn.get("thumbnails")),
        }
    return out


def _melhor_miniatura(thumbs: object) -> str:
    """A maior miniatura que o YouTube oferece para este vídeo, ou "".

    A escada é por tamanho REAL, não por nome: nem todo vídeo tem `maxres`
    (os antigos e os de canal pequeno param em `high`), e pedir um nome que não
    existe devolveria vazio num caso que tinha imagem perfeitamente boa.

    ⚠️ E NÃO SE MONTA A URL À MÃO. `i.ytimg.com/vi/<id>/maxresdefault.jpg` é um
    padrão conhecido, mas quando o tamanho não existe o Google devolve uma
    imagem CINZA de 120x90 em vez de 404 — então o app mostraria um retângulo
    vazio achando que tinha arte. A resposta da API só lista o que existe.
    """
    if not isinstance(thumbs, dict):
        return ""
    melhor, maior = "", 0
    for t in thumbs.values():
        if not isinstance(t, dict):
            continue
        url = str(t.get("url") or "").strip()
        largura = t.get("width")
        if not url or not isinstance(largura, int):
            continue
        if largura > maior:
            melhor, maior = url, largura
    return melhor


# YouTube stamps every auto-generated ("- Topic") music upload with a fixed
# description header:
#
#   Provided to YouTube by <distributor>
#
#   <Track> · <Artist>[ · <more credits>]
#
#   <Album>
#
# The `· `-separated line is a MACHINE-WRITTEN credit from the distributor's
# delivery, not a title someone typed, which makes it the one place a channel
# states who it claims to be. That claim is exactly what has to be checked —
# see `_CLAIMED_ARTIST_RX`'s callers.
_CLAIMED_ARTIST_RX = re.compile(
    r"Provided to YouTube by .*?\n\s*\n(?P<credits>[^\n]+)\n", re.DOTALL
)


def claimed_artist(description: str | None) -> str | None:
    """The artist a `- Topic` upload claims, or `None` if it makes no claim.

    `None` covers both "not an auto-generated upload" (an artist's hand-managed
    official channel writes free-form descriptions) and "malformed header", so
    a caller must treat it as *unknown*, never as *unattributed*.
    """
    m = _CLAIMED_ARTIST_RX.search(description or "")
    if not m:
        return None
    parts = [p.strip() for p in m.group("credits").split("·")]
    # [0] is the track title; [1] is the primary artist. Anything after is
    # songwriter/producer credit, which is not who performs it.
    return parts[1] if len(parts) > 1 and parts[1] else None


def uploads_playlist_id(channel_id: str) -> str | None:
    """A channel's "all uploads" playlist id, for free.

    YouTube guarantees `UC…` (channel) ↔ `UU…` (its uploads playlist) differ
    only in that prefix, so this is a pure string transform — no `channels.list`
    call, no quota. Verified live against acdcVEVO, Metallica, Queen Official,
    LadyGagaVEVO, LuisFonsiVEVO and two `- Topic` channels; all enumerated.

    Returns `None` for anything that is not a channel id, so a caller that was
    handed a handle or a playlist id fails closed instead of requesting a
    nonexistent playlist.
    """
    cid = (channel_id or "").strip()
    if not cid.startswith("UC") or len(cid) < 10:
        return None
    return "UU" + cid[2:]


#: Canais que o YouTube respondeu 404 ao enumerar — não têm playlist de
#: uploads, e nunca terão. Em memória de propósito: é dica para a varredura
#: não girar em falso, não um fato durável sobre o canal.
_SEM_UPLOADS: set[str] = set()


def _e_404(exc: Exception) -> bool:
    """Este erro é "não existe", e não "falhou agora"?"""
    resp = getattr(exc, "response", None)
    return getattr(resp, "status_code", None) == 404


def nao_tem_uploads(channel_id: str) -> bool:
    """Este canal já respondeu 404 ao ser enumerado nesta instância.

    ⚠️ "VAZIO DESTA VEZ" E "NUNCA SERÁ ENUMERÁVEL" SÃO ESTADOS DIFERENTES, e
    confundi-los travava a varredura de colheita: ela pega os 3 primeiros
    canais rasos, os dois primeiros eram `- Topic` (404 garantido), e como "não
    rendeu" devolve a reclamação, a execução seguinte tentava os mesmos dois.
    Medido: 3 execuções seguidas colheram ZERO.
    """
    return channel_id in _SEM_UPLOADS


async def list_channel_uploads(
    channel_id: str, *, limit: int = 50, page_token: str | None = None,
) -> tuple[list[str], str | None]:
    """Video ids from a channel's uploads, **1 quota unit per 50**.

    This is the whole reason `channelId` is worth keeping. A `search.list` costs
    100 units and returns ~25 mixed results (~4.00 u/track); this costs 1 unit
    per 50 ids (~0.04 u/track once paired with `enrich_videos`) and the yield is
    pre-curated, because an artist's own channel does not upload reactions or
    tutorials.

    Returns `(video_ids, next_page_token)`. Degrades to `([], None)` on a
    missing key, a tripped breaker, or any transport error — enumeration is an
    optimisation, and a caller must always still be able to fall back to search.
    """
    playlist = uploads_playlist_id(channel_id)
    if not playlist:
        return [], None
    key = _api_key()
    if not key or is_quota_tripped():
        return [], None
    params = {
        "key": key,
        "playlistId": playlist,
        "part": "contentDetails",  # cheaper than snippet; we only need ids here
        "maxResults": str(max(1, min(int(limit or 50), 50))),
    }
    if page_token:
        params["pageToken"] = page_token
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(f"{API_BASE}/playlistItems", params=params)
            resp.raise_for_status()
            body = resp.json()
    except httpx.HTTPError as exc:
        note_quota_error(exc)
        # ⚠️ 404 NÃO É FALHA PASSAGEIRA — É "ESTE CANAL NÃO TEM UPLOADS". Os
        # canais `- Topic` que o YouTube gera para um artista não têm playlist
        # de uploads, então a derivação `UC…` → `UU…` aponta para nada.
        # Medido: 12 dos 35 canais rasos do banco são `- Topic`, e a varredura
        # de colheita ficava presa nos dois primeiros, porque quem não rende é
        # LIBERADO e volta à fila na execução seguinte.
        #
        # Registrar aqui deixa o chamador distinguir "vazio desta vez" de
        # "nunca será enumerável" — ver `nao_tem_uploads`.
        if _e_404(exc):
            _SEM_UPLOADS.add(channel_id)
        log.warning("youtube_uploads_failed", channel=channel_id[:30], error=str(exc))
        return [], None
    ids: list[str] = []
    for it in body.get("items", []):
        vid = ((it.get("contentDetails") or {}).get("videoId") or "").strip()
        if vid:
            ids.append(vid)
    log.info("youtube_uploads_ok", channel=channel_id[:30], count=len(ids))
    return ids, body.get("nextPageToken")


# Cache resolved channel ids by handle — they never change, so this avoids a
# quota unit per lookup on every refresh.
_channel_id_by_handle: dict[str, str] = {}


async def resolve_channel_live(
    handle: str, *, region: str = "US", label: str | None = None, kind: MediaKind = "tv",
) -> MediaEnvelope | None:
    """Resolve a channel's CURRENT live broadcast (by @handle) to a playable
    youtube envelope, or None when nothing is live. Used for free 24/7 sources
    (e.g. live news). region scopes the search so geo-conditioned live streams
    surface (same lesson as the CazéTV resolver)."""
    key = _api_key()
    if not key or is_quota_tripped():
        return None
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            channel_id = _channel_id_by_handle.get(handle)
            if not channel_id:
                ch = await client.get(
                    f"{API_BASE}/channels",
                    params={"key": key, "part": "id", "forHandle": handle},
                )
                ch.raise_for_status()
                items = ch.json().get("items", [])
                if not items:
                    return None
                channel_id = items[0].get("id")
                if not channel_id:
                    return None
                _channel_id_by_handle[handle] = channel_id
            resp = await client.get(
                f"{API_BASE}/search",
                params={
                    "key": key, "part": "snippet", "channelId": channel_id,
                    "type": "video", "eventType": "live", "order": "date",
                    "maxResults": 1, "regionCode": region,
                },
            )
            resp.raise_for_status()
            vids = resp.json().get("items", [])
    except httpx.HTTPError as exc:
        note_quota_error(exc)
        log.warning("channel_live_failed", handle=handle, error=str(exc))
        return None
    if not vids:
        return None
    item = vids[0]
    video_id = (item.get("id") or {}).get("videoId")
    if not video_id:
        return None
    snippet = item.get("snippet") or {}
    thumbs = snippet.get("thumbnails") or {}
    artwork = (
        thumbs.get("maxres") or thumbs.get("high") or thumbs.get("medium")
        or thumbs.get("default") or {}
    ).get("url")
    return MediaEnvelope(
        id=f"yt-live-{video_id}",
        kind=kind,
        adapter="youtube",
        title=_text(snippet.get("title"), label or "Live"),
        subtitle=label or _text(snippet.get("channelTitle"), "YouTube"),
        artwork=artwork,
        src=video_id,
        durationSeconds=None,
        isLive=True,
        provider=YOUTUBE_PROVIDER,
        reason="Live",
    )
