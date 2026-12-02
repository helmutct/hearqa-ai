"""Music radio — build a continuous, non-repeating station from a seed."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import random
import time
from dataclasses import dataclass, field
from hearqa_ai.home.ordenacao import (
    _DEGRAUS_DA_EVIDENCIA,
    _DEGRAUS_DO_RANK,
    _LARGURA_DO_SORTEIO,
    _RANK_QUE_O_MUNDO_CANTA,
    _VERSOES_POR_MUSICA,
    _banda_da_fama,
    _completa_repetindo,
    _das_famosas_do_banco,
    _dono_da_gravacao,
    _drop_unheard,
    _musica_do_titulo,
    _quantas_famosas,
    _quem_toca_hoje,
    _ranked,
    _rng_da_ordenacao,
    _uma_vaga_por_musica,
    ordena_a_fila,
)
from hearqa_ai.home.fila import (
    _ANCHOR_SHARE,
    _CANDIDATOS_POR_VAGA,
    _RESERVA,
    _com_as_famosas,
    _com_reserva,
    _publica_as_famosas,
    _so_a_fama,
    _so_as_famosas,
    _spaced,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearqa_ai.home.discovery.funil import Funil
from datetime import UTC, datetime

from hearqa_ai.home.discovery import (
    classify,
    dedupe,
    sementes,
    similaridade,
    musicas_do_pedido,
    quem_completa,
    identity,
    plan,
    policy,
    rotation,
    song_key,
    song_store,
    fame,
    station_pool,
)
from hearqa_ai.home.providers import youtube_budget
from hearqa_ai.home.discovery.funil import passo, passo_de_uma
from hearqa_ai.home.discovery.harvest import harvest_and_bank
from hearqa_ai.home.discovery.sementes import (
    FAMILIARITY_BALANCED,
    FAMILIARITY_DISCOVER,
    FAMILIARITY_FAMILIAR,
)
from hearqa_ai.home.discovery.source import Yield
from hearqa_ai.home.discovery.search import find_all, is_low_quality_track
from hearqa_ai.home import conjunto
from hearqa_ai.home import seeds as seed_sources
from hearqa_ai.home.play_history import recent_env_ids, recent_env_ids_ordered
from hearqa_ai.home.discovery import target as target_mod
from hearqa_ai.home.providers.lastfm import (
    TOP_TRACKS_FETCH_LIMIT,
    artist_top_tracks,
    remember_attribution,
    similar_seeds,
    tag_top_artists,
    tag_top_tracks,
    confirma_a_cena as lastfm_confirma_a_cena,
    track_listeners,
)
from hearqa_ai.home.providers.youtube import enrich_videos
from hearqa_ai.home.providers.youtube import is_unavailable as youtube_unavailable
from hearqa_ai.home.taste import artist_of
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import recording_judge, track_quality
from hearqa_ai.shared.sequencing import round_robin_by_key

log = get_logger(__name__)

# How long a stale-pool refresh may delay the batch it is refreshing. The user
# is served the EXISTING pool either way; only the refresh is abandoned on
# timeout, which is the same outcome the detached version produced every time.
_POOL_REFRESH_TIMEOUT_SECONDS = 5.0

# Candidates to pull per seed search. YouTube caps a search at 25 results for one
# quota block, so 25 is the most tracks-per-unit-spent.
_PER_SEED_LIMIT = 25

_MAX_SEED_SET = 4

_ARTISTAS_DA_CENA = 100




_VIZINHA_QUE_RESPONDE = 10


#: Quantos canais colher quando as vagas ficam para a colheita. Poucos: a
#: colheita é do balde de 10.000 unidades, mas cada canal é uma escrita e o
#: refil seguinte colhe de novo. Ver `_schedule_harvest`.
_HARVESTS_DA_LACUNA = 2
# Ver `discovery/policy.py` — a justificativa medida mora lá.
_GENRE_ARTIST_WINDOW = policy.GENRE_ARTIST_WINDOW

_PAGINAS = 25



def _hoje() -> str:
    """A data de hoje em UTC, `YYYY-MM-DD`."""
    return datetime.now(UTC).strftime("%Y-%m-%d")

_CATALOGUE_MAX_SHARE = policy.CATALOGUE_MAX_SHARE

_NEIGHBOUR_FETCH = 8

_NEIGHBOUR_BUDGET_S = 0.9

#: Quanto tempo a leitura do catálogo dos artistas do GÊNERO pode tomar.
#: Maior que o dos vizinhos porque aqui ela é a fonte principal, não um extra
#: — ver a chamada em `build_radio_batch`.
_GENRE_CATALOGUE_BUDGET_S = 2.0

_GAP_SEEDS_BUDGET_S = 0.8



#: ⚠️ `_MIN_SERVEABLE = 5` MORAVA AQUI E NÃO ERA LIDO EM LUGAR NENHUM — resíduo
#: de um piso de servibilidade removido há tempo. O conceito voltou com nome e
#: razão medida: `policy.PISO_SERVIVEL`.

_FAME_ARTIST_CAP = fame.ARTIST_CAP

_DEFAULT_STATION_SEEDS = [
    "top hits",
    "popular songs",
    "greatest hits",
    "feel good music",
]






@dataclass(frozen=True, slots=True)
class Admissao:
    """O veredito de `_Batch.admit`: entrou, e se não entrou, POR QUÊ."""

    ok: bool
    motivo: str

    def __bool__(self) -> bool:
        return self.ok


@dataclass
class Livro:
    """O livro-caixa do dedupe: o que este lote JÁ TEM."""

    #: Ids já reivindicados — começa com as exclusões do ouvinte (fila,
    #: recentes, histórico) e cresce a cada faixa admitida.
    vistos: set[str] = field(default_factory=set)
    #: A guarda de MESMA MÚSICA entre sementes. Ver `identity.song_key`.
    chaves: set[str] = field(default_factory=set)
    #: Faixas admitidas por artista dobrado, e o teto. É o que impede um
    #: artista fundo no índice de dominar o lote — `artista_cheio`.
    por_artista: dict[str, int] = field(default_factory=dict)

    def exclui(self, ids: set[str]) -> None:
        """Semeia o que o ouvinte já ouviu. Chamado uma vez, na construção."""
        self.vistos.update(ids)

    def ja_tem(self, env: MediaEnvelope, *, anchor: str) -> bool:
        """Esta faixa já está no lote — pelo id ou pela MÚSICA?"""
        return dedupe.e_duplicata(env, self.vistos, self.chaves, anchor=anchor)

    def artista_cheio(self, env: MediaEnvelope, *, anchor: str, teto: int) -> bool:
        """Se este artista já tem tudo a que tinha direito neste lote."""
        if anchor:
            return False
        key = identity.artist_key(artist_of(env))
        if not key:
            return False
        return self.por_artista.get(key, 0) >= teto

    def credita(self, env: MediaEnvelope) -> None:
        """Conta mais uma faixa para o artista desta."""
        key = identity.artist_key(artist_of(env))
        if key:
            self.por_artista[key] = self.por_artista.get(key, 0) + 1


@dataclass(frozen=True)
class Requisicao:
    """O PEDIDO: o que o ouvinte pediu, fixo do começo ao fim do lote."""

    seed: str
    anchor: str
    country: str | None
    lang: str | None
    limit: int
    user_sub: str
    genre: bool
    youtube_down: bool
    # The listener asked for playback that survives the screen locking, so a
    # direct-audio track is allowed to survive the YouTube-only filter below
    # and be RANKED by the client rather than dropped before it is ever seen.
    background_capable: bool = False
    per_artist_cap: int = 99
    atribuicao_do_alvo: dict[str, tuple[str, str]] = field(default_factory=dict)
    pedido: str = ""
    #: O rastro desta requisição, quando alguém está medindo. `None` é o caso
    #: NORMAL e tem de funcionar igual — um instrumento obrigatório seria um
    #: instrumento que muda o que mede.
    funil: Funil | None = None


@dataclass
class _Batch:
    """The state one batch accumulates, so a SOURCE can be a function."""


    seeds: list[str]

    requisicao: Requisicao

    pool: list[MediaEnvelope] = field(default_factory=list)
    #: O livro-caixa do dedupe — ver `Livro`. Três campos que tinham
    #: dono único (`admit`) e viraram um objeto com nome.
    livro: Livro = field(default_factory=Livro)


    #: O recipiente do CHAMADOR para o melhor-até-agora. Ver o parâmetro
    #: `parcial` de `build_radio_batch`: quem chama com prazo lê daqui quando
    #: o prazo vence, porque `asyncio.wait_for` descarta o que foi cancelado.
    parcial: list[MediaEnvelope] | None = None

    # What the fan-out found, before exclusions — the cross-user pool.
    shareable: list[MediaEnvelope] = field(default_factory=list)
    shared_seen: set[str] = field(default_factory=set)
    shared_keys: set[str] = field(default_factory=set)

    # Channels worth harvesting after the batch is complete.
    harvest_channels: dict[str, str] = field(default_factory=dict)

    #: As sementes que são ALVOS NOMEADOS ("Def Leppard Rocket"), e não nomes
    #: de artista nem variações. Só elas têm título esperado, e só nelas a
    #: busca pode exigir relevância — ver `search._RELEVANCIA_DO_ALVO`.
    alvos_nomeados: set[str] = field(default_factory=set)


    do_pedido: set[str] = field(default_factory=set)

    prevetted: set[str] = field(default_factory=set)

    # The anchor artist's own top tracks, fetched at most once per batch.
    _famous: list[str] | None = None

    # Per-artist fame tables for a GENRE batch — see `fame_tables`.
    _fame_tables: dict[str, dict[str, int]] | None = None

    recusas: dict[str, int] = field(default_factory=dict)
    vereditos: dict[str, str | None] = field(default_factory=dict)




    @property
    def seed(self) -> str:
        return self.requisicao.seed

    @property
    def anchor(self) -> str:
        return self.requisicao.anchor

    @property
    def country(self) -> str | None:
        return self.requisicao.country

    @property
    def lang(self) -> str | None:
        return self.requisicao.lang

    @property
    def limit(self) -> int:
        return self.requisicao.limit

    @property
    def user_sub(self) -> str:
        return self.requisicao.user_sub

    @property
    def genre(self) -> bool:
        return self.requisicao.genre

    @property
    def youtube_down(self) -> bool:
        return self.requisicao.youtube_down

    @property
    def background_capable(self) -> bool:
        return self.requisicao.background_capable

    @property
    def per_artist_cap(self) -> int:
        return self.requisicao.per_artist_cap

    @property
    def atribuicao_do_alvo(self) -> dict[str, tuple[str, str]]:
        return self.requisicao.atribuicao_do_alvo

    @property
    def pedido(self) -> str:
        return self.requisicao.pedido

    @property
    def funil(self) -> Funil | None:
        return self.requisicao.funil

    async def famous_titles(self) -> list[str]:
        """The anchor's best-known songs. Free (Last.fm, 7-day cached) and
        memoised, so a genre station never pays for it at all."""
        if self._famous is not None:
            return self._famous
        names: list[str] = []
        if self.anchor:
            try:
                names = await artist_top_tracks(
                    self.anchor, limit=TOP_TRACKS_FETCH_LIMIT
                )
            except Exception:  # a ranking hint must never break the station
                names = []
        self._famous = names
        return names

    async def fame_tables(self) -> dict[str, dict[str, int]]:
        """Each pool artist's own best-known songs, keyed by folded artist."""
        if self._fame_tables is not None:
            return self._fame_tables
        tables = await fame.cached_fame_tables(self.pool)
        self._fame_tables = tables
        return tables

    def admit(self, env: MediaEnvelope) -> Admissao:
        """Claim a track for this user's batch, or reject it — WITH THE REASON."""
        if is_low_quality_track(env):
            passo_de_uma(self.funil, "B1", env, "estrutura")
            return self._recusa("estrutura")
        if self.livro.ja_tem(env, anchor=self.anchor):
            passo_de_uma(self.funil, "F1b", env, "duplicata")
            return self._recusa("duplicata")
        if self.livro.artista_cheio(
            env, anchor=self.anchor, teto=self.per_artist_cap
        ):
            passo_de_uma(self.funil, "O1", env, "teto_artista")
            return self._recusa("teto_artista")
        self.livro.credita(env)
        self.pool.append(env)
        passo_de_uma(self.funil, "B1", env)
        return Admissao(True, "")

    def veio_de(self, track_id: str, fonte: str) -> None:
        """Registra QUEM trouxe esta faixa. Só anota quando alguém está medindo."""
        if self.funil is not None:
            self.funil.veio_de(track_id, fonte)

    def _recusa(self, motivo: str) -> Admissao:
        """Conta a recusa e devolve o veredito. NUNCA decide nada."""
        self.recusas[motivo] = self.recusas.get(motivo, 0) + 1
        return Admissao(False, motivo)



