"""Intent extraction agent.

Routes the user's first message into mode + topic + language + practice
params via a cheap structured-output call. Used so the chat surface
never asks the user to fill an 8-field form.

This first cut uses simple keyword heuristics so the typed-only Adi path
ships without depending on a new model integration. The full Nova-Micro
backed extractor lands in the follow-on phase that adds Bedrock
structured-output for chat creation.
"""

from __future__ import annotations

import re

from hearqa_ai.intent.schemas import (
    ChatMode,
    HomePlayIntent,
    HomePlayKind,
    IntentResult,
    MediaIntent,
    PracticeSubFlavor,
)

# Aspirational media intents — features that haven't shipped yet. When
# matched, the agent short-circuits with mode="general" + mediaIntent set
# so the frontend opens the NotifyMeModal instead of producing a confused
# general-mode response. Match priority is the dict order (movies before
# music before sports …) so an ambiguous input picks the first listed.
#
# Patterns mirror the chip catalogue in
# `hearqa-website/src/features/adi/starterChipsConfig.ts` (NotifyFeature
# type) and the controller allowlist in NotifyController.VALID_FEATURES.
_MEDIA_PATTERNS: list[tuple[MediaIntent, re.Pattern[str]]] = [
    ("movies", re.compile(
        r"\b(watch (a |the |this |that )?(movie|film|video|youtube|vimeo)|"
        r"play (a |the |this )?(movie|film|video)|"
        r"see (a |the |this )?film|"
        r"\.(mp4|mov|mkv|webm)\b|youtube\.com|youtu\.be|vimeo\.com)\b",
        re.IGNORECASE,
    )),
    ("music", re.compile(
        # Verb + up to ~40 chars of intervening words (artist names, "the new",
        # adjectives etc.) + a music-shaped noun. Order matters — try the
        # specific verbs first, then bare URLs / file extensions.
        r"(\blisten to[\w\s'’]{0,40}(album|song|playlist|track|music|tune|band)\b|"
        r"\bplay[\w\s'’]{0,40}(album|song|playlist|track|tune)\b|"
        r"\blisten to (spotify|soundcloud)\b|"
        r"spotify\.com|soundcloud\.com|\.mp3\b)",
        re.IGNORECASE,
    )),
    ("sports", re.compile(
        r"\b(watch the (game|match|race|tournament)|live (soccer|football|"
        r"basketball|baseball|hockey|tennis|cricket|rugby)|nba|nfl|mlb|"
        r"premier league|champions league|world cup)\b",
        re.IGNORECASE,
    )),
    ("podcasts", re.compile(
        r"\b(listen to (a |the |this )?podcast|podcast episode|"
        r"podcast (about|on)|i'?m listening to a podcast)\b",
        re.IGNORECASE,
    )),
    ("news", re.compile(
        r"\b(watch the news|news briefing|live news (broadcast|stream)|"
        r"news (channel|update))\b",
        re.IGNORECASE,
    )),
    # ⚠️ `iptv` e `m3u8` SÃO VOCABULÁRIO DO USUÁRIO, não referência a código.
    # O módulo de IPTV saiu em 2026-12; quem digita "iptv" continua querendo TV
    # ao vivo, e hoje a resposta é o catálogo curado de canais gratuitos. Tirar
    # a palavra do regex não apaga o pedido — só deixa de entendê-lo.
    ("tv", re.compile(
        r"\b(watch (live )?tv|tv show|tv series|live (tv |television )?(stream|broadcast)|"
        r"m3u8|iptv|hbo|netflix series)\b",
        re.IGNORECASE,
    )),
]


def _detect_media_intent(text: str) -> MediaIntent | None:
    """First-match wins; see `_MEDIA_PATTERNS` ordering rationale above."""
    for feature, pattern in _MEDIA_PATTERNS:
        if pattern.search(text):
            return feature
    return None


