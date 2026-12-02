"""FastAPI router for `/v1/home/*` — Home-mode discovery + playback."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from hearqa_ai.chats.router import (
    get_user_email_optional,
    get_user_sub,
)
from hearqa_ai.home.artist import ArtistResponse
from hearqa_ai.home.display import for_display, with_resolved_artist
from hearqa_ai.home.discovery import (
    identity,
    rechave_pool,
    song_key,
    song_store,
    station_pool,
)
from hearqa_ai.home.discovery.attribution_sweep import run_sweep as run_attribution_sweep
from hearqa_ai.home.discovery import fama_sweep, rechave
from hearqa_ai.home.discovery.refresh_sweep import run_sweep
from hearqa_ai.shared.service_auth import require_service_token
from hearqa_ai.home.discovery.relevance import diversify
from hearqa_ai.home.discovery.search import envelope_from_stored_song, find_all
from hearqa_ai.home.library import PlaylistMeta
from hearqa_ai.home.taste import artist_of
from hearqa_ai.home.fallback_ladder import offers_for
from hearqa_ai.home.queue_builder import queue_for, seed_for
from hearqa_ai.home.stations import is_station_seed
from hearqa_ai.home.schemas import (
    MediaEnvelope,
    MediaKind,
    PlaybackFailedRequest,
    PlaybackFailedResponse,
    PlayRequest,
    PlayResponse,
    RadioPlayedRequest,
    RadioPlayedResponse,
    RadioRequest,
    RadioResponse,
)
from hearqa_ai.home import scene_discovery
from hearqa_ai.home.stations import (
    ALL_MARKETS,
    SELECTABLE_MARKETS,
    Station,
    lang_for,
    stations_for,
    stations_for_countries,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.auth import Permission, has_permission, require_permission

router = APIRouter(prefix="/v1/home", tags=["home"])
log = get_logger(__name__)

# Maps a resolved MediaEnvelope.kind to the resource permission that gates
# playing it (Home mode covers music, video-on-demand, and live TV/news —
# each independently grantable, see hearqa.api.model.Permission on the Java
# side / shared.auth.Permission here).
_KIND_PERMISSION: dict[str, str] = {
    "music": Permission.MUSIC,
    "podcast": Permission.MUSIC,
    "audiobook": Permission.MUSIC,
    "movie": Permission.VIDEO,
    "tv": Permission.VIDEO,
    "live_tv": Permission.IPTV,
    "sports": Permission.IPTV,
}

# Phase 9 "For You": cap fan-out so a long history doesn't hammer providers.
_FORYOU_MAX_SEEDS = 4
_FORYOU_PER_SEED = 4
_FORYOU_MAX_ITEMS = 12

def _require_music_soft(user_sub: str, user_email: str | None) -> None:
    """The MUSIC permission check.

    NO LONGER ADMITS ANONYMOUS CALLERS. It used to, on the reasoning that
    music.hearqa.com is browse-first — and it claimed anonymous cost was
    "already bounded by the per-IP cap and the shared search cache". That
    claim was false: this module imports no rate limiter at all. The
    `AnonRateLimiter` that exists guards `/v1/chats/anon` only.

    So every anonymous caller could spend YouTube search quota — a hard,
    unpurchasable 100 calls/day — plus LLM verification, against a budget
    SHARED with paying users. An automated loop could take music down for
    everyone, and there was no account to bill, throttle or ban.

    The routes now depend on `get_user_sub` rather than `get_user_sub_or_anon`,
    so an anonymous caller is refused before reaching here. This function keeps
    the permission check for signed-in accounts.

    NOTE: `_KIND_PERMISSION` — which also maps podcast + audiobook onto
    Permission.MUSIC — is deliberately untouched.
    """
    if not has_permission(user_email, Permission.MUSIC):
        raise HTTPException(
            status_code=403,
            detail=f"This account does not have the '{Permission.MUSIC}' permission",
        )


class StationsResponse(BaseModel):
    """Home shelves for the Music app — metadata only, never tracks."""

    items: list[Station] = Field(default_factory=list)
    lang: str | None = None
    """relevanceLanguage hint for this market; the client echoes it back on
    /radio so a regional shelf returns the authentic local catalog."""
    markets: list[str] = Field(default_factory=list)
    """Every market that HAS a regional shelf — the country picker's candidate
    list. Served rather than hardcoded in the client so the two can never
    disagree about which countries are worth offering."""


class NewsResponse(BaseModel):
    """Free 24/7 live-news streams for the Home News rail."""

    items: list[MediaEnvelope] = Field(default_factory=list)


class LiveResponse(BaseModel):
    """Curated legal Live-TV catalog (official 24/7 YouTube channels)."""

    items: list[MediaEnvelope] = Field(default_factory=list)


class ForYouRequest(BaseModel):
    """Seeds derived from the user's OPT-IN local play history (titles /
    artists / genres). The backend stays stateless — the frontend owns the
    history and sends only the derived seeds."""

    seeds: list[str] = Field(default_factory=list)
    country: str | None = None
    # Explicit relevanceLanguage hint (the user's stated music language) so
    # taste recommendations bias toward the language they listen in.
    lang: str | None = Field(default=None, max_length=8)


class ForYouResponse(BaseModel):
    items: list[MediaEnvelope] = Field(default_factory=list)


class LyricsLine(BaseModel):
    time: float
    text: str


class LyricsResponse(BaseModel):
    found: bool = False
    synced: list[LyricsLine] = Field(default_factory=list)
    plain: str = ""


class DailyMix(BaseModel):
    title: str
    emoji: str
    seed: str
    seedArtists: list[str] = Field(default_factory=list)


class DailyMixesResponse(BaseModel):
    mixes: list[DailyMix] = Field(default_factory=list)


# ── Library: liked songs + saved playlists (Phase 5) ─────────────────────────


class LikedResponse(BaseModel):
    items: list[MediaEnvelope] = Field(default_factory=list)


class LikeRequest(BaseModel):
    """A single track to like/unlike. The backend dedups by a normalized
    cross-provider key, so the same song from any provider toggles one entry."""

    env: MediaEnvelope


class LikeToggleResponse(BaseModel):
    liked: bool


class RecentResponse(BaseModel):
    items: list[MediaEnvelope] = Field(default_factory=list)


class PlaylistsResponse(BaseModel):
    playlists: list[PlaylistMeta] = Field(default_factory=list)


class CreatePlaylistRequest(BaseModel):
    name: str = Field(default="My playlist", max_length=120)
    items: list[MediaEnvelope] = Field(default_factory=list, max_length=1000)


class AddTracksRequest(BaseModel):
    items: list[MediaEnvelope] = Field(default_factory=list, max_length=200)


class PlaylistDetailResponse(BaseModel):
    playlist: PlaylistMeta | None = None
    items: list[MediaEnvelope] = Field(default_factory=list)


class PlaylistMetaResponse(BaseModel):
    playlist: PlaylistMeta | None = None


class OkResponse(BaseModel):
    ok: bool = True


async def _is_station_ask(query: str, winner: MediaEnvelope | None) -> bool:
    """Does this query name a VIBE (genre / mood / era) rather than a thing?

    A vibe is a STATION, and search was answering it like a title. Measured
    live, the same word through the two paths:

        "samba" via /play   -> Cat Music | Andreea Banica - Samba  (Romanian pop)
        "samba" via /radio  -> Alcione, Arlindo Cruz, Cartola, Jorge Ben Jor

    WHY NOT `relevance.looks_open_ended`. It exists and is used inside
    `search.py` to relax gates, but it is a HARDCODED GENRE LIST — and no fixed
    list covers a product that ships every genre on earth. Measured: it misses
    `bossa nova`, `anos 80` and `80s rock` outright, and misses `k-pop` through
    a real bug (`identity.normalise` strips the hyphen to "k pop", which the
    pattern `k-?pop` cannot match). Extending the list would be the keyword
    approach this codebase has already deleted twice for being blind outside
    English.

    TWO SIGNALS, because neither is sufficient alone:

      * the intent model's `continuous` flag, which is already defined as
        exactly this question and is multilingual. Alone it scores 15/19 — it
        calls a bare artist name a station too, which is defensible in the
        abstract and would break the artist-browse path.
      * the RESOLVED winner. If any reading of the query names the winning
        artist, this is an artist ask and never a station — no model needed.

    Together: **20/20** on 12 genres and moods across three languages
    (`samba`, `bossa nova`, `k-pop`, `anos 80`, `80s rock`, `mpb`, `forró`,
    `musica relaxante`, `workout music`, `sad songs`, `lofi para estudar`,
    `jazz`) and 8 artist/song asks (`queen`, `coldplay`, `radiohead`,
    `marilia mendonca`, `bohemian rhapsody`, `creep`, `cuida bem dela`,
    `toca raul seixas`).

    FAILS CLOSED. Any error returns False, so the query is searched exactly as
    it is today. A misrouted station is a worse failure than a search.
    """
    if not query:
        return False
    try:
        from hearqa_ai.intent.llm_extractor import extract_play_llm
        from hearqa_ai.intent.parse import build_parse_set

        # ⚠️ O CATÁLOGO VEM PRIMEIRO, e sem ele a guarda abaixo fica CIRCULAR.
        #
        # Um canal do YouTube pode se chamar exatamente como o gênero. Quando
        # ele vence a busca, `artist_key` bate com a query e a guarda conclui
        # "isto é um pedido de artista" — desligando a estação por causa do
        # nome de quem subiu o vídeo. Medido em produção:
        #
        #     query 'classic rock' / canal 'Classic Rock'  (compilação de 3h)
        #     -> station: ""  e o ouvinte recebe as três horas
        #
        # E o mesmo pedido minutos antes abrira estação normalmente, porque o
        # vencedor da busca era outro — o comportamento oscilava com o ranking.
        #
        # `is_station_seed` é o catálogo do produto: alguém DECLAROU que aquilo
        # é uma prateleira. Uma declaração nossa não pode ser revogada por como
        # um terceiro batizou um canal. Medido no índice: 1 de 93 estações tem
        # canal homônimo, então isto quase nunca dispara — mas a forma é a que
        # importa, porque a próxima colisão não avisa.
        from hearqa_ai.home.stations import is_station_seed

        if is_station_seed(query):
            return True

        # The winner settles it without spending a call: an artist ask is a
        # browse, whatever the model thinks.
        if winner is not None:
            artist = identity.artist_key(winner.subtitle or "")
            if artist:
                # EVERY WORD OF THE ARTIST MUST BE IN THE QUERY, not a bare
                # substring. A substring test read "jazz" as an artist ask
                # because the winning channel is named "Velvet Cat Jazz" —
                # measured live, and the same trap catches "samba" (Samba De
                # Dom), "rock" (Rock FM) and "pop" (Pop Rock Radio). This still
                # matches the cases that matter, where the query names the
                # artist and the channel adds a suffix: "queen" vs
                # "Queen Official". 9/9 on those pairs.
                words = artist.split()
                for reading in build_parse_set(query).texts():
                    rk = identity.artist_key(reading)
                    if not rk:
                        continue
                    if rk == artist or all(w in rk.split() for w in words):
                        return False

        # A DICT, not an object — `extracted.continuous` would raise and be
        # swallowed by the fail-closed `except` below, which is exactly how
        # this shipped returning False for every query.
        extracted = await extract_play_llm(query)
        return bool(extracted and extracted.get("continuous"))
    except Exception as exc:  # a routing hint must never break search
        log.info("home_station_ask_failed", error=type(exc).__name__)
        return False


async def _station_for_abstention(query: str) -> str:
    """A semente da estação quando a BUSCA não elegeu ninguém, senão "".

    Chama `_is_station_ask` sem vencedor, que é o caso fácil: sem vencedor não
    existe o atalho "a query nomeia o artista", então a resposta vem do
    catálogo (grátis) ou do modelo de intenção — multilíngue, e a única fonte
    que reconhece `maracatu`, `frevo` ou `morna cabo verde`.

    Separada do ramo para nomear a pergunta e para que a chamada seja mutável
    num teste. Falha fechada como tudo neste caminho: erro devolve "", e o
    pedido segue para a lista de alternativas exatamente como antes.
    """
    if not query.strip():
        return ""
    try:
        if not await _is_station_ask(query, None):
            return ""
        # A grafia do catálogo vence a digitada — ver `seed_for`, que faz o
        # mesmo no ramo comum. Fora do catálogo `semente_declarada` devolve
        # `""` e o pedido do ouvinte segue intacto.
        from hearqa_ai.home.stations import semente_declarada

        return semente_declarada(query) or query.strip()
    except Exception:  # noqa: BLE001 - uma dica de rota nunca quebra a busca
        return ""


def _artist_catalogue(
    query: str, winner: MediaEnvelope, candidates: list[MediaEnvelope]
) -> list[MediaEnvelope]:
    """The rest of an artist's songs, when the query asked for an ARTIST.

    Empty for a song query, because there the candidates are other VERSIONS of
    the same song and offering them beside a confident winner is the padding
    that made karaoke's menus unusable.

    The test is the winner itself: the query names this performer, and does not
    name this particular title. `identity.clean_title` strips the artist from
    the title first, so "Queen - Don't Stop Me Now" is compared as
    "don t stop me now" — otherwise every Queen upload would look like a song
    match for the query "queen".
    """
    # FOLDED THROUGH `artist_of`, NOT READ OFF THE CHANNEL. A VEVO channel name
    # carries no spaces, so `artist_key("LegiaoUrbanaVEVO")` is "legiaourbana"
    # while the query "Legião Urbana" keys as "legiao urbana" — the two never
    # matched and this gate returned EMPTY for the artist it was looking at.
    # Measured: `find_all("Legião Urbana")` found 7 of that artist's songs and
    # this function returned 0 of them, which is the whole of the "search only
    # gives me one result" complaint.
    #
    # `taste.artist_of` reads the "Artist - Song" title prefix first and only
    # falls back to the channel, so it recovers the spaced name. Same fold as
    # `radio._spaced` uses for exactly the same reason.
    artist = identity.artist_key(artist_of(winner))
    asked = identity.artist_key(query)
    if not artist or not asked:
        return []
    if not (asked == artist or asked in artist or artist in asked):
        return []
    title = identity.normalise(
        identity.clean_title(winner.title or "", artist=winner.subtitle or "")
    )
    if title and title in identity.normalise(query):
        return []  # named a specific song — play it, do not browse

    # Only that artist's OTHER songs, deduped by recording so the official
    # video and the `- Topic` audio are one row rather than two.
    seen = {identity.song_key(winner.subtitle or "", winner.title or "")}
    out: list[MediaEnvelope] = []
    for env in candidates:
        if identity.artist_key(artist_of(env)) != artist:
            continue
        key = identity.song_key(env.subtitle or "", env.title or "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        out.append(env)
    return out


@router.post("/play", response_model=PlayResponse)
async def play(
    req: PlayRequest,
    user_sub: str = Depends(get_user_sub),
    user_email: str | None = Depends(get_user_email_optional),
) -> PlayResponse:
    """Find a playable result for the user's query.

    Returns either:
      - One ``envelope`` (clear winner — frontend auto-plays).
      - A ``candidates`` list (multiple plausible matches — frontend shows
        DisambiguationCards and the user picks).
      - Neither (no provider returned anything — frontend shows a "couldn't
        find that" message; Phase 13 will wire the fallback ladder).
    """
    log.info(
        "home_play_request",
        user_sub=user_sub[:8],
        query=req.query[:40],
        hinted_kind=req.kind,
        country=req.country,
    )
    envelope, candidates = await find_all(
        req.query,
        hinted_kind=req.kind,
        country=req.country,
        limit=req.limit,
        user_sub=user_sub,
        lang=req.lang,
        alternatives=req.alternatives,
        llm_alternatives=req.llm_alternatives,
        exclude=req.exclude,
    )

    # Resource-permission gate: Home mode covers music, video-on-demand, and
    # live TV — independently grantable per user. Checked on the RESOLVED
    # kind (not just the request's hint) since `kind` is only a hint and the
    # actual winner may differ. Filters candidates too, so a disambiguation
    # list never surfaces a kind the user isn't permitted to play.
    def _permitted(kind: str | None) -> bool:
        required = _KIND_PERMISSION.get(kind or "")
        if required is None:
            return True
        # The anonymous branch that used to sit here is gone with anonymous
        # music itself: these routes now require `get_user_sub`, so every
        # caller has a real account and a real email to check.
        return has_permission(user_email, required)

    # A permission the user lacks FILTERS a result; it never destroys the
    # response. This used to raise, and the effect was measured live: asking
    # for "anitta envolver" — a song — answered
    #   403 "This account does not have the 'video' permission"
    # on a Free account, while the SAME query with no kind hint returned a
    # normal choice of three. Two failures in one:
    #
    #   the user got NOTHING where candidates existed, breaking the "always
    #   offer three options rather than fail" rule; and
    #
    #   the message leaked internal vocabulary ('video' is a Permission
    #   enum name, not a word the product uses), against the plain-English
    #   copy rule.
    #
    # Dropping the winner into the candidate filter means the response
    # degrades to "did you mean one of these?" using whatever the account
    # CAN play — the same graceful path candidates already took.
    if envelope is not None and not _permitted(envelope.kind):
        log.info(
            "home_play_winner_not_permitted",
            kind=envelope.kind,
            required=_KIND_PERMISSION.get(envelope.kind or ""),
        )
        envelope = None
        blocked_by_plan = True
    else:
        blocked_by_plan = False
    if any(not _permitted(c.kind) for c in candidates):
        blocked_by_plan = True
    candidates = [c for c in candidates if _permitted(c.kind)]

    if envelope is not None:
        # A LIVE SEARCH RESULT'S SUBTITLE IS THE CHANNEL NAME, which for a
        # label or aggregator upload is a company rather than the performer —
        # measured on a real device as "…— Warner Music Brasil" under a Raul
        # Seixas track. Prefer the artist the pipeline already resolved; this
        # is a cache read, so a hit costs nothing and a miss changes nothing.
        # The stored-song path (`envelope_from_stored_song`) was always right;
        # only the live path needed this.
        shown = for_display([await with_resolved_artist(envelope)])[0]
        # AN ARTIST SEARCH IS A BROWSE, NOT A PLAY.
        #
        # This returned `candidates=[]` on every confident answer, which is
        # right for a SONG ("play it, do not offer alternatives") and wrong for
        # an ARTIST: searching "queen" in the music app showed ONE row while
        # karaoke showed eleven, and the ranker had already found the other ten.
        # The catalogue was fetched and then discarded.
        #
        # The two are told apart by what the winner IS, not by guessing at the
        # query: an artist ask names the performer and no particular title.
        # Verified 8/8 on real queries — "queen", "raul seixas", "coldplay" and
        # "marilia mendonca" browse; "bohemian rhapsody", "creep",
        # "cuida bem dela" and even "queen bohemian rhapsody" (which names BOTH)
        # still play one song.
        more = _artist_catalogue(req.query, envelope, candidates)
        # A VIBE IS A STATION. Told to the client rather than acted on here:
        # `/play` cannot return a station, and swapping in a radio batch would
        # make one endpoint answer two shapes. The envelope stays populated so
        # an older client is unaffected.
        # WHAT PLAYS NEXT, DECIDED HERE RATHER THAN REMEMBERED THERE.
        #
        # This is the field whose absence made "playing anything always builds
        # a full queue" a bug that could be fixed and come back: the guarantee
        # used to live in an optional, un-awaited client call that four of five
        # play call-sites never made. See `queue_builder`.
        #
        # A STATION IS STILL NOT A QUEUE. `station` keeps meaning "this ask was
        # a vibe, start the station engine" and the client still does that; the
        # queue is only what plays after this track, which every ask has.
        #
        # ⚠️ O QUE CORRE EM PARALELO MUDOU, e o comentário anterior ficaria
        # mentindo: era a FILA que corria com a checagem de estação.
        #
        # `seed_for` passou a perguntar "quem toca esta gravação?" em vez de ler
        # o canal como se fosse o artista — ver o docstring dela para o pool de
        # vallenato que isso produziu. A pergunta custa 154-1054 ms medidos,
        # contra os 2,5 s de `QUEUE_DEADLINE_S`, então pagá-la em série comeria
        # até 42% do tempo em que o ouvinte espera a PRIMEIRA faixa.
        #
        # `queue_for` DEPENDE da semente, então não pode mais correr junto: ela
        # troca de lugar com a pergunta. A checagem de estação não depende de
        # nenhuma das duas e continua em paralelo, agora com a semente. O custo
        # é `max(station_check, seed) + queue` — a fila deixou de ser grátis, e
        # a pergunta que a torna correta é que passou a ser.
        station_ask, (queue_seed, queue_genre) = await asyncio.gather(
            _is_station_ask(req.query, envelope),
            seed_for(shown, query=req.query, station=""),
        )
        banned = [shown.id, *(c.id for c in more)]
        queue = await queue_for(
            user_sub,
            seed=queue_seed,
            genre=queue_genre,
            # Never queue the track that is about to play, nor anything the
            # browse list already offered.
            exclude=banned,
            country=req.country,
            lang=req.lang,
            background_capable=req.backgroundCapable,
        )
        station = req.query if station_ask else ""
        if station:
            # A vibe wants the genre engine, and the artist-seeded queue above
            # answered a different question. Only this branch pays twice, and
            # only because the two answers genuinely differ.
            queue_seed, queue_genre = await seed_for(
                shown, query=req.query, station=station
            )
            queue = await queue_for(
                user_sub,
                seed=queue_seed,
                genre=queue_genre,
                exclude=banned,
                country=req.country,
                lang=req.lang,
                background_capable=req.backgroundCapable,
            )
            # ⚠️ E A FAIXA TAMBÉM VEM DA ESTAÇÃO, não do vencedor da busca.
            #
            # Sem isto a resposta se contradiz, capturada em produção:
            #
            #     station:   "bossa nova"     <- reconhecido como gênero
            #     queueSeed: "bossa nova"     <- fila certa, 20 faixas
            #     envelope:  "Bossa Nova ft. Tee Grizzley" | Kash Doll
            #
            # O ouvinte pede bossa nova, lê "Starting a bossa nova station",
            # a fila traz Nara Leão e Marcos Valle — e começa um rap cujo
            # TÍTULO contém as palavras do gênero. Idem `classic rock`, que
            # abria com uma compilação de três horas.
            #
            # A causa é temporal: `_is_station_ask` roda em paralelo com
            # `find_all`, então quando ele diz "é estação" o vencedor da busca
            # por título já foi escolhido. O portão que deveria ter impedido a
            # busca de eleger alguém — `relevance.looks_open_ended` — casa uma
            # LISTA de gêneros, e a correlação com o defeito é exata: os que a
            # lista conhece (samba, jazz, hip hop, reggae, forró) abstêm e
            # abrem limpos; os que ela não conhece (bossa nova, classic rock,
            # maracatu, frevo, highlife, k-pop, anos 80) elegem e contradizem.
            # Estender a lista é o caminho que este projeto já apagou duas
            # vezes por ser cego fora do inglês.
            #
            # NÃO CUSTA BUSCA: a fila do gênero acabou de ser montada acima, e
            # sua cabeça é a melhor faixa que o motor de estação escolheu.
            # `queue[1:]` porque quem toca não pode aparecer como "a seguir".
            #
            # Uma fila vazia (pedido inédito, banco sem nada) mantém o vencedor
            # da busca: pior que a estação certa, muito melhor que silêncio.
            #
            # ⚠️ MAS NÃO QUANDO O CATÁLOGO DECLARA QUE ISTO É UMA ESTAÇÃO.
            #
            # Para uma palavra de gênero, o vencedor da busca é estruturalmente
            # o pior resultado possível: a relevância soma título e canal, então
            # quem pontua 1,0 é o upload que SE CHAMA como o gênero. Medido em
            # produção, `classic rock`:
            #
            #     "Classic Rock Radio 🔴 24/7 Nonstop"  relevance 1.0  <- tocou
            #     "Edge of 17"                          relevance 0.0  <- barrada
            #
            # Uma livestream 24/7 não é uma faixa. Aqui "muito melhor que
            # silêncio" deixa de valer, porque abstenção não é silêncio: o
            # servidor devolve `candidates` e o app já os mostra para escolher.
            # Um pedido INÉDITO continua com o fallback — ele não é semente
            # declarada, e é para ele que a regra acima foi escrita.
            if queue:
                shown = queue[0]
                queue = queue[1:]
            elif is_station_seed(req.query):
                log.info("home_play_station_sem_fila", query=req.query[:40])
                return PlayResponse(
                    message="I'm not sure I got that. Did you mean one of these?",
                    envelope=None,
                    candidates=for_display(diversify(candidates, k=3)),
                    abstained=True,
                )
        return PlayResponse(
            message=(
                f"Starting a {req.query} station."
                if station
                else f"Playing {shown.title}."
            ),
            envelope=shown,
            candidates=for_display(more),
            station=station,
            queue=for_display(queue),
            # ⚠️ A SEMENTE VALE PORQUE A ESTAÇÃO EXISTE, não porque sobrou fila.
            #
            # Era `queue_seed if queue else ""`, e isso era verdade enquanto a
            # faixa vinha de fora da fila. Agora a cabeça da fila é o que toca,
            # então uma estação com UMA faixa esvazia `queue` — e o cliente
            # perdia a semente do refil justamente no caso em que ela é mais
            # necessária, porque não há mais nada para tocar depois.
            queueSeed=queue_seed if (queue or station) else "",
            queueGenre=queue_genre,
        )
    # ⚠️ ABSTER É O COMPORTAMENTO CERTO PARA UM GÊNERO — e matava a estação.
    #
    # Um gênero não tem um título certo, então `find_all` corretamente não
    # elege vencedor. Mas a pergunta "isto era uma estação?" só era feita
    # DENTRO do ramo `if envelope is not None`, então sem vencedor o pedido
    # caía em "Did you mean one of these?" com três faixas irrelevantes. Visto
    # em produção com `morna cabo verde`: o app ofereceu Cypress Hill, chanson
    # française e Ravel — resultados de buscas anteriores do índice.
    #
    # E ISTO ATINGE O PIOR CASO, não um caso raro: a abstenção acontece
    # justamente nos gêneros que a busca não casa por título, que são os mesmos
    # que mais precisam do motor de estação. Quanto melhor a busca abstém, mais
    # pedidos caem aqui.
    #
    # A pergunta é a MESMA de cima e agora é feita sem vencedor — o que é o
    # caso fácil para `_is_station_ask`: sem vencedor não há atalho de artista,
    # e a resposta sai do catálogo (grátis) ou do modelo de intenção.
    if station_seed := await _station_for_abstention(req.query):
        queue = await queue_for(
            user_sub,
            seed=station_seed,
            genre=True,
            exclude=[c.id for c in candidates],
            country=req.country,
            lang=req.lang,
            background_capable=req.backgroundCapable,
        )
        if queue:
            return PlayResponse(
                message=f"Starting a {req.query} station.",
                envelope=for_display([queue[0]])[0],
                candidates=[],
                station=req.query,
                queue=for_display(queue[1:]),
                queueSeed=station_seed,
                queueGenre=True,
            )

    if candidates:
        # The ranker declined to pick. Offer a SHORT list of genuinely
        # different songs rather than everything it found — three uploads of
        # the same track is not a choice, and a long list of near-misses is
        # worse than three real options.
        choices = diversify(candidates, k=3)
        return PlayResponse(
            message="I'm not sure I got that. Did you mean one of these?",
            envelope=None,
            candidates=for_display(choices),
            abstained=True,
        )
    if blocked_by_plan:
        # We DID find it — the plan just doesn't cover this kind. Saying
        # "couldn't find a free legal source" here would be a lie that sends
        # the user hunting for a better search term forever. Plain English,
        # no enum names, no HTTP codes.
        return PlayResponse(
            message=(
                "I found that, but your plan doesn't include video yet. "
                "Try asking for music, or upgrade to watch."
            ),
            envelope=None,
            candidates=[],
        )
    # THE DEAD END, WITH A WAY OUT. This branch used to return a message and
    # nothing else — the "Phase 13 fallback ladder" its own docstring promised
    # and never got.
    #
    # A short list on a screen reads as THE WHOLE CATALOGUE (Baymard), so
    # "I couldn't find that" alone does not say "you mistyped the title", it
    # says this app has no Marília Mendonça. The commonest miss by far is a
    # wrong title on a perfectly recognisable artist, and her catalogue is one
    # DynamoDB query away.
    #
    # OFFERED, NEVER PLAYED: `abstained=True` is exactly the "I am not sure,
    # you pick" state the client already renders, and reusing it means zero
    # work on the phone.
    offers, why = await offers_for(req.query, user_sub=user_sub)
    if offers:
        log.info("home_play_fallback_offered", query=req.query[:40], rung=why)
        return PlayResponse(
            message=(
                "I couldn't find that exactly — is it one of these?"
                if why == "artist"
                else "I couldn't find that. Want to pick up where you left off?"
            ),
            envelope=None,
            candidates=for_display(offers),
            abstained=True,
        )
    return PlayResponse(
        message=(
            "I couldn't find a free legal source for that yet. "
            "Try another search, or paste a direct URL in Home settings."
        ),
        envelope=None,
        candidates=[],
    )


@router.post("/foryou", response_model=ForYouResponse)
async def foryou(
    req: ForYouRequest,
    user_sub: str = Depends(get_user_sub),
) -> ForYouResponse:
    """Recommendations grown from the user's own play history (Phase 9).

    Seeds come from the user's EXPLICIT taste FIRST (loved artists), then the
    client's opt-in recent-play seeds as fill / cold-start — so what you LIKE
    drives For-You, not whatever you happened to play (e.g. music for friends).
    Disliked artists are filtered out. Returns [] when there's nothing (a fresh
    user with no likes + no seeds) so the rail keeps its locked empty state."""
    from hearqa_ai.home.taste import avoid_artist_keys, compute_taste_profile, taste_seeds

    profile = await compute_taste_profile(user_sub)
    client_seeds = [s.strip() for s in req.seeds if isinstance(s, str) and s.strip()]
    # Loved artists lead; recent-play seeds fill the rest (cold-start). Deduped.
    seeds = list(dict.fromkeys(taste_seeds(profile) + client_seeds))[:_FORYOU_MAX_SEEDS]
    if not seeds:
        return ForYouResponse(items=[])
    avoid = avoid_artist_keys(profile)

    # THE CATALOGUE ANSWERS FIRST, AND IT ANSWERS BETTER.
    #
    # A seed here is a LOVED ARTIST, and the catalogue already knows that
    # artist's songs — measured, `by_artist` returns 34 banked Radiohead songs
    # and 24 for Marília Mendonça, where a `find_all` on the same seed returns
    # ONE winner. So this is not a quota trade against quality; it is more
    # music for less.
    #
    # It is CATALOGUE-FIRST, never catalogue-only. A seed we have nothing for
    # still falls through to the full live fan-out below — an artist the
    # catalogue has never seen must not become a dead rail just because
    # somebody else's artist was cached.
    banked: dict[str, list[MediaEnvelope]] = {}
    for seed in seeds:
        try:
            rows = await song_store.by_artist(song_key.parts(seed, "x").artist_key)
        except Exception:  # a bonus rail must never fail on a storage blip
            rows = []
        # The store row already holds everything a player needs, so this is one
        # DynamoDB read and no provider call — the same rebuild the search path
        # uses for a banked hit.
        envelopes = [
            envelope_from_stored_song(c)
            for row in rows
            for c in (row.get("candidates") or [])[:1]
            if c.get("videoId")
        ]
        if len(envelopes) >= _FORYOU_PER_SEED:
            banked[seed] = envelopes

    unbanked = [s for s in seeds if s not in banked]
    try:
        gathered = await asyncio.gather(
            *[find_all(s, country=req.country, limit=_FORYOU_PER_SEED, user_sub=user_sub, lang=req.lang) for s in unbanked],
            return_exceptions=True,
        )
    except Exception as exc:  # bonus rail, never 500
        log.warning("home_foryou_failed", error=str(exc))
        return ForYouResponse(items=[])

    if banked:
        log.info(
            "home_foryou_catalogue_first",
            seeds=len(seeds), free=len(banked), searched=len(unbanked),
        )

    from hearqa_ai.home.taste import artist_of

    # One bucket per seed, so the rail can round-robin across loved artists
    # rather than emptying one artist's catalogue before reaching the next —
    # `by_artist` returns dozens of songs, and taking them in order would let a
    # single act fill all 12 slots.
    buckets: list[list[MediaEnvelope]] = [banked[s] for s in seeds if s in banked]
    for outcome in gathered:
        if isinstance(outcome, BaseException):
            continue
        winner, candidates = outcome
        buckets.append(([winner] if winner else []) + list(candidates))

    items: list[MediaEnvelope] = []
    seen: set[str] = set()
    seen_songs: set[str] = set()
    for depth in range(max((len(b) for b in buckets), default=0)):
        for bucket in buckets:
            if depth >= len(bucket):
                continue
            env = bucket[depth]
            if env is None or env.id in seen:
                continue
            if avoid and identity.artist_key(artist_of(env)) in avoid:
                continue
            # ONE ROW PER SONG, not per upload. The old dedup was `env.id`
            # only, so the official video and the `- Topic` audio of one song
            # both survived and a 12-slot rail could show six songs twice.
            song = identity.song_key(env.subtitle or "", env.title or "")
            if song and song in seen_songs:
                continue
            if song:
                seen_songs.add(song)
            seen.add(env.id)
            items.append(env)
    return ForYouResponse(items=for_display(items[:_FORYOU_MAX_ITEMS]))


@router.post("/radio", response_model=RadioResponse)
async def radio(
    req: RadioRequest,
    user_sub: str = Depends(get_user_sub),
    user_email: str | None = Depends(get_user_email_optional),
) -> RadioResponse:
    """Next batch for a continuous music station (Music mode).

    The frontend player owns the auto-advancing queue; this feeds it. Starts a
    station from ``seed`` (or a broad popular default), excludes what the client
    already has plus the user's recently-played history, and returns shuffled
    fresh tracks. Reuses the cached free-catalog search so a multi-hour session
    is quota-cheap. Degrades to [] — never errors (the rail just won't refill)."""
    _require_music_soft(user_sub, user_email)

    from hearqa_ai.home.radio import build_radio_batch

    log.info(
        "home_radio_request",
        user_sub=user_sub[:8],
        seed=req.seed[:40],
        exclude=len(req.exclude),
        country=req.country,
    )
    # ⚠️ O AVISO VOLTA PELO DICIONÁRIO, e não pelo retorno — ver
    # `build_radio_batch`: outros dois chamadores dependem da assinatura e não
    # têm interface para mostrá-lo.
    aviso: dict[str, str] = {}
    try:
        items = await build_radio_batch(
            user_sub,
            req.seed,
            country=req.country,
            limit=req.limit,
            exclude=req.exclude,
            evolve=req.evolve,
            page=req.page,
            lang=req.lang,
            familiarity=req.familiarity,
            # RESOLVIDO, NUNCA O CAMPO CRU — ver `RadioRequest.is_genre`. O
            # bruto pode ser `None` (o cliente não sabe), e tratar isso como
            # `False` faz o pedido ler e escrever num pool paralelo.
            genre=req.is_genre,
            background_capable=req.backgroundCapable,
            # ⚠️ O REFIL NÃO É INTERATIVO, e OMITIR isto deixava a reserva da
            # cota inerte no caminho de MAIOR VOLUME do produto.
            #
            # `youtube_budget` guarda os últimos 20 das 100 buscas/dia para
            # quem está ESPERANDO, e cita "radio refills" em três lugares como
            # o exemplo do que deve ser recusado nessa faixa. Mas
            # `build_radio_batch` tem `interactive: bool = True` por default e
            # este chamador não passava o argumento — então `try_spend` recebia
            # `True`, `floor` virava 0 e o refil comia a reserva.
            #
            # O comentário em `radio._from_fanout` já dizia *"Now the CALLER
            # decides, because only the caller knows"*. Este é o caller, e esta
            # linha é a decisão que faltava: o conserto tinha parado no meio.
            #
            # ARITMÉTICA: o cliente insiste até `RADIO_FILL_ROUNDS = 6` rodadas
            # (`hearqa-music/src/player/musicPlayerSingleton.ts`), cada uma
            # pedindo até `plan.MAX_SEARCHES = 4` — 24 buscas por escuta no
            # pior caso. Com 100/dia para o produto inteiro, ~4 escutas
            # esgotavam o dia INCLUINDO a reserva.
            #
            # E a música já está tocando quando este refil roda: ninguém espera
            # por ele. Um pool levemente velho é aceitável aqui; um convidado
            # digitando o título de uma música não pode receber outra coisa.
            #
            # Prende: `test_o_refil_nao_come_a_reserva.py`.
            interactive=False,
            aviso=aviso,
        )
    except Exception as exc:  # continuous rail must never 500
        log.warning("home_radio_failed", error=str(exc))
        items = []
    # ⚠️ SÓ QUANDO REALMENTE TROCOU DE CENA. `similar_to` preenchido com a
    # fila vazia diria ao ouvinte que algo parecido está tocando quando nada
    # está — pior que não avisar.
    return RadioResponse(
        items=for_display(items),
        similar_to=aviso.get("similar_to") if items else None,
    )


@router.post("/radio/played", response_model=RadioPlayedResponse)
async def radio_played(
    req: RadioPlayedRequest,
    user_sub: str = Depends(get_user_sub),
) -> RadioPlayedResponse:
    """Record tracks the user actually heard into the don't-repeat history.

    Fire-and-forget from the client (on each track start). Best-effort inside —
    a failed write just risks an eventual repeat, never breaks playback.

    Accepts anonymous callers: without this an anonymous station would repeat
    itself within a single sitting, which is the most visible possible defect
    in a radio. Anonymous rows are partitioned under the `anon:` pseudo-sub and
    carry a short TTL, so they expire instead of accumulating."""
    from hearqa_ai.home.play_history import record_played

    await record_played(user_sub, req.items)
    return RadioPlayedResponse(ok=True)


@router.post("/playback-failed", response_model=PlaybackFailedResponse)
async def playback_failed(
    req: PlaybackFailedRequest,
) -> PlaybackFailedResponse:
    """Drop a stored resolution after playback proved the video is gone.

    The resolution index has no TTL by design — a video id is a stable fact,
    not a cache entry — so a playback failure is the only honest signal that
    a row has gone bad. `forget()` was written for exactly this and had no
    caller, which meant a dead or blocked video stayed indexed permanently
    and every user hitting that query got the same broken result.

    Unauthenticated and fire-and-forget: the report is about a piece of
    global catalog data, not about the user, and the client has nothing
    useful to do with a failure here. Two things stop it being an eviction
    lever: only `unavailable` / `embed_blocked` are accepted (both permanent
    properties of the upload, unlike a network drop), and the reported
    videoId must match what we actually stored — so a stale client cannot
    clear a row that has since been re-resolved to something better.

    Worst case if abused: a query re-pays YouTube quota on its next search
    and re-indexes. That is the pre-index behaviour, not a broken product.
    """
    # SURGICAL, not whole-row. This used to call `forget()`, which deleted the
    # entire row — correct when a row held ONE answer, and wrong now that it
    # holds candidates: one dead upload says nothing about the other seven, and
    # dropping them would re-pay ~100 units to rediscover working videos.
    # Karaoke always evicted this way; there is now one rule for both apps.
    #
    # No staleness check is needed either. That existed because the row held a
    # single videoId that could have moved on since the client resolved it —
    # a report for a video we no longer served had to be ignored. Removing one
    # named candidate is safe whenever it is present, and a no-op when it is
    # not, so the report is self-validating.
    from hearqa_ai.home.discovery import song_key as sk_mod
    from hearqa_ai.home.discovery import song_store

    forgotten = False
    # THE INDEX — what a SEARCH result came from. Keyed by the query, so this
    # does nothing for a station track, which has none.
    if req.query:
        for key in await song_store.resolve_alias(sk_mod.alias(req.query)):
            if await song_store.forget_candidate(key, req.videoId):
                forgotten = True

    # THE STATION POOL — what a STATION track came from, and the half that was
    # missing. Without it a video that died after being pooled was served,
    # skipped and served again on every visit, to every listener, because this
    # store has no TTL and nothing else ever revisits it.
    if req.seed:
        from hearqa_ai.home.discovery import station_pool

        try:
            if await station_pool.forget(req.seed, req.videoId):
                forgotten = True
        except Exception as exc:  # eviction is best-effort, never the response
            log.warning("playback_failed_pool_evict_failed", error=str(exc))

    if not forgotten:
        return PlaybackFailedResponse(ok=True, forgotten=False)

    log.info(
        "home_resolution_evicted",
        query=req.query[:60],
        video_id=req.videoId,
        reason=req.reason,
    )
    return PlaybackFailedResponse(ok=True, forgotten=True)


def _nomes_recebidos(bruto: str | None) -> dict[str, str]:
    """`"FI:Finland,GR:Greece"` -> `{"FI": "Finland", ...}`.

    O CLIENTE manda o nome porque já o tem: `Intl.DisplayNames` resolve
    qualquer código ISO no navegador, e o Lambda evita uma tabela de países ou
    uma dependência nova. Um código sem nome cai para o próprio código, que é
    pior para o modelo mas nunca quebra.
    """
    fora: dict[str, str] = {}
    for par in (bruto or "").split(","):
        if ":" not in par:
            continue
        codigo, _, nome = par.partition(":")
        codigo, nome = codigo.strip().upper(), nome.strip()
        if codigo and nome:
            fora[codigo] = nome
    return fora


def _mercados_sem_prateleira(
    requested: list[str], country: str | None
) -> list[str]:
    """Os países pedidos que `stations.py` NÃO cobre a mão.

    São esses que precisam de descoberta. Quem já tem prateleira curada tem uma
    resposta melhor — medida e revisada — e não deve pagar uma chamada de
    modelo para receber algo pior.
    """
    pedidos = requested or ([country] if country else [])
    curados = {c.upper() for c in ALL_MARKETS}
    fora: list[str] = []
    for bruto in pedidos:
        codigo = (bruto or "").strip().upper()
        if codigo and codigo not in curados and codigo not in fora:
            fora.append(codigo)
    return fora


@router.get("/stations", response_model=StationsResponse)
async def stations(
    country: str | None = None,
    country_names: str | None = None,
    countries: str | None = None,
    user_sub: str = Depends(get_user_sub),
) -> StationsResponse:
    """Home shelves for the Music app — station METADATA, never tracks.

    Tapping a station calls /v1/home/radio with its `seed`, so the actual
    tracks are always freshly ranked and can never be stale or dead. This
    replaces the Java `/home-shelves` + `/categories` pair, whose hardcoded
    catalog shipped invented YouTube ids.

    Deliberately anonymous and free: no provider calls, no LLM, no DynamoDB —
    just a reviewed constant filtered by market.

    `countries=BR,ES` serves several markets at once, each station tagged with
    the `market` that claimed it so the client can draw a section per country.
    `country=BR` is the single-market form and still works — the TV and any
    older client keep using it.

    NOTE this does NOT read the user's stored preference, deliberately. It
    would add a DynamoDB read to the most-requested endpoint in the app, on
    behalf of anonymous users who have no row, and break the "no DynamoDB"
    promise two lines above. The client holds the preference and passes it, so
    this stays a pure function of its inputs — cacheable and testable."""
    requested = [c for c in (countries or "").split(",") if c.strip()]
    if requested:
        items = stations_for_countries(requested)
        primary = requested[0].strip().upper()
    else:
        items = stations_for(country)
        primary = country

    # AS CENAS DE UM PAÍS QUE NINGUÉM CODIFICOU.
    #
    # `stations.py` cobre 30 mercados a mão; o seletor agora oferece 249. Para
    # os outros as prateleiras vêm de `scene_discovery`: o modelo NOMEIA as
    # cenas e o Last.fm CONFIRMA cada uma. Medido em 12 países não codificados,
    # 10 renderam cenas — suomirock, disco polo, anadolu rock, rebetiko,
    # ukrainian rock.
    #
    # O `labelKey` é o PRÓPRIO NOME DA CENA, e isso não é preguiça: uma cena
    # descoberta não tem tradução escrita, e `i18n.t()` devolve a chave quando
    # não a conhece. Então "disco polo" aparece como "disco polo" — o nome que
    # um polonês usa — em vez de uma chave crua ou de um espaço vazio.
    #
    # NUNCA NO CAMINHO CRÍTICO: a descoberta é uma chamada de modelo mais até
    # oito de Last.fm, gravada por país para o produto inteiro. Uma falha
    # devolve a espinha universal, que é o comportamento de antes.
    for codigo in _mercados_sem_prateleira(requested, country):
        try:
            cenas = await scene_discovery.cached_scenes(
                codigo, _nomes_recebidos(country_names).get(codigo, codigo)
            )
        except Exception as exc:  # noqa: BLE001 - descoberta é um bônus
            log.warning("scene_discovery_failed", country=codigo, error=str(exc))
            continue
        items = [
            Station(
                id=f"d-{codigo.lower()}-{i}",
                labelKey=cena,
                seed=cena,
                group="regional",
                countries=[codigo],
                market=codigo,
                familiarity="familiar",
            )
            for i, cena in enumerate(cenas)
        ] + items

    log.info(
        "home_stations_request",
        user_sub=user_sub[:8],
        country=primary,
        multi=len(requested),
        count=len(items),
    )
    # The hint is per-RESPONSE, so it follows the first market. A per-station
    # language would be better for a BR+ES user (pt for sertanejo, es for
    # flamenco) but that threads through the whole ranker path; out of scope.
    # O SELETOR OFERECE TODOS OS PAÍSES, não só os 30 curados. Escolher
    # qualquer um agora FAZ algo — `scene_discovery` nomeia as cenas e o
    # Last.fm confirma. Antes, um finlandês não conseguia nem selecionar a
    # Finlândia.
    return StationsResponse(
        items=items, lang=lang_for(primary), markets=SELECTABLE_MARKETS
    )


class ColdRailResponse(BaseModel):
    """A filled discovery rail for a first-time visitor."""

    items: list[MediaEnvelope] = Field(default_factory=list)
    lang: str | None = None


# A rail has to LOOK like a shelf. Three cards reads as a broken app next
# to the 10-20 every music product shows, and the first version of this
# endpoint fanned out over only 3 of the 32 stations curated for Brazil —
# the content was there, the endpoint was the bottleneck.
#
# THREE, because that is what the providers actually tolerate. Widening this
# to 8 looked better on paper (19 items for BR vs 11) and was measured to be
# strictly worse in practice — one Internet Archive search is a search PLUS up
# to five /metadata calls, so eight seeds opened ~48 connections at once and
# archive.org stalled all of them:
#
#     3 seeds -> 3/3 succeed, 11 items,  7.3s
#     4 seeds -> 1/4 succeed,  3 items, 15.2s
#     8 seeds -> 0/8 succeed,  0 items, 14.6s   (29 ia_search_failed in prod)
#
# A cliff, not a gradient. The rail is filled by DEPTH per seed and by
# rotation across visits, not by width — see `_COLD_RAIL_ROTATE`.
_COLD_RAIL_SEEDS = 3
_COLD_RAIL_PER_SEED = 8
_COLD_RAIL_MAX_ITEMS = 20

# Rotation window. Navigating away and back should not show the same eight
# cards forever — a browse rail that never changes stops being worth
# opening. `page` walks a different slice of the SAME curated catalog, so
# variety costs nothing extra and can never introduce off-brand content.
_COLD_RAIL_ROTATE = 4


@router.get("/cold-rail", response_model=ColdRailResponse)
async def cold_rail(
    country: str | None = None,
    page: int = 0,
    user_sub: str = Depends(get_user_sub),
) -> ColdRailResponse:
    """What a first-time visitor sees, before they have any history.

    Owned by the backend on purpose. Each discovery rail used to carry its
    own hardcoded `COLD_SEED_QUERIES_PER_COUNTRY` table — two copies, with
    different content, of one decision — and that shape is wrong however
    well the strings are tuned:

      * it guesses a market's taste from a country code (Brazil is not
        only sertanejo);
      * it is tuned against one index at one moment, and nothing
        re-measures it as that index drifts;
      * it duplicates curation that already lives in `stations.py`, which
        is the reviewed catalog;
      * it is invisible when wrong — a thin rail reads as "not much
        content" rather than "the seed missed".

    Measured on the live Internet Archive, the station catalog also simply
    fills better: BR's top three seeds returned 11 music results where the
    tuned frontend seed returned 1.

    Anonymous-friendly and never 500s: a discovery rail that errors is
    worse than one that is empty, because the client can hide an empty
    rail and cannot hide a failure.

    MUSIC ONLY, deliberately. This was first written to serve the video
    rail too, and the result was noise: `stations.py` curates MUSIC
    stations, so asking "pop hits" with a video hint returns whatever
    video happens to match a music genre — a PS2 playthrough, a
    suicide-forest vlog. A video rail needs its own curated catalog, and
    inventing one here would be exactly the hand-tuned table this endpoint
    exists to delete.
    """
    lang = lang_for(country)
    catalog = [s.seed for s in stations_for(country) if s.seed]
    if not catalog:
        return ColdRailResponse(items=[], lang=lang)

    # Rotate through the catalog rather than always showing its head. BR
    # curates 32 stations; pinning the rail to the first 8 forever wastes
    # three quarters of what the founder reviewed, and a shelf that never
    # changes stops being worth opening.
    #
    # Deterministic (page-indexed, not random) so a refresh is stable and
    # the result stays cacheable, and it wraps, so any page is a full rail
    # rather than a short tail.
    start = (max(page, 0) * _COLD_RAIL_ROTATE) % len(catalog)
    seeds = [catalog[(start + i) % len(catalog)] for i in range(min(_COLD_RAIL_SEEDS, len(catalog)))]

    hinted: MediaKind = "music"
    try:
        gathered = await asyncio.gather(
            *[
                find_all(
                    s,
                    hinted_kind=hinted,
                    country=country,
                    limit=_COLD_RAIL_PER_SEED,
                    user_sub=user_sub,
                    lang=lang,
                )
                for s in seeds
            ],
            return_exceptions=True,
        )
    except Exception as exc:  # a discovery rail must never 500
        log.warning("home_cold_rail_failed", error=str(exc))
        return ColdRailResponse(items=[], lang=lang)

    items: list[MediaEnvelope] = []
    seen: set[str] = set()
    for outcome in gathered:
        if isinstance(outcome, BaseException):
            continue
        winner, candidates = outcome
        for env in ([winner] if winner else []) + list(candidates):
            # An abstention still yields CANDIDATES, and that is correct
            # here: a browse rail is a set of things to choose from, not an
            # assertion that any one of them is "the" answer. The artist
            # page is the opposite case and filters them out.
            if env is None or env.id in seen or env.kind != hinted:
                continue
            seen.add(env.id)
            items.append(env)

    log.info(
        "home_cold_rail",
        country=country,
        seeds=len(seeds),
        returned=len(items),
    )
    return ColdRailResponse(items=for_display(items[:_COLD_RAIL_MAX_ITEMS]), lang=lang)


@router.get("/artist", response_model=ArtistResponse)
async def artist(
    name: str,
    country: str | None = None,
    lang: str | None = None,
    user_sub: str = Depends(get_user_sub),
    user_email: str | None = Depends(get_user_email_optional),
) -> ArtistResponse:
    """Artist page: their tracks plus related artists.

    Reads the artist-edge index that `library` already writes on every like,
    falling back to a live ranked search when the graph is cold."""
    _require_music_soft(user_sub, user_email)

    from hearqa_ai.home.artist import build_artist_page

    log.info("home_artist_request", user_sub=user_sub[:8], artist=name[:40])
    return await build_artist_page(name, country=country, lang=lang, user_sub=user_sub)


@router.get("/lyrics", response_model=LyricsResponse)
async def lyrics(
    title: str,
    # Optional on purpose: a karaoke track's "artist" is the YouTube channel
    # ("Sing King"), not the performer, so callers legitimately have nothing
    # useful to send. The title alone resolves via LRCLIB's search index.
    artist: str = "",
    # How long the audio we are about to play actually is. One song has many
    # synced entries with different lengths (a single edit, an album cut, a
    # live take) — measured, Queen/Bohemian Rhapsody spans 218s to 357s — and
    # picking the wrong one drifts the words by up to two minutes. Optional:
    # callers that do not know still get the old behaviour.
    duration: float = 0.0,
    user_sub: str = Depends(get_user_sub),
    user_email: str | None = Depends(get_user_email_optional),
) -> LyricsResponse:
    """Synced (or plain-only) lyrics for the currently playing track (Phase 16.1).

    Free, keyless lookup via LRCLIB — see `providers/lrclib.py`. Returns
    `found=False` (never a 500) when nothing is available, so the panel can
    show a friendly empty state instead of erroring."""
    _require_music_soft(user_sub, user_email)

    from hearqa_ai.home.providers.lrclib import fetch_lyrics

    log.info("home_lyrics_request", user_sub=user_sub[:8], artist=artist[:40], title=title[:40])
    try:
        result = await fetch_lyrics(artist, title, duration)
    except Exception as exc:  # never break the player over a lyrics miss
        log.warning("home_lyrics_failed", error=str(exc))
        result = None
    if result is None:
        return LyricsResponse(found=False)
    return LyricsResponse(
        found=True,
        synced=[LyricsLine(time=float(l["time"]), text=str(l["text"])) for l in result.synced],
        plain=result.plain,
    )


@router.get("/daily-mixes", response_model=DailyMixesResponse, dependencies=[Depends(require_permission(Permission.MUSIC))])
async def daily_mixes(user_sub: str = Depends(get_user_sub)) -> DailyMixesResponse:
    """Up to 4 personalized "Daily Mix"-style stations (Phase 16.4), clustered
    from the user's loved artists via Last.fm tags. Stable for the calendar
    day. Cold-start (no taste signal yet) returns curated generic genre mixes
    so the rail is never empty. Never 500s — degrades to the same cold-start
    fallback on any internal error."""
    from hearqa_ai.home.daily_mix import build_daily_mixes

    log.info("home_daily_mixes_request", user_sub=user_sub[:8])
    try:
        mixes = await build_daily_mixes(user_sub)
    except Exception as exc:
        log.warning("home_daily_mixes_failed", error=str(exc))
        mixes = []
    return DailyMixesResponse(mixes=[DailyMix(**m) for m in mixes])


@router.get("/liked", response_model=LikedResponse)
async def get_liked(user_sub: str = Depends(get_user_sub)) -> LikedResponse:
    """The user's liked songs, newest-first (cross-device)."""
    from hearqa_ai.home.library import list_liked

    return LikedResponse(items=await list_liked(user_sub))


@router.post("/liked/toggle", response_model=LikeToggleResponse)
async def toggle_liked(
    req: LikeRequest, user_sub: str = Depends(get_user_sub)
) -> LikeToggleResponse:
    """Toggle a track's liked state; returns the new state. Idempotent per
    normalized track key (heart on/off)."""
    from hearqa_ai.home.library import toggle_like

    return LikeToggleResponse(liked=await toggle_like(user_sub, req.env))


class DislikeRequest(BaseModel):
    env: MediaEnvelope
    # True = mark 'not for me' (default); False = undo a prior dislike.
    on: bool = True


@router.post("/disliked", response_model=OkResponse)
async def dislike(req: DislikeRequest, user_sub: str = Depends(get_user_sub)) -> OkResponse:
    """Mark the given track 'not for me' (or undo with on=false) — the explicit
    NEGATIVE taste signal. Stops the artist surfacing in For-You / recommendations
    and supersedes any prior like of that track."""
    from hearqa_ai.home.library import dislike_track, undislike_track

    if req.on:
        await dislike_track(user_sub, req.env)
    else:
        await undislike_track(user_sub, req.env)
    return OkResponse(ok=True)


@router.get("/taste", response_model=dict)
async def taste(user_sub: str = Depends(get_user_sub)) -> dict:
    """The user's compact music taste profile (loved/avoided artists). Used by the
    client + surfaced for transparency; empty on cold-start."""
    from hearqa_ai.home.taste import compute_taste_profile

    return await compute_taste_profile(user_sub)


@router.get("/recent", response_model=RecentResponse)
async def get_recent(user_sub: str = Depends(get_user_sub)) -> RecentResponse:
    """Recently played, newest first, deduplicated.

    The history rows have always been written — `record_played` runs on every
    play — but the only reader returned a SET of ids for radio exclusion, so
    from the product's point of view the data was write-only.
    """
    from hearqa_ai.home.play_history import recent_played

    return RecentResponse(items=await recent_played(user_sub))


@router.get("/playlists", response_model=PlaylistsResponse)
async def get_playlists(user_sub: str = Depends(get_user_sub)) -> PlaylistsResponse:
    """All of the user's saved playlists (metas only)."""
    from hearqa_ai.home.library import list_playlists

    return PlaylistsResponse(playlists=await list_playlists(user_sub))


@router.post("/playlists", response_model=PlaylistMetaResponse)
async def post_playlist(
    req: CreatePlaylistRequest, user_sub: str = Depends(get_user_sub)
) -> PlaylistMetaResponse:
    """Create a playlist, optionally seeded with tracks (e.g. 'save this queue')."""
    from hearqa_ai.home.library import create_playlist

    return PlaylistMetaResponse(
        playlist=await create_playlist(user_sub, req.name, req.items)
    )


@router.get("/playlists/{playlist_id}", response_model=PlaylistDetailResponse)
async def get_playlist_detail(
    playlist_id: str, user_sub: str = Depends(get_user_sub)
) -> PlaylistDetailResponse:
    """A playlist's meta + ordered tracks (for 'play playlist' → enqueue all)."""
    from hearqa_ai.home.library import get_playlist

    meta, items = await get_playlist(user_sub, playlist_id)
    return PlaylistDetailResponse(playlist=meta, items=items)


@router.post("/playlists/{playlist_id}/tracks", response_model=PlaylistMetaResponse)
async def add_playlist_tracks(
    playlist_id: str, req: AddTracksRequest, user_sub: str = Depends(get_user_sub)
) -> PlaylistMetaResponse:
    """Append tracks to a saved playlist."""
    from hearqa_ai.home.library import add_to_playlist

    return PlaylistMetaResponse(
        playlist=await add_to_playlist(user_sub, playlist_id, req.items)
    )


@router.delete("/playlists/{playlist_id}", response_model=OkResponse)
async def remove_playlist(
    playlist_id: str, user_sub: str = Depends(get_user_sub)
) -> OkResponse:
    """Delete a saved playlist (meta + all tracks)."""
    from hearqa_ai.home.library import delete_playlist

    await delete_playlist(user_sub, playlist_id)
    return OkResponse(ok=True)


@router.get("/news", response_model=NewsResponse, dependencies=[Depends(require_permission(Permission.IPTV))])
async def news(user_sub: str = Depends(get_user_sub)) -> NewsResponse:
    """Free 24/7 live-news streams for the Home News rail. Shares the curated
    Live-TV catalog's cached resolution. Degrades to [] — never errors."""
    _ = user_sub
    from hearqa_ai.home.providers.live_channels import resolve_news_subset
    try:
        items = await resolve_news_subset()
    except Exception as exc:  # bonus rail, never 500
        log.warning("home_news_failed", error=str(exc))
        items = []
    return NewsResponse(items=items)


@router.get("/live", response_model=LiveResponse, dependencies=[Depends(require_permission(Permission.IPTV))])
async def live(user_sub: str = Depends(get_user_sub)) -> LiveResponse:
    """Curated legal Live-TV — official 24/7 broadcaster YouTube live streams
    (Brazil-first + world news + variety). Always plays in-browser (no dead /
    geo / mixed-content streams). Cached; degrades to [] — never errors."""
    _ = user_sub
    from hearqa_ai.home.providers.live_channels import resolve_live_catalog
    try:
        items = await resolve_live_catalog()
    except Exception as exc:  # bonus rail, never 500
        log.warning("home_live_failed", error=str(exc))
        items = []
    return LiveResponse(items=items)


@router.post("/internal/repair-attribution", dependencies=[Depends(require_service_token)])
async def repair_attribution() -> dict[str, int]:
    """Give a performer's name to songs stored under a label's.

    THE BUG, reported from a real queue: "O Dia em que a Terra Parou — Warner
    Music Brasil". `artistRaw` is the YouTube channel, which for a label,
    aggregator or broadcaster upload is a company rather than the performer.

    `display.with_resolved_artist` fixes this on the way out, but only when the
    attribution is ALREADY cached. Measured on the live table: 148 of 4,810
    stored songs (3.1%) still read as a company after `strip_channel_branding`,
    and the cache could answer for only 14 of them. This attributes the rest
    ONCE, after which every surface reading the cache gets the right name free.

    SPENDS NO YOUTUBE QUOTA. Attribution is Last.fm (no daily cap) plus a model
    fallback; `search.list` — 100 calls/day for the entire product — is never
    touched. Bounded per run, and safe to repeat.

    CRON-ONLY, via `require_service_token`, which fails closed in production.
    """
    return await run_attribution_sweep()


@router.post("/internal/repair-keys", dependencies=[Depends(require_service_token)])
async def repair_keys() -> dict[str, dict[str, int]]:
    """Devolve a cada música enterrada a sua própria chave, e a cada linha o
    nome que a fonte escreveu.

    DUAS REPARAÇÕES QUE ESTAVAM ÓRFÃS. Ambas existiam, com teste, e **sem
    chamador nenhum** — foram executadas à mão numa sessão, o que conserta o
    passivo daquele dia e nada garante depois.

    `rechave.repara`: uma busca pelo nome do ARTISTA gravava a linha com o
    título igual ao artista (`s1|alcione|alcione`), e a linha guarda até 8
    candidatos que são 8 MÚSICAS diferentes. Medido: 307 linhas colididas,
    2.398 músicas sem chave própria — catálogo pago com busca (~4 unidades por
    faixa) e inalcançável por consulta de nome.

    `rechave.repara_o_cru`: `artistRaw`/`titleRaw` existem para permitir
    RE-CHAVEAR a linha se a regra mudar, e um escritor gravava ali o título já
    dobrado — 3.283 linhas (19%), 2.742 numa única semana. Sem o cru verbatim,
    trocar a regra da chave orfana o índice em vez de reescrevê-lo.

    ⚠️ NÃO GASTA UMA UNIDADE DE YOUTUBE. As duas releem o que já está no banco
    e reescrevem campos; `search.list` — 100 chamadas/dia para o produto
    inteiro — nunca é tocada.

    ⚠️ E NÃO É COLHEITA. Não existe agendador de colheita neste app e não vai
    existir: escolher o que colher é escolher a dedo, e o mundo tem milhões de
    pedidos possíveis. Isto é reparo de linhas JÁ GRAVADAS.

    IDEMPOTENTE: uma linha já correta é ignorada, então repetir não escreve.
    """
    return {
        "chaves": await rechave.repara(),
        "cru": await rechave.repara_o_cru(),
    }


@router.post("/internal/refresh-songs", dependencies=[Depends(require_service_token)])
async def refresh_songs() -> dict[str, int]:
    """Revalidate stored YouTube data so it stays inside the 30-day policy window.

    YouTube's Developer Policies (§III.E.4) require stored API data to be
    refreshed or deleted within 30 calendar days. `HOME#SONG` rows have no TTL
    by design (correct — a video id does not expire on a clock), and
    `lastConfirmedAt` only advances when a song is WRITTEN, so a popular song
    served from the index ages indefinitely.

    CHEAP BY CONSTRUCTION: revalidation is `videos.list`, 1 unit per 50 ids from
    the 10,000/day pool. `search.list` — 100 calls/day, the binding constraint
    on the whole product — is never touched.

    CRON-ONLY, via `require_service_token`. Deliberately NOT the ad-hoc
    `X-Internal-Token` check the IPTV sweep uses: that reads
    `iptv_internal_token`, which is never set in terraform, so it defaults to
    "" and the guard disables itself — leaving `X-Origin-Verify` as the only
    protection. But that header is a CloudFront ORIGIN header added to every
    request reaching `ai.hearqa.com`, so it proves the request came through our
    CDN and nothing about who sent it.

    `require_service_token` is the generalisation of that one-off, and it fails
    CLOSED in production. This endpoint spends YouTube quota, which cannot be
    bought at any price, so an open door here is worse than a 403.

    LEVA JUNTO A LIMPEZA DOS POOLS ÓRFÃOS, e a carona é deliberada. As duas
    coisas são o mesmo trabalho — recolher linhas que o produto não alcança
    mais — e nenhuma delas gasta uma busca. Uma regra do EventBridge a mais
    para apagar algumas dezenas de linhas por dia seria mais infraestrutura
    que limpeza. `purge_old_versions` nunca levanta, então não pode custar a
    revalidação, que é o trabalho de política e a razão real desta rota.
    """
    result: dict[str, int] = await run_sweep()
    result["pools_purged"] = await station_pool.purge_old_versions()
    # ⚠️ E A LIMPEZA DAS CÓPIAS, que existia SEM NENHUM CHAMADOR.
    #
    # `purge_unfamous` estava escrita, testada e exportada em `__all__` — e
    # `grep` no repositório inteiro achava zero invocações. Uma função de
    # manutenção que ninguém chama é o mesmo que não existir, e o custo era
    # exatamente o que o docstring dela prevê: "um cache de união não se cura
    # sozinho".
    #
    # MEDIDO nos 54 pools de produção: 289 de 2.878 vagas (10%) são a mesma
    # música sob nomes de canal diferentes, e o filtro na ESCRITA só protege o
    # que ainda vai ser gravado. Sem esta chamada, as vagas já envenenadas são
    # servidas a todo ouvinte seguinte, para sempre.
    #
    # A carona é o mesmo argumento do `purge_old_versions` logo acima: custo
    # ZERO de cota (só DynamoDB e a tabela de fama, que é cacheada), nunca
    # levanta, e uma regra do EventBridge a mais seria mais infraestrutura que
    # limpeza.
    limpeza = await station_pool.purge_unfamous()
    result["pools_limpos"] = limpeza["pools"]
    # ⚠️ E O VEREDITO DE FAMA, pela mesma carona e pelo mesmo argumento: zero
    # cota do YouTube (um modelo e o Last.fm cacheado), nunca levanta.
    #
    # SEM ISTO O RANKING NAO TEM SINAL. `_fame_score_of` le `listeners` e o
    # veredito; uma faixa sem os dois pontua NEUTRO, e a fila sai na ordem em
    # que o pool foi gravado. Uma regua nova faz as linhas antigas pararem de
    # responder (`ainda_vale`), e isso so vira veredito se alguem RE-PERGUNTAR.
    #
    # O caminho quente nao pode: `radio` passa `julgar_faltantes=False` porque
    # tem 2,5s para a fila inteira. A escrita cobre o que entra DEPOIS dela. As
    # linhas antigas nao tinham ninguem — e era esse o buraco.
    fama = await fama_sweep.run_sweep()
    result["fama_pedidas"] = fama.get("pedidas", 0)
    result["fama_julgadas"] = fama.get("julgadas", 0)
    result["copias_removidas"] = limpeza["removidas"]
    # ⚠️ E AS LINHAS ÓRFÃS, pela MESMA razão — `rechave_pool.migra` também não
    # tinha chamador nenhum.
    #
    # Ela existe para cumprir a doutrina que `song_key.py` enuncia: "uma
    # mudança futura na REGRA da chave é um rewrite — ler, re-chavear,
    # escrever — não um orfanamento". Sem ser chamada, a doutrina valia só no
    # papel: a última mudança de chave deixou 64 faixas presas numa linha que
    # nenhuma requisição pedia, e a deste commit deixaria 288.
    #
    # Custo ZERO de cota: as faixas já foram pagas e só mudam de endereço. E é
    # idempotente — sem órfãs ela lê as linhas e não escreve nada.
    migracao = await rechave_pool.migra()
    result["pools_migrados"] = migracao["migradas"]
    return result


@router.post("/internal/harvest-shallow", dependencies=[Depends(require_service_token)])
async def harvest_shallow() -> dict[str, int]:
    """Aprofunda os artistas que temos com uma faixa só.

    O TETO QUE ISTO QUEBRA, na frase do próprio `youtube.py`: "o harvester só
    enumera canais que o rádio já serviu, então um canal filtrado da BUSCA
    nunca pode entrar no catálogo". O caminho 100x mais barato era refém do
    caro, limitado a 2 canais por lote de rádio e só depois de uma busca paga.

    Medido em produção: 78% dos artistas bancados (1.446 de 1.845) têm
    EXATAMENTE UMA faixa. Pedir "2pac" devolvia uma fila de um; o canal dele
    tem 30 faixas.

    BARATA POR CONSTRUÇÃO, e do balde certo: `playlistItems.list` e
    `videos.list` custam 1 unidade por 50 do pool de 10.000/dia. As 100 buscas
    diárias — o recurso escasso e não comprável — nunca são tocadas.

    CRON-ONLY, pelo mesmo `require_service_token` da varredura acima, e pelo
    mesmo motivo. Os DOIS cabeçalhos são obrigatórios no alvo do EventBridge:
    mandar só um dá 403, e foi por isso que as duas varreduras deste projeto
    passaram meses com `FailedInvocations` enquanto `Invocations` lia 1/1.
    """
    from hearqa_ai.home.discovery.harvest_sweep import run_sweep as harvest_run

    return await harvest_run()