def _catalogue_share(
    rows: list[dict], famous: list[str], limit: int, *, artist: str = ""
) -> list[dict]:
    """Which banked tracks an artist station should open with."""
    def _key(text: str) -> str:
        return identity.clean_title(text, artist=artist)

    rank = {_key(t): i for i, t in enumerate(famous)}
    ordered = sorted(
        rows,
        key=lambda r: rank.get(_key(str(r.get("title") or "")), len(rank)),
    )
    known = [r for r in ordered if _key(str(r.get("title") or "")) in rank]
    ceiling = max(1, int(limit * _CATALOGUE_MAX_SHARE))
    # Unrankable artist: fall back to the index's own order, still bounded.
    return (known or ordered)[:ceiling]


# How many times the batch size to put in front of the model. One call either
# way, so this only trades prompt size for how much choice the ordering has.






def pode_gastar(no_spend: bool) -> bool:
    """Esta requisição pode gastar cota? UMA pergunta, UM dono."""
    return not no_spend






























_REPERTORIO_QUE_IDENTIFICA = 20






def _embalagem_da_mesma(titulo: str, ja_visto: str, na_tabela: set[str]) -> bool:
    """`titulo` é a MESMA música que `ja_visto`, numa embalagem diferente?"""
    if not titulo or not ja_visto or not na_tabela:
        return False
    if not titulo.startswith(ja_visto + " "):
        return False
    # A CURTA TEM DE SER UMA MÚSICA de verdade, senão "Love" engoliria
    # "Love Me Do" — e a LONGA não pode ser, senão são duas músicas.
    return ja_visto in na_tabela and titulo not in na_tabela


async def _refresh_station_pool(
    seed: str,
    country: str | None,
    lang: str | None,
    seeds: list[str],
    user_sub: str | None,
    background_capable: bool = False,
    genre: bool = False,
    #: Quais das `seeds` sao ALVOS NOMEADOS ("Def Leppard Rocket"). So elas
    #: tem titulo esperado, e so nelas a busca pode exigir relevancia.
    alvos_nomeados: set[str] | None = None,
    funil: Funil | None = None,
) -> None:
    """Rebuild one station pool."""
    async def _uma(semente: str) -> list[MediaEnvelope]:
        """As faixas de UMA semente, já filtradas. Nunca levanta."""
        try:
            winner, candidates = await find_all(
                semente, hinted_kind="music", country=country,
                limit=_PER_SEED_LIMIT, user_sub=user_sub, lang=lang,
                interactive=False, seed_is_artist=(semente != seed),
                alvo_nomeado=semente in (alvos_nomeados or set()),
                funil=funil,
            )
        except Exception:  # uma semente ruim não derruba as outras
            return []
        saida: list[MediaEnvelope] = []
        for env in ([winner] if winner else []) + list(candidates):
            if env is None or env.kind != "music" or env.adapter != "youtube":
                passo_de_uma(funil, "B3", env, "nao_youtube")
                continue
            # Os dois `continue` abaixo eram um só `or`; separados, cada um
            # deixa o seu motivo no rastro — e `e_duplicata` continua só
            # rodando quando a estrutura passou, como antes.
            if is_low_quality_track(env):
                passo_de_uma(funil, "B3", env, "estrutura")
                continue
            if dedupe.e_duplicata(env, seen, seen_keys):
                passo_de_uma(funil, "B3", env, "duplicata")
                continue
            passo_de_uma(funil, "B3", env)
            saida.append(env)
        return saida

    try:
        seen: set[str] = set()
        seen_keys: set[str] = set()
        refreshed: list[MediaEnvelope] = []
        for tarefa in asyncio.as_completed([_uma(s) for s in seeds]):
            novas = await tarefa
            if not novas:
                continue
            refreshed.extend(novas)
            await station_pool.save(
                seed, country, lang, novas, background_capable, genre,
                funil=funil,
                ordem_da_cena=fame.ordem_da_cena(seeds, genre=genre),
            )
            log.info(
                "radio_station_pool_refreshed_partial",
                seed=seed[:40], count=len(novas), total=len(refreshed),
            )
        if refreshed:
            log.info("radio_station_pool_refreshed", seed=seed[:40], count=len(refreshed))
    except Exception as exc:
        log.warning(
            "radio_station_pool_refresh_failed",
            seed=seed[:40],
            error_type=type(exc).__name__,
            error=str(exc) or repr(exc),
        )