# Wave B — verb prefixes for "play X" / "watch X" / "listen to X". The
# captured group is the query to forward to /v1/home/play.
#
# Ordering rule: match the MOST-SPECIFIC noun anchor first (audiobook,
# podcast, sports, movie keywords). Bare "watch X" defaults to live_tv
# only when X looks like a channel (uppercase letters, "news", "TV") —
# otherwise default to movie. "play X" / "listen to X" default to music
# unless an explicit noun anchor flips them.
_HOME_PLAY_PATTERNS: list[tuple[HomePlayKind, re.Pattern[str]]] = [
    # Audiobook — explicit anchor wins regardless of verb
    ("audiobook", re.compile(
        r"\b(?:read|listen to|play)(?: me)?(?: the| an| a)? (.+?) (?:audio ?book|on librivox)\b",
        re.IGNORECASE,
    )),
    ("audiobook", re.compile(
        r"\b(?:read|listen to|play)(?: me)?(?: the| an| a)? (?:audio ?book|librivox)(?: of| on)? (.+)",
        re.IGNORECASE,
    )),
    # Podcast — explicit anchor
    ("podcast", re.compile(
        r"\b(?:play|listen to)(?: the)?(?: latest)? (.+?) (?:podcast(?: episode)?)\b",
        re.IGNORECASE,
    )),
    # Sports — explicit game/match/race/fight anchor
    ("sports", re.compile(
        r"\b(?:watch|put on)(?: the| a| an)? (.+?) (?:game|match|race|fight|tournament)\b",
        re.IGNORECASE,
    )),
    # News (channel) — "watch the news" / "play the news" / "put on the news"
    ("live_tv", re.compile(
        r"\b(?:watch|put on|play|tune (?:in )?to)(?: the)? (news(?: channel)?)\b",
        re.IGNORECASE,
    )),
    # Live channel switching — "tune to", "switch to", "flip to", "change to"
    ("live_tv", re.compile(
        r"\b(?:tune (?:in )?to|switch to|change to|flip to)(?: the)?(?: live)? (.+)",
        re.IGNORECASE,
    )),
    # Movie — explicit noun anchor
    ("movie", re.compile(
        r"\bwatch(?: me)?(?: the| a| an)? (.+?) (?:movie|film|documentary)\b",
        re.IGNORECASE,
    )),
    # Generic "watch X" — without a more specific anchor, treat as movie
    # / video content. The frontend ranker can still refine via the
    # /v1/home/play kind hint.
    ("movie", re.compile(
        r"\bwatch(?: me)?(?: the| a| an)? (.+)",
        re.IGNORECASE,
    )),
    # Music — "listen to X" / "play X" / "play X by Y". Default for ambiguous
    # audio asks. NOTE: "put on" is deliberately NOT here — it's handled by the
    # music-STATION detector below (gated on a musical object) so "put on a
    # movie / podcast" is not mis-claimed as music. Adding "put on" to this
    # catch-all regressed those (it stole every "put on <anything>").
    ("music", re.compile(
        r"\b(?:listen to|play)(?: me)?(?: some)? (.+)",
        re.IGNORECASE,
    )),
]


# STATION nouns — words that signal "a continuous station" wherever they appear
# in the object ("classical MUSIC", "lofi RADIO", "some good SONGS", "a MIX").
_STATION_NOUN_RE = re.compile(
    r"\b(?:music|musica|música|radio|station|mix|playlist|tunes?|songs?|beats)\b",
    re.IGNORECASE,
)
# GENRE / MOOD tokens — these signal a station ONLY when the object IS one (a
# bare genre/mood), never when merely embedded in a name. Anchored full-match so
# "play jazz" → station but "play Daft Punk" / "play Get Lucky" → one-shot
# (the substring "punk" must NOT hijack a specific-song ask).
_GENRE_MOOD_RE = re.compile(
    r"^(?:jazz|lo-?fi|rock|pop|hip ?hop|rap|samba|pagode|sertanejo|mpb|funk|"
    r"forr[oó]|ax[eé]|classical|orchestral|piano|instrumental|electronic|edm|"
    r"house|techno|trance|metal|punk|country|reggae|reggaeton|blues|soul|"
    r"r&b|rnb|indie|k-?pop|j-?pop|gospel|chill(?:out)?|ambient|focus|study|"
    r"workout|gym|party|relax(?:ing)?|sleep|coffee ?shop|lounge)$",
    re.IGNORECASE,
)

