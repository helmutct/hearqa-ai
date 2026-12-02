"""Shared Pydantic shapes for Home-mode discovery + playback.

Mirrors the TypeScript types in `hearqa-website/src/features/home/intent/types.ts`
so the JSON exchanged on the wire is type-safe both sides.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MediaKind = Literal[
    "music", "movie", "tv", "live_tv", "sports", "podcast", "audiobook",
]
AdapterKind = Literal[
    "hls", "dash", "direct", "youtube", "spotify-embed", "soundcloud",
    "vimeo", "twitch", "iptv-channel",
]


class ProviderRef(BaseModel):
    id: str
    label: str
    logo: str | None = None
    # Where the source came from. "user" = the caller's own (BYO) playlist —
    # drives provenance-aware failure copy ("your source looks unreliable").
    # "platform" / unset = official platform content (YouTube/TMDB/etc.).
    origin: str | None = None


class CaptionTrack(BaseModel):
    """A sidecar subtitle/caption track for a direct-file source (HLS/DASH
    carry their own tracks in-manifest; this is for adapter='direct' where
    the browser can't discover captions on its own).

    ``url`` must be a WebVTT file the browser can load as a ``<track>``
    (https on the secure PWA). ``kind`` distinguishes SDH ('captions') from
    plain translation subtitles ('subtitles'). ``default`` hints the player
    to auto-show this track when it matches the user's preferred language."""

    url: str
    lang: str  # ISO 639-1 / BCP-47 (e.g. 'en', 'pt-BR')
    label: str
    kind: Literal["subtitles", "captions"] = "subtitles"
    default: bool = False


class MediaEnvelope(BaseModel):
    """A single playable result. Returned by /v1/home/play."""

    id: str
    kind: MediaKind
    adapter: AdapterKind
    title: str
    subtitle: str | None = None
    artwork: str | None = None
    src: str
    """Playback source. For adapter='youtube' this is the videoId.
    For adapter='hls' / 'dash' / 'direct' this is the stream URL."""
    durationSeconds: float | None = None
    isLive: bool = False
    provider: ProviderRef
    reason: str | None = None
    """Optional human-readable rationale shown on the result card (e.g.,
    'Official channel', 'CC-BY', 'Public domain'). Drives the badge slot."""
    captionTracks: list[CaptionTrack] = Field(default_factory=list)
    """Sidecar WebVTT subtitle tracks for direct-file playback. Empty for
    HLS/DASH (their tracks live in-manifest) and most sources."""
    version: str | None = None
    """What KIND of upload this is: 'official_video', 'lyric_video',
    'official_audio', 'audio_only' or 'unknown'.

    Already computed by `search._classify_version` to RANK results (a real clip
    outranks a frozen-image audio upload) and, until now, thrown away — the
    client had no way to know it was holding a music video rather than a static
    image with sound. It is the signal behind showing the actual video instead
    of the artwork card, which is worth doing for the ~7% that are real clips
    and actively worse for the 93% that are a still frame.

    Advisory, and deliberately not a promise: a missing or unknown value simply
    means "treat it as audio", which is today's behaviour everywhere."""
    achadoPor: str | None = None
    """QUAL BUSCA TROUXE ESTA FAIXA — a semente, não a fonte.

    ⚠️ EXISTE PORQUE A PERGUNTA MAIS BARATA NÃO TINHA RESPOSTA. Medido no pool
    vivo de `forro`: 16 das 45 faixas guardadas são resultados de uma busca
    pelo cantor *Xangai*, e com elas entraram Orange Caramel (k-pop, "Shanghai
    Romance"), Nicki Minaj ("Shanghai") e Lee Marrow (italo-disco de 1985).
    Investigar "como isso entrou?" foi impossível: a linha guardada tem título,
    canal e id do vídeo, e NADA sobre qual pedido a trouxe. "Xangai - Estampas
    Eucalol" e "Luiz Gonzaga - Asa Branca" são, no pool, igualmente anônimas.

    O rastro (`funil.origem`) sabe disso DURANTE a requisição e perde ao
    gravar: o log guarda uma contagem por fonte, nunca o par faixa→semente. E
    o pool não tem prazo de validade, então o anonimato é permanente.

    ⚠️ É PROCEDÊNCIA, NÃO DECISÃO. Nada lê este campo para ordenar, filtrar ou
    pontuar — se um dia ler, vira régua pela porta dos fundos: "faixa trazida
    pela semente X vale menos" é exatamente a regra-por-nome que este produto
    recusa. Ele serve a quem investiga uma lista errada, e só.

    Ausente no que já está salvo, e isso é correto: o passado não é
    reconstruível, e inventar uma semente seria pior que admitir que não se
    sabe."""


class WatchProvider(BaseModel):
    """One streaming service that carries a title, in a given region.

    ``type`` distinguishes how it's available so the UI can group them
    ('Stream' vs 'Rent' vs 'Buy' vs 'Free'). ``deepLink`` is the region's
    JustWatch link TMDB returns (per-title, not per-provider — TMDB only
    exposes one link per title), so it's carried on the parent result."""

    name: str
    logo: str | None = None
    type: Literal["stream", "rent", "buy", "free", "ads"]


class WhereToWatchResult(BaseModel):
    """Informational 'where can I watch <title>' answer — NOT a playable
    envelope. Surfaced when a title isn't freely playable in-app so Adi can
    still point the user to a legal option (official deep-links) instead of a
    dead end. Sourced from TMDB (watch-provider data powered by JustWatch);
    attribution is mandatory per TMDB's terms."""

    title: str
    year: str | None = None
    mediaType: Literal["movie", "tv"]
    poster: str | None = None
    overview: str | None = None
    region: str
    """ISO 3166-1 alpha-2 the provider list is scoped to (e.g. 'BR')."""
    providers: list[WatchProvider] = Field(default_factory=list)
    deepLink: str | None = None
    """JustWatch link (from TMDB) for the title in this region — opens the
    full provider list with working out-links. None when TMDB has no link."""
    tmdbUrl: str | None = None
    attribution: str = "Source: TMDB & JustWatch"


class PlayRequest(BaseModel):
    """Input for /v1/home/play."""

    query: str = Field(..., min_length=1, max_length=500)
    kind: MediaKind | None = None
    """Optional hint from the intent classifier. When None the ranker
    infers from the query terms."""
    country: str | None = Field(default=None, max_length=4)
    """ISO 3166-1 alpha-2. Drives provider selection for region-gated
    sources (currently only IA's geo-flagged collections)."""
    lang: str | None = Field(default=None, max_length=8)
    """Optional ISO-639-1 relevanceLanguage hint (the user's stated music
    language) — biases YouTube toward the language they listen in."""
    limit: int = Field(default=12, ge=1, le=30)
    """Max candidates to return. Single-best plays first; the rest land
    in DisambiguationCards."""
    alternatives: list[str] = Field(default_factory=list, max_length=5)
    """Other things the speech recogniser thought it heard, best first,
    NOT including `query` (which is always its top pick).

    Empty for typed input. For voice, the recogniser ranks several
    hypotheses and every caller used to read only the first — but for a
    song or artist name the correct reading is frequently not first,
    especially when the speaker isn't native to the language of the name
    they're saying. A Brazilian asking for an English band is decoded
    through a Portuguese lexicon, so "pink floyd" may arrive as
    "pinky floid" at rank 1 and correctly at rank 3.

    Accepted and validated now; the ranker starts consuming them when the
    relevance floor lands, so a client can ship this ahead of the server
    logic without changing any behaviour.
    """
    llm_alternatives: list[str] = Field(default_factory=list, max_length=3)
    """Readings from the AUDIO-INTENT model: the artist and title it heard,
    each written in the script native to the NAME rather than to the language
    of the sentence around it.

    DELIBERATELY SEPARATE FROM `alternatives`, which carries a speech
    recogniser's other guesses at the same sound. The two look alike and are
    trusted differently: a model reading may win the single PAID provider
    fan-out, a phonetic guess may not — that is how 100 YouTube units get
    spent on "pinque floid". Folding them into one field would make the
    distinction unexpressible and the filter that depends on it meaningless.

    Empty for typed input and for the recogniser path. Capped at 3 because
    the model returns at most an artist and a title.
    """
    exclude: list[str] = Field(default_factory=list, max_length=10)
    """Sources (videoIds / stream URLs) the user has already rejected.

    THE PROBLEM THIS SOLVES: thousands of songs share a title. "hello" plays
    Lionel Richie, "believe" plays The Bravery, "angel" plays Halle — each a
    defensible pick, but the user who meant Adele, Cher or Sarah McLachlan had
    **no route to them at all**. Measured in production: all three return a
    winner with ZERO candidates, because a resolution-index hit short-circuits
    with `[]`. There is nothing to tap.

    This is NOT a ranking problem — both songs are real and popular, so there
    is no "more correct" winner for the ranker to find or for background
    re-verification to heal toward. What was missing is the escape hatch.

    Deliberately an EXCLUSION, not a list of ambiguous titles: a curated list
    decays exactly like the country seed tables did, and there are thousands of
    shared titles. This works for every one of them without knowing any.

    Sending anything here bypasses the frozen single answer and re-searches,
    which costs quota — so it is driven by an explicit user action ("not this
    one?"), never sent automatically.
    """
    backgroundCapable: bool = False
    """The listener asked for playback that survives the screen locking.

    THE SAME FLAG `RadioRequest` CARRIES, and `/play` needs it for a reason
    that only appeared once the queue moved server-side: it is part of the
    station pool's KEY.

    That is correct — a pool written for someone who wants direct audio must
    not be served to someone who did not ask (`station_pool.pool_key` records
    the measurement). But it means reading with the wrong value misses every
    warm pool. Measured on production before this field existed:

        Metallica   bg=False: 0 tracks   bg=True: 19
        Cranberries bg=False: 0          bg=True: 34

    So a queue built without it read an empty pool and fell back to the
    artist's own catalogue alone — which is why a first queue was 5-8 tracks
    instead of twenty."""


class PlaybackFailedRequest(BaseModel):
    """Input for /v1/home/playback-failed."""

    query: str = Field("", max_length=500)
    """The query whose stored resolution produced the dead video.

    OPTIONAL, and that is the fix for a whole class of dead track. It used to be
    required, and only SEARCH results carry a query — so a video that died after
    being pooled into a station could never be reported at all. It was served,
    skipped, and served again on the next visit, for every listener, forever.
    A station sends `seed` instead."""
    seed: str | None = Field(None, max_length=200)
    """The station this track was playing on, when it was not a search result.
    Lets the server evict from that station's pool, which `query` cannot
    address."""
    videoId: str = Field(..., min_length=1, max_length=64)
    """What the client actually tried to play. Checked against the stored
    row before anything is dropped, so a stale client cannot evict a
    resolution that has since been corrected."""
    reason: Literal["unavailable", "embed_blocked"]
    """Why it failed. ONLY these two evict.

    They mean the video is gone or can never be embedded — a permanent
    property of the upload, which is exactly what the index claims to
    store. Network drops, decode errors and autoplay blocks are properties
    of the CLIENT's moment and must not evict: treating them as evidence
    would let one user on a bad connection clear entries for everyone."""


class PlaybackFailedResponse(BaseModel):
    ok: bool = True
    forgotten: bool = False
    """True when a resolution was actually dropped. False when the row was
    already gone, or the videoId didn't match what we have stored."""


class PlayResponse(BaseModel):
    """Output of /v1/home/play."""

    message: str
    """One-sentence summary Adi says back to the user ('Playing X.',
    'Found 5 versions — which one?', 'Couldn't find that, try …')."""
    envelope: MediaEnvelope | None = None
    """The auto-play candidate when the ranker has a clear winner."""
    candidates: list[MediaEnvelope] = Field(default_factory=list)
    """Disambiguation candidates when no single winner emerged."""
    station: str = ""
    """Non-empty when the query asked for a VIBE, not a thing.

    Carries the seed to start a station with (`/v1/home/radio`, `genre=true`).
    A genre, mood or era has no single right answer, and answering it like a
    title is how "samba" returned a Romanian pop song while the station engine
    returned Alcione, Arlindo Cruz and Cartola for the same word.

    The envelope is still populated, so a client that ignores this field keeps
    today's behaviour exactly — it plays something reasonable rather than
    nothing."""
    abstained: bool = False
    """True when the ranker DECLINED to pick rather than finding nothing.

    Distinct from an empty result, and the clients need the difference:
    "I'm not sure I got that — did you mean one of these?" is a different
    message from "nothing matched", and only the first one should offer
    choices. Without this flag a client cannot tell a deliberate refusal
    from a miss, and the safest reading of an ambiguous response is to
    play the first candidate — which is exactly the coin flip the server
    refused to make."""
    queue: list[MediaEnvelope] = Field(default_factory=list)
    """What plays AFTER `envelope`, in order. The up-next list.

    NOT `candidates`. That field is a QUESTION ("did you mean one of these?")
    and is filled only when the ranker abstained or when an artist ask returns
    a browse list. This is the ANSWER's continuation: what the listener hears
    next if they touch nothing.

    WHY THIS FIELD EXISTS — the bug it ends. Every queue in this product used
    to be assembled on the CLIENT, by a second, un-awaited HTTP call that four
    of five play call-sites simply never made. Forgetting was not a type error
    and broke no test; it just produced a queue of one and silence after the
    first track. The guarantee lived in an optional side effect, so every new
    screen re-opened the hole, and the same bug was reported and "fixed"
    several times.

    Putting it in the response makes it a fact about the answer rather than a
    protocol both sides must remember — and it fixes the website, the TV app
    and the Alexa relay for free, none of which had the client-side logic at
    all (`homePlayerSingleton.ts` has none to this day).

    Every member is judged, fame-ordered and band-shuffled by the station
    engine, so "only famous songs, good quality, never the same twice" holds by
    construction rather than by a second implementation."""
    queueSeed: str = ""
    """What `queue` was built FROM, so the client can refill it via
    `/v1/home/radio` without re-deriving the seed.

    Re-deriving on the client is what `continuationFor` did, and it guessed
    from the envelope's subtitle: an empty artist produced no seed, no station
    and no queue. The server has just resolved the query and knows the answer;
    saying so removes the guess."""
    queueGenre: bool = False
    """Whether `queueSeed` names a TAG rather than an artist. Echoed back on
    refill so page 2 uses the same engine page 1 did."""


# ---------------------------------------------------------------------------
# Radio — the continuous-station contract.
#
# MOVED HERE FROM `router.py`, where these three sat while `PlayRequest` /
# `PlayResponse` lived in this file. The split was arbitrary and it had a cost:
# nobody reading the play contract saw the station contract beside it, which is
# part of why `PlayResponse` never grew the queue field it needed — the two
# halves of "what does the client get to play next" were in different files.
# ---------------------------------------------------------------------------

class RadioRequest(BaseModel):
    """Fetch the next batch of tracks for a continuous music station.

    ``seed`` is the station identity (artist / track / genre / mood); empty or a
    generic word ("music", "songs") starts a broad popular station. ``exclude``
    carries the ids the client already has (current queue + its recently-played
    ring) so refills never repeat — the backend ALSO excludes the user's
    server-side play history on top of this."""

    seed: str = Field(default="", max_length=200)
    country: str | None = Field(default=None, max_length=4)
    exclude: list[str] = Field(default_factory=list, max_length=500)
    limit: int = Field(default=15, ge=1, le=30)
    # The currently-playing artist(s), sent on refills so the station drifts
    # through the similarity graph (YouTube-autoplay style) and never ends.
    evolve: list[str] = Field(default_factory=list, max_length=8)
    # Refill index — bumped each refill so the backend rotates through fresh seed
    # variations (different popular searches) → an endless station.
    page: int = Field(default=0, ge=0, le=10000)
    # relevanceLanguage hint — a regional chip's native language (e.g. "pt" for
    # Sertanejo) or the user's stated music language, so the station returns the
    # authentic local catalog rather than English-biased results.
    lang: str | None = Field(default=None, max_length=8)
    # Station character: 'familiar' (recognizable hits) | 'balanced' (default) |
    # 'discover' (deeper/newer cuts). Genre/mood chips lean familiar; "play X
    # around this track" stays balanced (drifts with what's playing).
    familiarity: str | None = Field(default=None, max_length=12)
    # True for a GENRE/mood/decade/regional chip (a TAG, not an artist/track) →
    # seed from the genre's TOP ARTISTS rather than artist-similarity on the
    # phrase. False for For-You / Trending / "play X" artist stations.
    #
    # ⚠️ `None` É ABSTENÇÃO, E NÃO `False` — o cliente não sabe, e dizer que
    # sabe é o defeito.
    #
    # Este campo é uma decisão do SERVIDOR: `queue_builder.seed_for()` devolve
    # `(seed, genre)` juntos, e o `/play` os ecoa ao cliente para que o refil
    # use o mesmo motor. Um cliente que perde o eco no caminho — três
    # posicionais opcionais no portal, uma rota interna que só repassa `seed` —
    # mandava o default `False`, e `False` não é "não sei".
    #
    # ⚠️ E A AUSÊNCIA NÃO ERRAVA NADA: ela ESCOLHIA OUTRA LINHA DO BANCO.
    # `station_pool.pool_key` usa `genre` para decidir se o mercado entra na
    # chave, então um `genre` perdido lê e ESCREVE num pool paralelo, com o
    # `country`/`lang` do pedido silenciosamente descartados. Medido em
    # produção, o mesmo ouvinte pedindo a mesma coisa:
    #
    #     s8|samba|br|pt   178 faixas — Jorge Ben, Candeia, Fundo de Quintal
    #     s8|samba||        44 faixas — sambas-enredo de 2027, dubstep, natal
    #
    # ⚠️ ESTA É A TERCEIRA VEZ desta mesma armadilha, o que diz que o defeito é
    # do FORMATO e não dos chamadores: `background_capable` já a causou
    # (`queue_builder` hardcoded `False` lia 0 faixas onde havia 19), e o
    # refresh do pool já a causou ("sem ele o refresh grava numa chave
    # diferente daquela de onde leu"). Corrigir chamador por chamador foi o que
    # deixou o terceiro acontecer.
    #
    # Com `None`, quem não sabe ABSTÉM e o servidor resolve — a mesma regra que
    # este projeto já aplica a fama, atribuição e ao juiz de gravação.
    genre: bool | None = None
    # The listener has asked for playback that survives the screen locking
    # ("Prefer background-capable" in Settings).
    #
    # WHY THE BACKEND NEEDS TO KNOW. The station builder hard-drops every
    # non-YouTube track (`radio.py`: "music stations play YouTube only"), which
    # is the right default — a CC catalogue makes a worse genre station. But it
    # runs BEFORE the client sees anything, so the client-side
    # `preferBackgroundCapable` reorder has nothing left to prefer: on a
    # station, a setting whose help text promises "lets music keep playing with
    # the screen off" could not affect a single track.
    #
    # This does not disable that filter — it lets a direct-audio track SURVIVE
    # it so the client's own preference can then rank it. Off by default, so
    # the station quality decision is unchanged for everyone who has not asked.
    backgroundCapable: bool = False

    @property
    def is_genre(self) -> bool:
        """`genre` resolvido — a abstenção do cliente decidida pelo servidor.

        ⚠️ TODA ROTA LÊ ISTO, NUNCA `req.genre` CRU. É o que impede o defeito de
        voltar por um chamador novo: o campo bruto carrega `None`, e quem o usa
        sem resolver escolhe a linha errada do banco.

        A REGRA, e ela não é um palpite: o catálogo de estações do app vive
        NESTE servidor (`stations.ALL_STATIONS`), com o `seed` e o `genre` de
        cada uma. Se a semente é uma delas, a resposta é um fato local — sem
        rede, sem modelo, sem heurística de string.

        ⚠️ E O RESTO ABSTÉM PARA `False`, que é a resposta segura: uma semente
        fora do catálogo é o que o `/play` produz a partir de um ARTISTA
        resolvido (`seed_for` devolve o nome do artista com `genre=False`), e
        `pool_key` já ignora o mercado nesse caso — então ler como artista não
        divide linha nenhuma.

        ⚠️ NÃO TENTAR "SE VEIO country, É GÊNERO". Parece equivalente e é FALSO,
        medido: `musicPlayerSingleton.ts:1120` envia `genre: false` COM
        `country` e `lang` numa estação de ARTISTA. Uma estação de artista
        manda o mercado.
        """
        if self.genre is not None:
            return self.genre
        from hearqa_ai.home.stations import is_station_seed

        return is_station_seed(self.seed)


class RadioResponse(BaseModel):
    items: list[MediaEnvelope] = Field(default_factory=list)

    #: A cena que está tocando quando NÃO era a pedida. `None` = é o pedido.
    #:
    #: ⚠️ SERVIR OUTRA COISA EM SILÊNCIO É O QUE PARECE DEFEITO. Quando o
    #: pedido não tem nada no banco nem na fonte, a alternativa a isto era
    #: devolver `[]` — e uma fila vazia se parece com "quebrado" tanto quanto
    #: com "não existe". Este campo deixa a interface dizer "não achei X,
    #: tocando Y", que é a diferença entre um app que falhou e um que ajudou.
    #:
    #: ⚠️ E ELE NÃO AFROUXA A RÉGUA DE FAMA. O degrau troca a CENA e mantém a
    #: exigência: as faixas passam pelos mesmos filtros de reconhecimento. A
    #: cauda desconhecida do que foi pedido continua sendo pior resposta que o
    #: hit de uma cena vizinha.
    similar_to: str | None = None


class RadioPlayedRequest(BaseModel):
    """Record tracks the user ACTUALLY heard (not merely queued), so the
    don't-repeat window reflects real listening and follows the user across
    devices."""

    items: list[MediaEnvelope] = Field(default_factory=list, max_length=50)


class RadioPlayedResponse(BaseModel):
    ok: bool = True