async def _canonizar(seed: str) -> str:
    """O nome sob o qual o Last.fm indexa esta cena, ou o pedido intacto."""
    from hearqa_ai.home import tag_canonical
    from hearqa_ai.home.providers.lastfm import tag_top_artists

    try:
        canonica = await tag_canonical.canonical_tag(seed)
        if not canonica:
            return seed
        atual, nova = await asyncio.gather(
            tag_top_artists(seed, limit=_GENRE_ARTIST_WINDOW),
            tag_top_artists(canonica, limit=_GENRE_ARTIST_WINDOW),
        )
        # MAIS ARTISTAS = MAIS AUTORIDADE. Uma tag que o Last.fm mal conhece
        # devolve um punhado de nomes obscuros; a canônica devolve a cena.
        if len(nova) > len(atual):
            log.info(
                "radio_seed_canonizada",
                pedido=seed[:40], canonica=canonica[:40],
                antes=len(atual), depois=len(nova),
            )
            return canonica
    except Exception as exc:  # noqa: BLE001 - ver o docstring
        log.info("radio_canonizar_falhou", error=type(exc).__name__)
    return seed







_FAMILIARITY_VALUES = frozenset(
    {FAMILIARITY_FAMILIAR, FAMILIARITY_BALANCED, FAMILIARITY_DISCOVER}
)


def _norm_familiarity(value: str | None) -> str:
    v = (value or "").strip().lower()
    return v if v in _FAMILIARITY_VALUES else FAMILIARITY_BALANCED



_DISCOVER_RECENCY_DAYS = 90

_RECENCY_QUERIES = frozenset({"new music", "fresh finds"})


def _recency_for(query: str) -> int | None:
    """Days-window for a seed query, or None for an unfiltered search."""
    q = query.strip().lower()
    if q in _RECENCY_QUERIES or q.endswith(" new"):
        return _DISCOVER_RECENCY_DAYS
    return None
















































def _marca_alvos_do_conjunto(b: "_Batch") -> None:
    """Marca as sementes de um conjunto como alvos NOMEADOS."""
    if b.alvos_nomeados or not b.seeds:
        return
    if all(len(x.split()) >= 3 for x in b.seeds):
        b.alvos_nomeados = set(b.seeds)




_HARVEST_PER_BATCH = 2

_HARVEST_TRACKS_PER_CHANNEL = 30

# Bounds concurrent background harvests across the whole process, so a burst of
# station starts cannot fan out into an unbounded pile of enumeration.
_HARVEST_SEMAPHORE = asyncio.Semaphore(2)

# Channels already enumerated in this warm instance. An artist's catalogue does
# not change between two refills of the same station, so re-harvesting it would
# spend units to learn nothing.
_harvested_channels: set[str] = set()


async def _schedule_harvest(channels: dict[str, str], *, quantos: int = _HARVEST_PER_BATCH) -> None:
    """Enumerate the channels this batch used, before the response returns."""
    fresh = {ch: vid for ch, vid in channels.items() if ch not in _harvested_channels}
    if not fresh:
        return
    # QUANTOS O PLANO PEDIU, limitado pelo teto da rodada. `plan_for` sabe o
    # tamanho do gap desta requisição; `_HARVEST_PER_BATCH` sabe quanto uma
    # rodada de refil aguenta. O menor dos dois é a resposta.
    picked = list(fresh.items())[: max(0, min(quantos, _HARVEST_PER_BATCH))]
    if not picked:
        return
    for channel, _ in picked:
        _harvested_channels.add(channel)
    await asyncio.gather(
        *[_harvest_one(ch, vid) for ch, vid in picked],
        return_exceptions=True,
    )


async def _harvest_one(channel_title: str, video_id: str) -> None:
    """Enumera um canal e grava o que passa nos portoes. Nunca levanta."""
    async with _HARVEST_SEMAPHORE:
        try:
            if youtube_unavailable():
                return
            details = await enrich_videos([video_id])
            channel_id = (details.get(video_id) or {}).get("channelId") or ""
            if not channel_id:
                return
            gravadas = await harvest_and_bank(
                channel_id, channel_title=channel_title,
                max_tracks=_HARVEST_TRACKS_PER_CHANNEL,
            )
            log.info(
                "radio_harvested",
                channel=channel_title[:40], banked=gravadas,
            )
        except Exception as exc:  # noqa: BLE001 - colher e um bonus, nunca a estacao
            log.info(
                "radio_harvest_failed",
                channel=channel_title[:40], error=type(exc).__name__,
            )


async def _from_catalogue(b: _Batch) -> Yield:
    """Fill the pool from the index we already own. ZERO YouTube units."""
    y = Yield(fonte="catalogo")
    songs = await song_store.by_artist(identity.artist_key(b.seed))
    rows = [c for s in songs if (c := song_store.o_tocavel(s.get("candidates")))]
    if not rows:
        return y

    rows = _catalogue_share(rows, await b.famous_titles(), b.limit, artist=b.seed)

    from hearqa_ai.home.discovery.search import envelope_from_stored_song

    for row in rows:
        try:
            env = envelope_from_stored_song(row)
        except Exception:  # a malformed row must not sink the batch
            continue
        if b.admit(env):
            # JÁ VETADO NA ESCRITA — ver `prevetted`. `song_store._playable`
            # remove os rejeitados antes de a linha chegar aqui.
            b.prevetted.add(env.id)
            y.tracks.append(env)
            b.veio_de(env.id, y.fonte)
            y.prevetted.add(env.id)
            canal = (row.get("channelId") or "").strip()
            if canal and env.subtitle:
                y.channels.setdefault(env.subtitle.strip(), env.src)


    log.info(
        "radio_catalogue_first",
        seed=b.seed[:40], banked=len(rows), pooled=len(y.tracks),
    )
    return y


async def _neighbour_famous(artist: str) -> list[str]:
    """As mais conhecidas de um vizinho — grátis: Last.fm cacheado 7 dias, zero cota do YouTube."""
    try:
        return await artist_top_tracks(artist, limit=TOP_TRACKS_FETCH_LIMIT)
    except Exception:  # uma dica de ordenação nunca pode quebrar a estação
        return []


async def _cota_restante() -> int:
    """Quantas buscas ainda cabem hoje. Nunca levanta."""
    try:
        return await youtube_budget.remaining_today()
    except Exception:  # noqa: BLE001 - ver o docstring
        return youtube_budget.DAILY_UNITS


async def _nenhum_alvo() -> list:
    """A cena vazia (estação de artista) não contribui alvos — e isso é
    abstenção, não falha: os alvos por artista bastam ali."""
    return []