# Imperative that starts a music STATION: a play/put-on/start/turn-on verb whose
# OBJECT names music. Broader verb set than the one-shot music catch-all
# ("start"/"turn on" included), but GATED on a musical object (below) so
# "put on a movie" / "start a meeting" never land here. This is what makes
# "put on some music", "play some jazz", "start a lofi radio", "play classical
# music" all become continuous stations, while "play Bohemian Rhapsody" / "play
# Daft Punk" (a specific track/artist) stay one-shots.
_STATION_VERB_RE = re.compile(
    r"\b(?:listen to|play|put on|start|turn on)(?: me)?(?: some| a| an| the)* (.+)$",
    re.IGNORECASE,
)


def _detect_music_station(text: str) -> str | None:
    """If ``text`` is an imperative to start a MUSIC STATION, return the seed
    query; otherwise None. A station is signalled by a station NOUN anywhere in
    the object (music/radio/station/songs/mix/…) OR by the object BEING a bare
    genre/mood. Gated this way so non-music "put on …" asks and specific-song
    asks whose names merely contain a genre word ("Daft Punk") fall through to
    the normal pattern router."""
    m = _STATION_VERB_RE.search(text)
    if not m:
        return None
    obj = (m.group(1) or "").strip()
    if not obj:
        return None
    if _STATION_NOUN_RE.search(obj) or _GENRE_MOOD_RE.match(obj):
        return obj[:200]
    return None


# Generic noise stripped from the captured query so the search hits real
# titles rather than the imperative wrapper. Kept short — too aggressive
# and "Get Lucky" loses meaning.
_QUERY_NOISE = re.compile(
    r"^\s*(?:that |this )?(?:song|track|video)\s+",
    re.IGNORECASE,
)


# Informational / recommendation markers. When present, the message is a
# request for SUGGESTIONS, not an explicit command to start playback — so the
# instant-play fast path MUST NOT fire. The agentic chat handles these (it
# calls the recommend_media tool and returns choosable cards). This guards
# against "recommend me horror movies" / "play something like X" auto-playing.
_RECOMMEND_MARKERS = re.compile(
    r"\b(recommend|recommendation|suggest|suggestion|ideas?|options?|"
    r"what should|which should|any good|some good|something (?:like|good)|"
    r"like this|similar to|more like|best |good (?:movies?|songs?|shows?|music))\b",
    re.IGNORECASE,
)


def _extract_home_play(text: str) -> HomePlayIntent | None:
    """Match a "play / watch / listen to X" pattern and return the parsed
    envelope. Returns None when the input doesn't look like an explicit
    home-play ask.

    The frontend can refine the result with its own ranker once /v1/home/play
    returns provider candidates."""
    stripped = text.strip().rstrip(".!?,")
    if not stripped:
        return None

    # Too short to be a useful query.
    if len(stripped.split()) < 2:
        return None

    # Music STATION (continuous radio) — checked BEFORE the recommend guard so an
    # explicit "play some good music" / "put on some jazz" starts a station
    # instead of being mistaken for a recommendation ask. Gated on a musical
    # object, so non-music "put on …" asks fall through to the routers below.
    station_seed = _detect_music_station(stripped)
    if station_seed is not None:
        return HomePlayIntent(query=station_seed, kind="music", continuous=True)

    # Informational ask (recommend / suggest / "something like") → never
    # instant-play; let the agentic chat recommend instead.
    if _RECOMMEND_MARKERS.search(stripped):
        return None

    for kind, pattern in _HOME_PLAY_PATTERNS:
        match = pattern.search(stripped)
        if not match:
            continue
        query = (match.group(1) or "").strip()
        query = _QUERY_NOISE.sub("", query).strip()
        if not query or len(query) < 2:
            continue
        # Specific song / video here (the station case is handled above), so this
        # is a one-shot play.
        return HomePlayIntent(query=query[:200], kind=kind, continuous=False)
    return None