async def _seeds_do_gap(
    nomes: list[str], atuais: list[str], *, cena: str = ""
) -> tuple[list[str], int | None, int | None, int | None]:
    """As sementes de busca dirigidas ao que o banco NÃO cobre, e QUANTO cobre."""
    from hearqa_ai.home.discovery import coverage, named_seeds, targets

    if not nomes or not atuais:
        return atuais, None, None, None
    try:
        por_artista, da_cena = await asyncio.gather(
            asyncio.wait_for(
                targets.targets_for(
                    nomes[:_GENRE_ARTIST_WINDOW],
                    source="tag",
                    artist_top_tracks=artist_top_tracks,
                ),
                timeout=_GAP_SEEDS_BUDGET_S,
            ),
            asyncio.wait_for(
                targets.targets_da_cena(cena, tag_top_tracks=tag_top_tracks),
                timeout=_GAP_SEEDS_BUDGET_S,
            ) if cena else _nenhum_alvo(),
        )
        alvos = target_mod.dedupe([*da_cena, *por_artista])
        cov = await asyncio.wait_for(
            coverage.measure(alvos), timeout=_GAP_SEEDS_BUDGET_S
        )
    except Exception as exc:  # noqa: BLE001 - incl. TimeoutError; ver o docstring
        log.info("radio_gap_seeds_skipped", error=type(exc).__name__)
        return atuais, None, None, None

    faltantes = cov.missing
    if not cena and atuais:
        pedido = identity.artist_key(atuais[0])
        do_pedido = [
            a for a in faltantes if identity.artist_key(a.artist) == pedido
        ]
        if do_pedido:
            faltantes = do_pedido

    # A AUDIÊNCIA DAS MÚSICAS QUE FALTAM, do banco. Sem isto a escolha das
    # buscas cai no `rank`, que mistura duas escalas incompatíveis:
    # a posição num catálogo e a posição numa cena, e gasta a cota no empate errado.
    try:
        fatos = await asyncio.wait_for(
            song_store.fatos_de([a.key for a in faltantes if a.key]),
            timeout=_GAP_SEEDS_BUDGET_S,
        )
        audiencia = {
            tuple(sk.split("|")[-2:]): int(f["listeners"])
            for sk, f in fatos.items() if f.get("listeners") is not None
        }
    except Exception:  # noqa: BLE001 - sem números, o `rank` ainda decide
        audiencia = {}

    # QUEM A CENA CONFIRMA. Sem isto, ordenar por audiência amplifica o
    # intruso: em `forro` o topo era Milton Nascimento, Marina Sena e Lady
    # Gaga, nenhum deles com `forro` nas próprias tags.
    try:
        confirmados = await asyncio.wait_for(
            lastfm_confirma_a_cena(
                [a.artist for a in faltantes if a.artist], cena
            ),
            timeout=_GAP_SEEDS_BUDGET_S,
        ) if cena else set()
    except Exception:  # noqa: BLE001 - sem confirmação, a audiência decide
        confirmados = set()

    novas = named_seeds.seeds_from_gap(
        faltantes, limit=min(len(atuais), _MAX_SEED_SET),
        audiencia=audiencia,
        da_cena=confirmados,
        per_artist=1 if cena else _MAX_SEED_SET,
    )
    if not novas:
        # MEDIU e não há semente melhor — a cobertura vale, e é justamente o
        # caso em que o banco cobre tudo.
        return atuais, len(cov.hits), cov.faltam_famosos, cov.asked
    log.info(
        "radio_gap_seeds",
        pedidos=len(alvos), tem=len(cov.hits), sementes=len(novas),
        # ⚠️ O NÚMERO QUE DECIDE, e ele faltava no log tanto quanto na decisão:
        # `tem` conta faixas, `faltam_famosos` conta as que alguém conhece.
        famosos_no_banco=cov.hits_famosos, faltam_famosos=cov.faltam_famosos,
        exemplo=novas[0][:60],
    )
    # ⚠️ `cov.asked` VIAJA JUNTO, e sem ele o plano comparava unidades
    # diferentes: `hits` é relativo ao PEDIDO e o alvo de estoque era absoluto
    # (200 faixas). Com 117 alvos, `falta` nunca zerava. Ver `plan.plan_for`.
    return novas, len(cov.hits), cov.faltam_famosos, cov.asked


async def _from_banked_neighbours(b: _Batch) -> Yield:
    """Preenche com VIZINHOS já bancados a parte do lote que o âncora não pode ocupar."""
    if len(b.pool) >= b.limit or not b.seed:
        return Yield()
    try:
        vizinhos = await asyncio.wait_for(
            similar_seeds(b.seed, limit=_NEIGHBOUR_FETCH),
            timeout=_NEIGHBOUR_BUDGET_S,
        )
    except Exception:  # inclui TimeoutError — nunca custa a estação
        return Yield()

    return await _from_banked_names(b, vizinhos, fonte="vizinhos")


async def _from_banked_names(
    b: _Batch,
    nomes: list[str],
    *,
    budget_s: float = _NEIGHBOUR_BUDGET_S,
    fonte: str = "indice",
) -> Yield:
    """Para cada NOME, leia o índice e ordene pelas mais famosas DAQUELE nome."""
    from hearqa_ai.home.discovery.search import envelope_from_stored_song

    y = Yield(fonte=fonte)

    async def _ler(nome: str) -> tuple[str, list[dict], list[str]]:
        try:
            songs, famosas = await asyncio.gather(
                song_store.by_artist(identity.artist_key(nome)),
                _neighbour_famous(nome),
            )
            return nome, songs, famosas
        except Exception:  # noqa: BLE001 - um artista falho não custa os outros
            return nome, [], []

    try:
        lidos = await asyncio.wait_for(
            asyncio.gather(*(_ler(n) for n in nomes), return_exceptions=True),
            timeout=budget_s,
        )
    except (TimeoutError, asyncio.TimeoutError):
        lidos = []

    prazo = time.monotonic() + budget_s
    for resultado in lidos:
        if isinstance(resultado, BaseException):
            continue
        nome, songs, famosas = resultado
        # PARA NO RELÓGIO, não só no tamanho. Cada vizinho custa uma leitura do
        # DynamoDB mais uma do Last.fm, e são elas que somam — o teto de tempo
        # é o que garante que um índice lento não custe a fila.
        if len(b.pool) >= b.limit or time.monotonic() > prazo:
            break
        if not songs:
            continue
        # UM TETO POR VIZINHO, pelo mesmo motivo do teto do âncora: sem ele o
        # primeiro vizinho com catálogo fundo (Judas Priest, 41 linhas) toma o
        # lote inteiro e a estação vira a discografia de OUTRO artista.
        rows = _catalogue_share(
            [c for s in songs if (c := song_store.o_tocavel(s.get("candidates")))],
            famosas, b.limit, artist=nome,
        )
        for row in rows:
            if len(b.pool) >= b.limit:
                break
            try:
                env = envelope_from_stored_song(row)
            except Exception:  # uma linha malformada não afunda o lote
                continue
            if b.admit(env):
                b.prevetted.add(env.id)
                canal = (row.get("channelId") or "").strip()
                if canal and env.subtitle:
                    # Mesma razao do `_from_catalogue`: o canal e um alvo de
                    # colheita gratuito que estava sendo jogado fora.
                    y.channels.setdefault(env.subtitle.strip(), env.src)
                y.tracks.append(env)
                b.veio_de(env.id, y.fonte)
                y.prevetted.add(env.id)

    if y.tracks:
        log.info(
            "radio_banked_neighbours",
            seed=b.seed[:40], added=len(y.tracks), neighbours=len(nomes),
        )
    return y


async def _from_fanout(
    b: _Batch, search_lang: str | None, *, interactive: bool = True,
    max_buscas: int | None = None,
) -> Yield:
    """Fan out the seed set (with this relevanceLanguage) and add what it finds to the batch."""
    y = Yield(fonte="fanout")
    sementes = b.seeds[:max_buscas] if max_buscas else b.seeds
    gathered = await asyncio.gather(
        *[
            find_all(
                s, hinted_kind="music", country=b.country,
                limit=_PER_SEED_LIMIT, user_sub=b.user_sub, lang=search_lang,
                published_within_days=_recency_for(s),
                seed_is_artist=(s != b.seed),
                # ⚠️ ESTA SEMENTE TEM TÍTULO ESPERADO? Só um alvo do gap tem,
                # e é a diferença entre poder exigir relevância e esvaziar a
                # estação. Ver `search._RELEVANCIA_DO_ALVO`.
                alvo_nomeado=(s in b.alvos_nomeados),
                # ⚠️ E QUEM É A MÚSICA, para a linha ser gravada sob a chave
                # que o pedido consulta. Ver `_Batch.atribuicao_do_alvo`.
                atribuicao=b.atribuicao_do_alvo.get(s),
                interactive=interactive,
            )
            for s in sementes
        ],
        return_exceptions=True,
    )
    # ⚠️ A SEMENTE ANDA JUNTO DO RESULTADO, e é só aqui que ela existe. O
    # `gather` devolve na MESMA ordem das sementes, e sem o `zip` esse par se
    # perde para sempre: medido no pool vivo de `forro`, 16 de 45 faixas são
    # resultados de uma busca por *Xangai* (Orange Caramel, Nicki Minaj, Lee
    # Marrow), e investigar como entraram era impossível — a linha guardada
    # não diz qual pedido a trouxe. Ver `MediaEnvelope.achadoPor`.
    for semente_da_busca, outcome in zip(sementes, gathered, strict=True):
        if isinstance(outcome, BaseException):
            log.warning("radio_seed_search_failed", error=str(outcome))
            continue
        winner, candidates = outcome
        for env in ([winner] if winner else []) + list(candidates):
            if env is not None and not env.achadoPor:
                env.achadoPor = semente_da_busca
            if env is None or env.id in b.livro.vistos:
                continue
            if env.kind != "music":
                continue
            if env.adapter != "youtube" and not (b.youtube_down or b.background_capable):
                continue
            if is_low_quality_track(env):
                continue
            if not dedupe.e_duplicata(env, b.shared_seen, b.shared_keys):
                b.shareable.append(env)
                y.shareable.append(env)
            # Structural gate + same-song dedup, shared with the catalogue
            # path so a cached pool cannot reintroduce the duplicate-song
            # problem this already solves.
            if not b.admit(env):
                continue
            y.tracks.append(env)
            b.veio_de(env.id, y.fonte)
            if env.adapter == "youtube" and env.subtitle:
                b.harvest_channels.setdefault(env.subtitle.strip(), env.src)
                y.channels.setdefault(env.subtitle.strip(), env.src)

    return y






async def _completa_do_indice(
    b: _Batch,
    servidas: list[MediaEnvelope],
    *,
    seed: str | None,
    seeds: list[str],
    genre: bool,
    limit: int,
) -> list[MediaEnvelope]:
    """Completa uma fila curta — OU POBRE — com o que o ÍNDICE já tem.

    ⚠️ `faltam <= 0` MEDIA COMPRIMENTO, E O QUE DECIDE É QUALIDADE. Uma fila
    cheia de faixa `funda` tem `faltam = 0` e saía aqui, com as famosas do
    índice nunca consultadas. Medido numa cena de pool raso: 12 faixas no pool
    (5 famosas e 7 `funda`), 18 famosas da mesma cena paradas no índice, e a
    fila servia as 20 vagas cheias — 7 delas `funda`. Ver `decisoes-medidas`.

    A cadeia que produzia isso: `_so_as_famosas` anexa as `funda` quando as
    famosas estão abaixo do piso, a fila enche, e só então esta função roda.
    Completava-se com material PIOR antes de perguntar se havia MELHOR.

    Agora a porta abre também quando as famosas estão abaixo de
    `policy.PISO_SERVIVEL` — e aí `faltam` é quantas vagas as `funda` ocupam,
    porque é isso que há para substituir.

    ⚠️ CIRÚRGICO, e medido nas 5 cenas do banco: dispara nas três de pool raso
    (5, 6 e 1 famosas) e **não roda** nas duas que já passam do piso (17 e 36).
    Quem já entrega fila boa não é tocado.

    ⚠️ E NÃO CUSTA BUSCA NEM ESCREVE. `_das_famosas_do_banco` lê o índice por
    `song_store.famosas_de` — só linhas com veredito `famosa`. Quem decide
    quantas buscas comprar é `plan.plan_for`, que roda ANTES desta função e
    olha a cobertura do BANCO, nunca o comprimento da fila: uma fila satisfeita
    pelo índice não faz o app parar de comprar.

    Nunca levanta.
    """
    famosas_na_fila = _quantas_famosas(servidas[:limit], b.vereditos)
    #: Quantas vagas há para MELHORAR: as vazias, ou as que a `funda` ocupa.
    faltam = max(
        limit - len(servidas),
        policy.PISO_SERVIVEL - famosas_na_fila,
    )
    if faltam <= 0:
        return servidas
    try:
        nomes = (
            [n for n in seeds if n and n.strip().casefold() != (seed or "").strip().casefold()]
            if genre
            else [seed or ""]
        )
        nomes = [n for n in nomes if n]
        if not nomes:
            return servidas
        y = await _das_famosas_do_banco(b, nomes, faltam)
        # ⚠️ O SEGUNDO RAMO NÃO OLHA VEREDITO, e o índice é 86% faixa funda —
        # ele reintroduz exatamente o material que a seleção acabou de evitar.
        # Até 2026-11-22 ele rodava sempre que a fila não enchesse; agora só
        # abaixo do piso, porque o fundador inverteu a regra: "podemos retornar
        # menos de 20 (...) mas o que trazer precisa ser famoso e sem
        # repeticao". Acima do piso, fila curta é a resposta certa.
        ja_da = len(servidas) + len(y.tracks or [])
        if len(y.tracks) < faltam and ja_da < policy.PISO_SERVIVEL:
            y = await _from_banked_names(b, nomes, budget_s=_GENRE_CATALOGUE_BUDGET_S)
    except Exception as exc:  # noqa: BLE001 - uma fila curta é melhor que nenhuma
        log.info("radio_indice_completa_falhou", error=type(exc).__name__)
        return servidas

    ja = {e.id for e in servidas}
    novas = [e for e in (y.tracks or []) if e.id not in ja]
    # ⚠️ O TETO VALE NO QUE A PONTE TRAZ, e sem isto ela ENCHE com o catálogo
    # de um artista só. Medido numa cena com 2 canções no banco e 8 famosas de
    # UM artista no índice: a fila servida virou 14 de 20 dele — todas famosas
    # de verdade, e ainda assim uma playlist de uma banda, que o fundador
    # chamou de ruim. Ver `decisoes-medidas`.
    #
    # O teto aqui é sobre o LOTE NOVO: `servidas` já passou pelos degraus de
    # variedade, e cortar o que já está servido reabriria vaga para o próprio
    # material que acabou de ser cortado.
    #
    # ⚠️ NENHUM NÚMERO NOVO: `b.per_artist_cap` é `limit // 6`. E a estação de
    # ARTISTA não leva teto — ali o âncora É o pedido.
    if novas and not b.anchor and b.per_artist_cap:
        antes_do_teto = novas
        novas = station_pool._cap_por_artista(novas, b.per_artist_cap)
        passo(b.funil, "O1", antes_do_teto, novas, motivo="teto_artista")
    if not novas:
        return servidas
    juntas = servidas + novas
    passo(b.funil, "B5", servidas, juntas, reposto=("indice", len(novas)))
    juntas = await ordena_a_fila(b, juntas, limit=limit, anchor=b.anchor)
    log.info(
        "radio_indice_completou",
        seed=(seed or "")[:40], antes=len(servidas), depois=min(len(juntas), limit),
        # ⚠️ QUANTO ELE REPÔS, e não só o antes/depois. É a metade simétrica do
        # funil: um degrau que tira 12 e repõe 12 é saudável, um que tira 12 e
        # repõe 3 é o defeito, e sem este número os dois se parecem.
        repostos=max(0, min(len(juntas), limit) - len(servidas)),
    )
    return juntas[:limit]





def _veredito_por_faixa(
    envelopes: list[MediaEnvelope], vereditos: dict[str, str | None] | None,
) -> dict[str, str]:
    """`{id: famosa | funda | sem veredito}` — o que a caixa B4 leu de cada
    faixa, para o rastro mostrar `B4(famosa)`. Só leitura; nada decide."""
    saida: dict[str, str] = {}
    for e in envelopes:
        chave = fame.chave_de(e)
        v = (vereditos or {}).get(chave.sk) if chave else None
        saida[e.id] = v or "sem veredito"
    return saida