_LIVE_AUDIO_HINTS = re.compile(
    r"\b(interview|interviewer|zoom|meet|teams|webex|google meet|call|"
    r"listen along|listening|listen to my|"
    r"oral|presentation q&a|sales call|client call|customer call|"
    r"phone screen|standup|stand-up|"
    r"job interview|technical interview|behavioral interview|"
    r"on a call|in a meeting|meeting now|recruiter (call|chat)|"
    r"pitch (call|meeting)|investor meeting|"
    r"the interviewer (just|is|will))\b",
    re.IGNORECASE,
)

_LIVE_VISUAL_HINTS = re.compile(
    r"\b(quiz|coursera|moodle|canvas|hubspot|trailhead|"
    r"linkedin learning|take[- ]home|unproctored|"
    r"online cert)\b",
    re.IGNORECASE,
)

_PRACTICE_HINTS = re.compile(
    r"\b(practice|drill|quiz me|mock|rehearse|prepare for|"
    r"prep for|study session|practice round)\b",
    re.IGNORECASE,
)

_CODING_HINTS = re.compile(
    r"\b(leetcode|hackerrank|coding|algorithm|data structure|"
    r"programming|code review|whiteboard)\b",
    re.IGNORECASE,
)

_COUNT_HINTS = re.compile(r"\b(\d{1,3})\s+(questions?|problems?|drills?|rounds?)\b", re.IGNORECASE)

_LANGUAGE_HINTS = {
    "portuguese": "pt",
    "português": "pt",
    "spanish": "es",
    "español": "es",
    "japanese": "ja",
    "korean": "ko",
    "hindi": "hi",
    "french": "fr",
    "german": "de",
}


def extract_intent_heuristic(user_input: str) -> IntentResult:
    """Synchronous keyword-based extractor.

    Picks the most-specific signal: Practice beats Live-audio, Coding
    beats Q&A. Falls back to ``adi_general``. Reasonable for the
    coexistence window; the Nova-Micro extractor takes over in a
    follow-on phase.
    """
    text = user_input.strip()
    if not text:
        return IntentResult(mode="general")

    # Wave B — structured "play X" envelope. When this fires, the frontend
    # calls /v1/home/play directly and plays via the persistent home player
    # instead of running a chat turn.
    home_play = _extract_home_play(text)
    if home_play is not None:
        return IntentResult(
            mode="general",
            homePlay=home_play,
            topic=_topic_from_input(text),
        )

    # Legacy coarse media-intent path — still used by the notify-me chips
    # for features that haven't shipped yet. Kept around until those chips
    # are retired in Wave D's provider backfills.
    media = _detect_media_intent(text)
    if media is not None:
        return IntentResult(mode="general", mediaIntent=media, topic=_topic_from_input(text))

    is_practice = bool(_PRACTICE_HINTS.search(text))
    is_coding = bool(_CODING_HINTS.search(text))
    is_live_audio = bool(_LIVE_AUDIO_HINTS.search(text))
    is_live_visual = bool(_LIVE_VISUAL_HINTS.search(text))

    mode: ChatMode = "general"
    practice_sub_flavor: PracticeSubFlavor | None = None

    if is_practice:
        mode = "practice"
        practice_sub_flavor = "coding" if is_coding else "qa"
    elif is_live_visual:
        mode = "live_visual"
    elif is_live_audio:
        mode = "live_audio"
    elif is_coding:
        mode = "practice"
        practice_sub_flavor = "coding"

    question_count: int | None = None
    count_match = _COUNT_HINTS.search(text)
    if count_match:
        try:
            n = int(count_match.group(1))
            if 1 <= n <= 100:
                question_count = n
        except ValueError:
            pass

    language: str | None = None
    lower = text.lower()
    for keyword, code in _LANGUAGE_HINTS.items():
        if keyword in lower:
            language = code
            break

    documents_to_attach = bool(
        re.search(r"\b(upload|attach|pdf|slide|notes|study materials?)\b", text, re.IGNORECASE),
    )

    return IntentResult(
        mode=mode,
        topic=_topic_from_input(text),
        language=language,
        practiceSubFlavor=practice_sub_flavor,
        practiceQuestionCount=question_count,
        documentsToAttach=documents_to_attach,
        needsClarification=None,
    )


def _topic_from_input(text: str) -> str | None:
    """Pick a short topic label from the input. Strips imperatives and
    returns the most-specific noun phrase shape we can detect cheaply."""
    stripped = re.sub(
        r"^(quiz me( on)?|practice|help me( with)?|prepare for|"
        r"listen along to|listen to|i have|i'm taking|i'm prepping for)",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    ).strip(" ,.")
    if not stripped:
        return None
    return stripped[:80]


# Cheap gate deciding whether a bare-"general" utterance is worth an LLM look. A real
# media command is SHORT and not a question; long text / wh-questions are chat and skip
# the LLM entirely — that's what keeps idle + per-utterance cost ≈ 0.
_WH_PREFIXES = (
    "what", "why", "how", "who", "when", "where", "which", "whats", "what's",
    "can you", "could you", "would you", "tell me", "explain", "is ", "are ",
    "do ", "does ", "should ", "help me understand",
)


def _maybe_media_ask(text: str) -> bool:
    t = (text or "").strip()
    if not t or t.endswith("?"):
        return False
    if len(t.split()) > 9:                       # long → a chat/question, not a command
        return False
    low = t.lower()
    return not any(low.startswith(w) for w in _WH_PREFIXES)


async def extract_intent(user_input: str) -> IntentResult:
    """Intent extraction: the heuristic FIRST (free), then the model for whatever
    it could not read, cached forever by folded utterance. Falls back to the
    heuristic on any LLM error/timeout — the voice path never wedges.

    ⚠️ THE HEURISTIC IS ENGLISH-ONLY IN PRACTICE, and this docstring used to
    claim it "covers the bulk at $0". Measured 2026-08-18 across the eight
    locales this product ships in:

        play metallica      -> resolved free
        toca metallica      -> missed
        pon / spiele / mets -> missed
        メタリカ / 메탈리카 / मेटालिका  -> missed

    One of eleven, and the one was English. So for every non-Anglophone
    listener — the catalogue this product exists to reach — the model is not a
    residual, it is THE path, and its latency and availability are on the
    critical path for them and not for an English speaker.

    That is why a retired model was invisible for so long: English kept
    working. Do not read the ladder as "cheap fast path plus rare fallback"
    without checking which language the request is in.

    The `pydantic_ai`/Bedrock imports are LAZY (inside the branch) so callers that only
    ever hit the heuristic don't pay the import cost at Lambda cold start."""
    heur = extract_intent_heuristic(user_input)
    # A confident heuristic signal (play / media / practice / live hint) → return at $0.
    if heur.homePlay or heur.mediaIntent or heur.mode != "general":
        return heur
    # Bare general — only pay for an LLM look when it reads like a short media command.
    if not _maybe_media_ask(user_input):
        return heur

    from hearqa_ai.intent.intent_cache import get_cached_play, put_cached_play
    from hearqa_ai.intent.llm_extractor import extract_play_llm

    data = await get_cached_play(user_input)
    if data is None:
        data = await extract_play_llm(user_input)
        if data is not None:
            await put_cached_play(user_input, data)
    if not data or data.get("is_recommendation") or not data.get("is_play"):
        return heur   # not a play command (or a "recommend me…" ask) → leave as general
    query = (data.get("query") or "").strip()
    if len(query) < 2:
        return heur
    return IntentResult(
        mode="general",
        homePlay=HomePlayIntent(
            query=query[:200], kind=data.get("kind"), continuous=bool(data.get("continuous")),
        ),
        topic=_topic_from_input(user_input),
    )