async def _publica_o_parcial_cedo(
    b: _Batch,
    fresh: list[MediaEnvelope],
) -> list[MediaEnvelope]:
    """Publica uma fila jogável ANTES de enriquecer, e devolve `fresh`."""
    await _publica_as_famosas(
        b, fresh, limit=b.limit, anchor=b.anchor, motivo="cedo",
    )
    try:
        fresh = await asyncio.wait_for(
            _com_as_famosas(b, fresh, b.limit),
            timeout=_POOL_REFRESH_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # incl. TimeoutError — nunca fatal
        log.info("radio_canone_indisponivel", error=type(exc).__name__)
    try:
        b.vereditos = await fame.vereditos_do_banco(fresh)
        passo(b.funil, "B4", fresh, fresh, estados=_veredito_por_faixa(fresh, b.vereditos))
    except Exception as exc:  # sem vereditos, o rodízio segue cego
        log.info("radio_vereditos_do_rodizio_indisponiveis",
                 error=type(exc).__name__)
        b.vereditos = {}
    espacado = _spaced(
        fresh, _com_reserva(b.limit), [], anchor=b.anchor,
        score_of=_so_a_fama(b.vereditos),
    )
    passo(b.funil, "O1", fresh, espacado, motivo="fora_do_sorteio")

    antes_da_promocao = list(espacado)
    espacado = _so_as_famosas(espacado, b.vereditos, _com_reserva(b.limit))
    passo(b.funil, "O2", antes_da_promocao, espacado, motivo="nao_famosa")
    b.parcial[:] = espacado
    return fresh


async def _do_pool_guardado(
    b: _Batch,
    cached_pool: tuple[list[MediaEnvelope], bool],
    *,
    seed: str | None,
    seeds: list[str],
    limit: int,
    anchor: str,
    evolve: list[str] | None,
    excluded: set[str],
    fam: str,
    lang: str | None,
    country: str | None,
    genre: bool,
    user_sub: str,
    no_spend: bool,
    background_capable: bool,
    plano: Any,
    ouvidas_ordenadas: list[str],
) -> tuple[list[MediaEnvelope] | None, list[MediaEnvelope]]:
    """A fila que o POOL GUARDADO consegue responder, ou `None` para seguir."""
    stored, is_stale = cached_pool
    guardadas_da_estacao = [e for e in stored if not is_low_quality_track(e)]
    pool_seen: set[str] = set(excluded)
    pool_keys: set[str] = set()
    passo(b.funil, "R", stored, guardadas_da_estacao, motivo="estrutura")
    nao_ouvidas = [env for env in stored if env.id not in excluded]
    passo(b.funil, "F1a", stored, nao_ouvidas, motivo="ja_tocou")
    fresh = [
        env for env in nao_ouvidas
        if not dedupe.e_duplicata(env, pool_seen, pool_keys, anchor=anchor)
    ]
    passo(b.funil, "F1b", nao_ouvidas, fresh, motivo="mesma_musica")
    if b.parcial is not None and fresh:
        fresh = await _publica_o_parcial_cedo(b, fresh)


    pool_serve = (
        len(fresh) >= limit
        or plano.reason == "index_rich"
    )
    if fresh and pool_serve:
        await fame.cached_fame_tables(fresh)
        if not b.anchor:
            fresh = station_pool._cap_por_artista(fresh, b.per_artist_cap)

        b.pool = fresh
        log.info(
            "radio_station_pool_hit",
            seed=(seed or "")[:40],
            stored=len(stored),
            usable=len(fresh),
            stale=is_stale,
        )
        if is_stale:
            if pode_gastar(no_spend):
                try:
                    await asyncio.wait_for(
                        _refresh_station_pool(
                            seed or "", country, lang, seeds, user_sub,
                            background_capable, genre, funil=b.funil,
                        ),
                        timeout=_POOL_REFRESH_TIMEOUT_SECONDS,
                    )
                except Exception as exc:  # incl. TimeoutError — never fatal
                    log.info(
                        "radio_station_pool_refresh_skipped",
                        seed=(seed or "")[:40], error=type(exc).__name__,
                    )
        for env in fresh:
            if env.adapter == "youtube" and env.subtitle:
                b.harvest_channels.setdefault(env.subtitle.strip(), env.src)

        if b.harvest_channels and not b.youtube_down and pode_gastar(no_spend):
            await _schedule_harvest(
                b.harvest_channels, quantos=plano.harvests
            )
        vereditos, rank, audiencia = await fame.sinais_da_fama(b.pool)
        _fame = fame.fame_score_of(audiencia, anchor,
                               fame.ordem_da_cena(seeds, genre=genre),
                               vereditos=vereditos,
                               rank=rank)
        lote = await _ordered(
            b, seed=seed, evolve=evolve,
            excluded=excluded, fam=fam, fame_rank={}, 
            n_seeds=len(seeds), 
            prejudged=None, judged_ids=set(),
            ouvidas_ordenadas=ouvidas_ordenadas,
            guardadas=[e for e in stored if not is_low_quality_track(e)],
            pontuacao=_fame,
            completar_do_indice=True,
            seeds_do_indice=seeds,
            genre_do_indice=genre,
            # ⚠️ NUNCA NO `/play`, e a razão é o relógio: aquele caminho tem
            # 2,5s para a fila INTEIRA e `no_spend` proíbe gastar por contrato.
            # O refil, que o ouvinte já está escutando, pode pagar.
            pode_buscar_mais=pode_gastar(no_spend),
        )
        if b.shareable and seed:
            try:
                await station_pool.save(
                    seed, country, lang, b.shareable, background_capable, genre,
                    # Sem ela a guarda cai na contagem de artistas e recusa toda
                    # escrita num pool cheio — medido, 103 faixas, ZERO entraram.
                    ordem_da_cena=fame.ordem_da_cena(seeds, genre=genre),
                    funil=b.funil,
                )
                log.info(
                    "radio_pool_recebeu_o_canone",
                    seed=(seed or "")[:40], faixas=len(b.shareable),
                )
            except Exception as exc:  # noqa: BLE001 - a fila nunca cai por uma escrita
                log.warning("radio_pool_canone_falhou", error=type(exc).__name__)
        return lote, guardadas_da_estacao
    log.info(
        "radio_station_pool_thin",
        seed=(seed or "")[:40],
        usable=len(fresh),
        stored=len(stored),
        needed=limit,
    )
    return None, guardadas_da_estacao



async def _semeia_o_genero(
    b: _Batch,
    seed: str,
    seeds: list[str],
    *,
    country: str | None,
    no_spend: bool,
) -> None:
    """Enche `b` com os artistas do GÊNERO — a palavra do gênero nunca é semente."""
    nomes_do_genero = [n for n in seeds if n and n.strip().casefold() != (seed or "").strip().casefold()]
    if not nomes_do_genero:
        try:
            nomes_do_genero = await tag_top_artists(
                sementes.clean_tag(seed or "", country),
                limit=_GENRE_ARTIST_WINDOW,
            )
        except Exception:  # noqa: BLE001 - sem artistas, a rota segue como antes
            nomes_do_genero = []
    if nomes_do_genero:
        y = await _from_banked_names(
            b, nomes_do_genero, budget_s=_GENRE_CATALOGUE_BUDGET_S
        )
        b.harvest_channels.update(y.channels)
        _marca_alvos_do_conjunto(b)
        if b.alvos_nomeados:
            pass
        elif pode_gastar(no_spend) and not b.youtube_down:
            antes_do_gap = b.seeds
            b.seeds, _, _, _ = await _seeds_do_gap(nomes_do_genero, b.seeds)
            # ⚠️ SÓ QUANDO O GAP REALMENTE TROCOU. Ele abstém devolvendo a
            # lista original, e aí as sementes continuam sendo nomes de
            # artista ou variações — sem título esperado, sem corte.
            if b.seeds is not antes_do_gap:
                b.alvos_nomeados = set(b.seeds)


async def build_radio_batch(
    user_sub: str,
    seed: str,
    *,
    country: str | None = None,
    limit: int = 15,
    exclude: list[str] | None = None,
    evolve: list[str] | None = None,
    page: int = 0,
    lang: str | None = None,
    familiarity: str | None = None,
    genre: bool = False,
    background_capable: bool = False,
    no_spend: bool = False,
    interactive: bool = True,
    aviso: dict[str, str] | None = None,
    parcial: list[MediaEnvelope] | None = None,
    #: O rastro por faixa (`docs/mapa`), injetado por `scripts/rastro.py`.
    #: `None` em produção: cada `passo(...)` devolve na primeira linha.
    funil: Funil | None = None,
) -> list[MediaEnvelope]:
    """Return up to ``limit`` fresh, POPULAR music tracks for the user's station."""
    excluded: set[str] = {e for e in (exclude or []) if e}
    guardadas_da_estacao: list[MediaEnvelope] = []
    ouvidas_ordenadas = await recent_env_ids_ordered(user_sub)
    excluded |= set(ouvidas_ordenadas)

    pedido_do_usuario = seed or ""
    seed = sementes.localise_national(seed, country)

    if genre and pode_gastar(no_spend):
        seed = await _canonizar(seed)

    fam = _norm_familiarity(familiarity)
    pagina = page + rotation.window_start(
        user_sub=user_sub, seed=seed or "", day=_hoje(), windows=_PAGINAS
    )

    atribuicoes_do_gap: dict[str, tuple[str, str]] = {}
    seeds = (
        [seed] if (no_spend and seed)
        else await sementes.build_seed_set(
            seed, evolve, pagina, fam, genre=genre, country=country, lang=lang,
            atribuicoes=atribuicoes_do_gap,
            # ⚠️ O TETO É DE QUEM CHAMA. `policy.py` registra que `_MAX_SEED_SET`
            # é orçamento de COTA, não de conteúdo — cada semente é uma busca de
            # 100 unidades do balde de ~100/dia do produto inteiro.
            teto_de_sementes=_MAX_SEED_SET,
        )
    )
    if background_capable and genre and seed and seed not in seeds:
        seeds.append(seed)

    anchor = "" if genre or sementes.looks_generic(seed or "") else (seed or "")

    pedido_congelado = Requisicao(
        seed=seed or "",
        pedido=pedido_do_usuario,
        anchor=anchor,
        country=country,
        lang=lang,
        limit=limit,
        user_sub=user_sub,
        genre=genre,
        atribuicao_do_alvo=atribuicoes_do_gap,
        youtube_down=youtube_unavailable(),
        background_capable=background_capable,
        per_artist_cap=max(1, -(-limit // 6)),
        funil=funil,
    )
    b = _Batch(
        requisicao=pedido_congelado,
        seeds=seeds,
        parcial=parcial,
    )
    b.livro.exclui(excluded)



    try:
        cached_pool = await station_pool.load(
            seed or "", country, lang, background_capable, genre, funil=funil,
        )
    except Exception as exc:  # any storage failure is just a cache miss
        log.warning("radio_station_pool_unavailable", error=str(exc))
        cached_pool = None

    cota_hoje = await _cota_restante()
    cobertura: int | None = None
    #: Quantos HITS do pedido faltam. `None` é abstenção — o caminho `/play`
    #: não mede, e forçá-lo a chutar zero leria como "faltam todos".
    faltam_famosos: int | None = None
    alvos_pedidos: int | None = None
    if pode_gastar(no_spend) and not youtube_unavailable() and genre and seeds:
        alvos_do_gap, cobertura, faltam_famosos, alvos_pedidos = await _seeds_do_gap(
            [n for n in seeds if n and n.strip().casefold()
             != (seed or "").strip().casefold()],
            seeds,
            # A CENA PEDIDA, para que os alvos incluam o que ELA reconhece e
            # não só o que cada artista tem de melhor.
            cena=(seed or "") if genre else "",
        )
        if alvos_do_gap:
            seeds = alvos_do_gap
    plano = plan.plan_for(
        limit=limit,
        hits=cobertura or 0,
        searches_left=cota_hoje,
        interactive=pode_gastar(no_spend),
        # ⚠️ O SINAL QUE FALTAVA: um banco de 200 faixas FUNDAS lia como
        # `index_rich` e desligava a descoberta com zero músicas conhecidas.
        faltam_famosos=faltam_famosos,
        alvos_do_pedido=alvos_pedidos,
    )

    if cached_pool is not None:
        lote, guardadas_da_estacao = await _do_pool_guardado(
            b, cached_pool,
            seed=seed, seeds=seeds, limit=limit, anchor=anchor, evolve=evolve,
            excluded=excluded, fam=fam, lang=lang, country=country,
            genre=genre, user_sub=user_sub, no_spend=no_spend,
            background_capable=background_capable, plano=plano,
            ouvidas_ordenadas=ouvidas_ordenadas,
        )
        if lote is not None:
            if len(lote) >= limit:
                return lote
            completada = await similaridade.completa_a_fila(
                pedido=pedido_do_usuario or seed, limit=limit,
                aviso=aviso, ja_servidas=lote,
                country=country,
            )
            passo(b.funil, "B5", lote, completada,
                  reposto=("cena_vizinha", max(0, len(completada) - len(lote))))
            return completada

    if genre:
        await _semeia_o_genero(
            b, seed, seeds, country=country, no_spend=no_spend,
        )
    if not genre:
        b.harvest_channels.update((await _from_catalogue(b)).channels)

        b.harvest_channels.update((await _from_banked_neighbours(b)).channels)

    teto_de_buscas = plano.searches or None

    spend = pode_gastar(no_spend)

    if spend:
        await _from_fanout(b, lang, interactive=interactive, max_buscas=teto_de_buscas)

    if spend and not b.pool and lang:
        await _from_fanout(b, None, interactive=interactive, max_buscas=teto_de_buscas)
        if b.pool:
            log.info("radio_lang_fallback_used", seed=(seed or "")[:40], pool=len(b.pool))

    prejudged: set[str] | None = None
    judged_ids: set[str] = set()
    if b.shareable and seed and not b.youtube_down:
        try:
            prejudged, judged_ids, resolvidos = await station_pool.save(
                seed, country, lang, b.shareable, b.background_capable, genre,
                # A mesma ordem que a fila usa para ranquear — ver a chamada
                # em `_refresh_station_pool`.
                ordem_da_cena=fame.ordem_da_cena(b.seeds, genre=genre),
                funil=b.funil,
            )
            if resolvidos:
                por_id = {e.id: e for e in resolvidos}
                b.pool = [por_id.get(e.id, e) for e in b.pool]
        except Exception as exc:  # a failed write must not cost the batch
            log.warning("radio_station_pool_save_failed", error=str(exc))

    if b.harvest_channels and not b.youtube_down:
        await _schedule_harvest(
            b.harvest_channels,
            # ZERO no caminho da primeira música: `_schedule_harvest` volta sem
            # tocar em nada, e os canais seguem coletados para a próxima
            # requisição — que é o refil, onde há tempo para colhê-los.
            quantos=plano.harvests if pode_gastar(no_spend) else 0,
        )

    # Judge BEFORE ordering: `_spaced` rotates whatever it is handed, so a
    # demoted upload must already be behind the real records when the
    # rotation picks one track per artist.
    famous = await b.famous_titles()
    fame_rank = {
        identity.clean_title(t, artist=anchor): i for i, t in enumerate(famous)
    }
    lote = await _ordered(
        b, seed=seed, 
        evolve=evolve, excluded=excluded, fam=fam,
        fame_rank=fame_rank, n_seeds=len(seeds),
        prejudged=prejudged, judged_ids=judged_ids,
        ouvidas_ordenadas=ouvidas_ordenadas,
        guardadas=guardadas_da_estacao,
        pode_buscar_mais=False,
    )
    if lote and len(lote) >= limit:
        return lote
    completada = await similaridade.completa_a_fila(
        pedido=pedido_do_usuario or seed, limit=limit, aviso=aviso,
        ja_servidas=lote or [],
        country=country,
    )
    passo(b.funil, "B5", lote or [], completada,
          reposto=("cena_vizinha", max(0, len(completada) - len(lote or []))))
    return completada




async def _ordered(
    b: _Batch,
    *,
    seed: str,
    evolve: list[str] | None,
    excluded: set[str],
    fam: str,
    fame_rank,
    n_seeds: int,
    prejudged: set[str] | None,
    judged_ids: set[str],
    ouvidas_ordenadas: list[str],
    guardadas: list[MediaEnvelope],
    pontuacao: Callable[[MediaEnvelope], float] | None = None,
    # `completar_do_indice`: só o caminho do pool tinha este degrau, e ele é o
    # que impede a fila curta quando o pool serve mas não enche.
    completar_do_indice: bool = False,
    seeds_do_indice: list[str] | None = None,
    genre_do_indice: bool = False,
    pode_buscar_mais: bool = False,
) -> list[MediaEnvelope]:
    """A terceira fase: pontuar, julgar, e rodar por artista."""
    if b.prevetted:
        judged_ids = judged_ids | b.prevetted
        if prejudged is None:
            prejudged = set()

    if b.parcial is not None and b.pool and not b.parcial:
        await _publica_as_famosas(
            b, b.pool, limit=b.limit, anchor=b.anchor, motivo="frio",
        )
    com_famosas = await _com_as_famosas(b, b.pool, b.limit)
    passo(b.funil, "B7", b.pool, com_famosas,
          reposto=("famosas_do_banco", max(0, len(com_famosas) - len(b.pool))))
    tabelas = await b.fame_tables()
    audiencia = await fame.audiencia_do_banco(com_famosas)
    # ⚠️ O NOME DO CATÁLOGO TAMBÉM AQUI — SEXTA OCORRÊNCIA DA ARMADILHA que
    # `test_o_teto_vale_nos_dois_retornos.py` documenta: *"toda regra que
    # decide o CONTEÚDO da fila precisa correr nos dois retornos"*. Este é o
    # retorno que serve o `/play`, e ele chama `_uma_vaga_por_musica` direto,
    # sem passar por `ordena_a_fila`. Medido: a sequência colapsava "Fly Like
    # An Eagle" em 2 vagas e a fila servida tinha 4, porque só a sequência
    # tinha recebido o argumento.
    nomes_do_catalogo = await fame.nomes_do_catalogo(com_famosas)
    b.pool = _uma_vaga_por_musica(
        com_famosas, tabelas, b.limit, nomes=nomes_do_catalogo
    )
    passo(b.funil, "F1b", com_famosas, b.pool, motivo="mesma_musica")
    # ⚠️ O TETO POR ARTISTA TAMBÉM AQUI — SÉTIMA OCORRÊNCIA DA ARMADILHA, e a
    # ponte do índice a tornou visível em vez de criá-la.
    #
    # Este é o retorno do REFIL (`/radio`), e ele aplicava o teto por CANÇÃO
    # (acima) e `_spaced` (abaixo) — mas `_spaced` só ESPAÇA: esgotados os
    # outros artistas, a rotação volta ao mesmo. Medido com o índice
    # alimentando a fila: a 1ª rodada mostrava `O1 (teto_artista)` no rastro e
    # a rodada do refil não — e 18 das 20 vagas eram de um artista só.
    #
    # ⚠️ NENHUM NÚMERO NOVO: `b.per_artist_cap` é `limit // 6` (4 para 20
    # vagas), calculado em `build_radio_batch` e já aplicado em
    # `_do_pool_guardado` e em `ordena_a_fila`. Aqui ele só passa a correr onde
    # não corria.
    #
    # ⚠️ E A ESTAÇÃO DE ARTISTA NÃO LEVA TETO: num pedido por um nome o âncora
    # É o pedido, e `_spaced` já lhe reserva uma fatia.
    if not b.anchor and b.per_artist_cap:
        antes_do_teto = b.pool
        b.pool = station_pool._cap_por_artista(b.pool, b.per_artist_cap)
        passo(b.funil, "O1", antes_do_teto, b.pool, motivo="teto_artista")
    b.vereditos, rank_no_artista, audiencia_crua = await fame.sinais_da_fama(b.pool)
    passo(b.funil, "B4", b.pool, b.pool, estados=_veredito_por_faixa(b.pool, b.vereditos))

    if pontuacao is not None:
        pool = list(b.pool)
        scores = {e.id: pontuacao(e) for e in pool}
        demoted = set()
    else:
        pool, scores, demoted = await _ranked(
            b.pool, b.limit, fame_rank=fame_rank, fame_tables=audiencia,
            anchor=b.anchor,
            prejudged=prejudged, judged_ids=judged_ids,
        )
    keepers = [e for e in pool if e.id not in demoted]
    # N5 só MARCA o veredito ("não canta"); o que sai de fato aparece nos
    # degraus seguintes. Marcar como corte aqui mentiria quando `keepers`
    # não enche e o rebaixado continua na fila.
    passo(b.funil, "N5", pool, pool,
          estados={e.id: "nao_canta" for e in pool if e.id in demoted})
    if len(keepers) >= b.limit:
        pool = keepers
    elif pool and not keepers:
        log.info(
            "radio_lote_todo_reprovado",
            seed=(b.seed or "")[:40], descartadas=len(pool),
        )
        pool = []

    if pool:
        try:
            nao_sao_musica = await classify.non_song_indexes(
                [recording_judge.label(e.title or "", e.subtitle) for e in pool]
            )
        except Exception as exc:  # noqa: BLE001 - o portão falha, a fila não
            log.info("radio_classify_indisponivel", error=type(exc).__name__)
            nao_sao_musica = set()
        if nao_sao_musica:
            sobram = [
                e for i, e in enumerate(pool) if i not in nao_sao_musica
            ]
            log.info(
                "radio_nao_musica_removida",
                antes=len(pool), depois=len(sobram),
                titulos=[
                    (pool[i].title or "")[:50] for i in sorted(nao_sao_musica)[:5]
                ],
            )
            passo(b.funil, "N4", pool, sobram, motivo="nao_e_musica")
            pool = sobram


    vagas = _com_reserva(b.limit)
    resposta = [e for e in pool if e.id in b.do_pedido]
    if len(resposta) >= b.limit:
        universo, alvo = resposta, min(len(resposta), vagas)
    else:
        vistos = {e.id for e in resposta}
        universo = resposta + [e for e in pool if e.id not in vistos]
        alvo = vagas
    pool = _quem_toca_hoje(
        universo, alvo,
        score_of=_banda_da_fama(
            b.vereditos, lambda e: scores.get(e.id, 0.0),
            rank=rank_no_artista,
            audiencia=audiencia_crua,
        ),
    )
    pool = _spaced(
        pool, _com_reserva(b.limit), evolve or [], anchor=b.anchor,
        score_of=_banda_da_fama(
            b.vereditos, lambda e: scores.get(e.id, 0.0),
            rank=rank_no_artista,
            audiencia=audiencia_crua,
        ),
        # Ver a chamada do caminho do pool: a fama manda na ordem, a semente
        # do ouvinte desempata dentro da banda.
        rng=_rng_da_ordenacao(),
    )
    passo(b.funil, "O1", universo, pool, motivo="fora_do_sorteio")
    # O melhor-até-agora passa a ser a fila ordenada: se o prazo vencer depois
    # daqui, quem espera recebe a versão boa e não a crua.
    if b.parcial is not None and pool:
        b.parcial[:] = pool[:b.limit]
    log.info(
        "radio_batch_built",
        user_sub=b.user_sub[:8],
        seed=(seed or "")[:40],
        familiarity=fam,
        lang=b.lang,
        evolve=len(evolve or []),
        seeds=n_seeds,
        excluded=len(excluded),
        pool=len(pool),
        returned=min(b.limit, len(pool)),
        **({"recusas": b.recusas} if b.recusas else {}),
    )
    return await _completa_a_fila(
        b, pool,
        seed=seed,
        guardadas=guardadas,
        ouvidas_ordenadas=ouvidas_ordenadas,
        completar_do_indice=completar_do_indice,
        seeds_do_indice=seeds_do_indice,
        genre_do_indice=genre_do_indice,
        pode_buscar_mais=pode_buscar_mais,
    )


async def _completa_a_fila(
    b: _Batch,
    pool: list[MediaEnvelope],
    *,
    seed: str,
    guardadas: list[MediaEnvelope],
    ouvidas_ordenadas: list[str],
    completar_do_indice: bool,
    seeds_do_indice: list[str] | None,
    genre_do_indice: bool,
    pode_buscar_mais: bool,
) -> list[MediaEnvelope]:
    """A QUARTA fase: da fila ordenada até as 20 que o ouvinte recebe."""
    servidas = await _drop_unheard(pool, seed)
    passo(b.funil, "F1d", pool, servidas, motivo="ninguem_ouve")
    antes_da_promocao = list(servidas)
    servidas = _so_as_famosas(servidas, b.vereditos, _com_reserva(b.limit))
    passo(b.funil, "O2", antes_da_promocao, servidas, motivo="nao_famosa")
    famosas_servidas = _quantas_famosas(servidas[:b.limit], b.vereditos)
    if famosas_servidas < b.limit and not b.youtube_down:
        decisao = await quem_completa.quem_completa(
            famosas=famosas_servidas, vagas=b.limit,
            pode_gastar=pode_buscar_mais,
        )
        if decisao is quem_completa.Decisao.COLHEITA:
            await _schedule_harvest(
                b.harvest_channels, quantos=_HARVESTS_DA_LACUNA
            )
        if completar_do_indice:
            # O ÍNDICE COMPLETA A FILA CURTA, e é GRÁTIS: `by_artist` é uma
            # query do DynamoDB e `tag_top_artists` é Last.fm cacheado 7 dias.
            servidas = await _completa_do_indice(
                b, servidas, seed=seed, seeds=seeds_do_indice or [],
                genre=genre_do_indice, limit=b.limit,
            )
    if len(servidas) >= b.limit:
        # ⚠️ CORTA NA SAÍDA. A reserva serviu à promoção por fama lá acima e
        # não pode escapar para o cliente: `queue_builder` corta em `limit`,
        # mas o endpoint do refil NÃO — ele devolveria as 40.
        return servidas[:b.limit]

    if (
        pode_buscar_mais
        and not b.youtube_down
        and b.seeds
    ):
        antes_da_busca = len(servidas)
        try:
            await _from_fanout(b, b.lang, interactive=False)
        except Exception as exc:  # noqa: BLE001 - uma fila curta e melhor que nenhuma
            log.info("radio_busca_extra_falhou", error=type(exc).__name__)
        novas = [e for e in b.pool if e.id not in {x.id for x in servidas}]
        if novas:
            juntas = servidas + novas
            servidas = (
                await ordena_a_fila(b, juntas, limit=b.limit, anchor=b.anchor)
            )[:b.limit]
        log.info(
            "radio_busca_extra",
            seed=(seed or "")[:40], antes=antes_da_busca, depois=len(servidas),
        )
        if len(servidas) >= b.limit:
            return servidas[:b.limit]   # ver o corte acima: a reserva não sai

    repetidas = _completa_repetindo(
        disponiveis=servidas,
        ouvidas_recentes=ouvidas_ordenadas,
        todas=guardadas or b.pool,
        limit=b.limit,
    )
    passo(b.funil, "B5", servidas, repetidas,
          reposto=("repeticao", max(0, len(repetidas) - len(servidas))))
    return repetidas
