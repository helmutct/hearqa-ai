"""Em que ORDEM as músicas tocam — e quais das candidatas chegam à fila."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from typing import TYPE_CHECKING

from hearqa_ai.home.discovery import (
    classify,
    fame,
    identity,
    policy,
    song_store,
    station_pool,
)
from hearqa_ai.home.discovery.search import is_low_quality_track
from hearqa_ai.home.discovery.source import Yield
from hearqa_ai.home.fila import _com_reserva, _so_as_famosas, _spaced
from hearqa_ai.home.providers.lastfm import (
    TOP_TRACKS_FETCH_LIMIT,
    artist_top_tracks,
    track_listeners,
)
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.home.taste import artist_of
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import recording_judge, track_quality

if TYPE_CHECKING:
    # ⚠️ SÓ PARA O VERIFICADOR DE TIPOS. Um import de verdade inverteria as
    # camadas e criaria o ciclo — `tests/home/test_o_substrato_nao_volta.py`
    # prende isso, e a mutação prova que ele morde.
    from hearqa_ai.home.radio import _Batch

log = get_logger(__name__)


def _rng_da_ordenacao() -> random.Random | None:
    """O acaso que decide DENTRO da banda de qualidade."""
    return None
async def _ranked(
    pool: list[MediaEnvelope],
    limit: int,
    *,
    fame_rank: dict[str, int] | None = None,
    fame_tables: dict[str, dict[str, int]] | None = None,
    anchor: str = "",
    prejudged: set[str] | None = None,
    judged_ids: set[str] | None = None,
) -> tuple[list[MediaEnvelope], dict[str, float], set[str]]:
    """Score the pool, ask the model about the best of it, then band it."""
    if not pool:
        return pool, {}, set()

    ranks = fame_rank or {}
    anchor_key = identity.artist_key(anchor or "")

    audiencia = fame_tables or {}

    def _ouvintes(env: MediaEnvelope) -> int | None:
        chave = fame.chave_de(env)
        return audiencia.get(chave.sk) if chave else None

    vereditos = await fame.vereditos_do_banco(pool)

    scores: dict[str, float] = {}
    for index, env in enumerate(pool):
        base = track_quality.combine(
            position=track_quality.position_score(index, len(pool)),
            fame=track_quality.fama_da_musica(_ouvintes(env)),
        )
        chave = fame.chave_de(env)
        v = vereditos.get(chave.sk) if chave else None
        if v == "famosa":
            base += fame._PESO_DO_VEREDITO
        elif v == "funda":
            base -= fame._PESO_DO_VEREDITO
        scores[env.id] = base

    if prejudged is not None:
        shortlist = pool
        known_ids = judged_ids or set()
        unseen = [e for e in pool if e.id not in prejudged and e.id not in known_ids]
        if unseen:
            new_rejects, _answered = await station_pool._judge(unseen)
            prejudged = prejudged | new_rejects
        flagged = {i for i, e in enumerate(pool) if e.id in prejudged}
    else:
        shortlist = pool
        try:
            flagged = await recording_judge.not_the_record_indexes(
                # See `recording_judge.label`: a bare `- Topic` title is
                # unjudgeable without the artist.
                [recording_judge.label(e.title or "", e.subtitle) for e in shortlist]
            )
        except Exception as exc:  # ranking is a bonus — never the batch
            log.info("radio_judge_unavailable", error=type(exc).__name__, detail=str(exc)[:120])
            flagged = set()

    demoted: set[str] = set()
    for i in flagged:
        if 0 <= i < len(shortlist):
            env = shortlist[i]
            demoted.add(env.id)
            index = pool.index(env)
            scores[env.id] = track_quality.combine(
                position=track_quality.position_score(index, len(pool)),
                fame=track_quality.fama_da_musica(_ouvintes(env)),
                is_the_record=False,
            )

    rebaixadas = [
        (shortlist[i].title or "")[:50]
        for i in sorted(flagged)[:5]
        if 0 <= i < len(shortlist)
    ]
    log.info(
        "radio_ranked", pool=len(pool), judged=len(shortlist),
        demoted=len(flagged),
        **({"rebaixadas": rebaixadas} if rebaixadas else {}),
    )
    # Banded HERE so the pool handed to `_spaced` already leads with quality,
    # and the scores go WITH it: the rotation needs them to choose which track
    # represents each artist, or it discards the ranking it was just given.
    return track_quality.banded(pool, score_of=lambda e: scores[e.id]), scores, demoted
def _quantas_famosas(
    servidas: list[MediaEnvelope], vereditos: dict[str, str | None] | None
) -> int:
    """Quantas destas o banco SABE que são famosas."""
    if not vereditos:
        return 0
    return sum(
        1 for e in servidas
        if (k := fame.chave_de(e)) and vereditos.get(k.sk) == "famosa"
    )
def _banda_da_fama(
    vereditos: dict[str, str | None] | None,
    score_of,
    rank: dict[str, int] | None = None,
    audiencia: dict[str, int] | None = None,
):
    """A banda que `_spaced` ordena: o VEREDITO manda, o score desempata."""
    _BANDAS = 5

    def _tier(env: MediaEnvelope) -> int:
        if not vereditos:
            return 1
        chave = fame.chave_de(env)
        v = vereditos.get(chave.sk) if chave else None
        return 2 if v == "famosa" else 0 if v == "funda" else 1

    def _degrau_do_rank(env: MediaEnvelope) -> int:
        """Quão perto do topo do PRÓPRIO artista, em três degraus."""
        if not rank:
            return 1
        chave = fame.chave_de(env)
        r = rank.get(chave.sk) if chave else None
        if r is None:
            return 1
        if r == track_quality.MISSING_FROM_TABLE:
            return 0
        return 2 if r <= _RANK_QUE_O_MUNDO_CANTA else 1

    def _degrau_da_evidencia(env: MediaEnvelope) -> int:
        """O provedor mediu ZERO ouvinte para esta faixa?"""
        if not audiencia:
            return 1
        chave = fame.chave_de(env)
        o = audiencia.get(chave.sk) if chave else None
        if o is None:
            return 1
        return 0 if int(o) <= 0 else 1

    def _banda(env: MediaEnvelope) -> float:
        return float(
            _tier(env) * _DEGRAUS_DO_RANK * _DEGRAUS_DA_EVIDENCIA * _BANDAS
            + _degrau_do_rank(env) * _DEGRAUS_DA_EVIDENCIA * _BANDAS
            + _degrau_da_evidencia(env) * _BANDAS
            + track_quality.band_of(score_of(env))
        )

    return _banda
async def ordena_a_fila(
    b: "_Batch",
    candidatas: list[MediaEnvelope],
    *,
    limit: int,
    anchor: str,
) -> list[MediaEnvelope]:
    """Uma lista de candidatas vira uma ESTAÇÃO: uma vaga por música, os três sinais de fama, e o rodízio por artista."""
    tabelas = await fame.cached_fame_tables(candidatas)
    # ⚠️ O NOME QUE O MODELO JÁ RESOLVEU, e que a fila não lia. Ver
    # `fame.nomes_do_catalogo`: uma leitura do índice, zero chamadas ao modelo.
    # É o que faz cinco gravações com quatro "artistas" diferentes contarem
    # como UMA canção — `scripts/relatorio.py` já lia este campo, e é por isso
    # que o relatório VIA a repetição que a fila não via.
    nomes = await fame.nomes_do_catalogo(candidatas)
    candidatas = _uma_vaga_por_musica(candidatas, tabelas, limit, nomes=nomes)
    # ⚠️ O TETO POR ARTISTA TAMBÉM AQUI — QUINTA OCORRÊNCIA DA MESMA ARMADILHA.
    # `_do_pool_guardado` aplica `_cap_por_artista`; este caminho não aplicava
    # nada, e `_spaced` só ESPAÇA (rodízio), nunca limita: esgotados os outros
    # artistas, a rotação volta ao mesmo e preenche o resto com ele.
    #
    # MEDIDO em forró: das 23 faixas famosas do pool, **6 são de um artista
    # só** (um DVD ao vivo), e a fila servida abriu com 6 dele nas 8 primeiras
    # vagas. Com o teto que JÁ EXISTE a mesma cena dá 21 famosas de 14
    # artistas, no máximo 4 por artista.
    #
    # ⚠️ NENHUM NÚMERO NOVO: `b.per_artist_cap` é calculado em
    # `build_radio_batch` como `limit // 6` (4 para 20 vagas) e já governa o
    # caminho do pool. Aqui ele só passa a ser aplicado onde não era.
    if not anchor and b.per_artist_cap:
        candidatas = station_pool._cap_por_artista(candidatas, b.per_artist_cap)
    vereditos, rank, audiencia = await fame.sinais_da_fama(candidatas)
    # ⚠️ O VEREDITO TAMBÉM AQUI. O índice é 86% faixa funda — sem ele este
    # degrau reintroduz exatamente o material que a seleção acabou de evitar.
    fama = fame.fame_score_of(
        audiencia, anchor,
        fame.ordem_da_cena(b.seeds, genre=b.genre),
        vereditos=vereditos,
        rank=rank,
    )
    return _spaced(
        candidatas, _com_reserva(limit), [], anchor=anchor,
        score_of=_banda_da_fama(
            vereditos, fama, rank=rank, audiencia=audiencia,
        ),
        rng=_rng_da_ordenacao(),
    )
_LARGURA_DO_SORTEIO = 1.5
def _quem_toca_hoje(
    lote: list[MediaEnvelope],
    limit: int,
    rng: random.Random | None = None,
    score_of=None,
    *,
    quantos: int | None = None,
) -> list[MediaEnvelope]:
    """Sorteia QUEM concorre às vagas. A ordenação depois decide a ordem."""
    sorteador = rng or random
    if quantos is None:
        quantos = max(limit, int(limit * _LARGURA_DO_SORTEIO))
    quantos = max(limit, quantos)
    if len(lote) <= quantos:
        return lote

    por_artista: dict[str, MediaEnvelope] = {}
    for env in lote:
        chave = identity.artist_key(artist_of(env)) or env.id
        por_artista.setdefault(chave, env)
    representantes = (
        list(por_artista.values())
        if len(por_artista) <= quantos // 2
        else []
    )

    evidencia: list[MediaEnvelope] = []
    if score_of is not None:
        bandas_topo = {e.id: track_quality.band_of(score_of(e)) for e in lote}
        topo = max(bandas_topo.values())
        candidata = [e for e in lote if bandas_topo[e.id] == topo]
        # Protege enquanto ainda houver mais candidatos fora dela do que vagas
        # a preencher — ou seja, enquanto o acaso ainda tiver o que escolher.
        if len(lote) - len(candidata) > quantos - len(candidata) > 0:
            evidencia = candidata
            vistos = {e.id for e in evidencia}
            representantes = [e for e in representantes if e.id not in vistos]

    # Mais artistas que vagas: sortear entre os REPRESENTANTES é a escolha mais
    # variada que esta largura permite.
    if len(evidencia) + len(representantes) >= quantos:
        return evidencia + sorteador.sample(
            representantes, quantos - len(evidencia)
        )

    # 2. O RESTO DAS VAGAS, sorteado entre o que sobrou.
    garantidos = evidencia + representantes
    ja_dentro = {e.id for e in garantidos}
    candidatos = [e for e in lote if e.id not in ja_dentro]
    vagas = min(quantos - len(garantidos), len(candidatos))
    if vagas <= 0:
        return garantidos

    return garantidos + sorteador.sample(candidatos, vagas)
def _completa_repetindo(
    *,
    disponiveis: list,
    ouvidas_recentes: list[str],
    todas: list,
    limit: int,
) -> list:
    """Completa a fila repetindo o MAIS ANTIGO — SÓ ABAIXO DO PISO.

    ⚠️ ESTA DOCSTRING DIZIA "em vez de entregar fila curta", e era a regra
    antiga em voz alta. O fundador inverteu os dois lados em 2026-11-22:

        "em casos dificeis podemos retornar menos de 20 musicas (...) mas o que
         trazer precisa ser famoso e sem repeticao"
        "piso de 8 com trazer o que tem até 20"

    E a proibição de repetir sempre foi a mais dura das duas: *"em 20 resultados
    (uma única playlist) repetição não pode acontecer"*. Com `PISO_SERVIVEL`
    faixas na mão, repetir para chegar a `limit` troca a regra inegociável pela
    negociável — então este degrau para.

    Abaixo do piso ele continua: uma fila de 3 é curta demais para ouvir, e aí
    repetir o mais antigo é melhor que entregar quase nada. O que ele nunca faz
    é repetir para enfeitar uma fila que já dá para ouvir.
    """
    escolhidas = list(disponiveis[:limit])
    if len(escolhidas) >= limit:
        return escolhidas
    if len(escolhidas) >= policy.PISO_SERVIVEL:
        return escolhidas

    def _chave(env) -> str:
        return str(getattr(env, "id", "") or "") or f"obj:{id(env)}"

    ja = {_chave(e) for e in escolhidas}
    por_id = {}
    for e in todas:
        chave = getattr(e, "id", None) or e
        por_id.setdefault(chave, e)

    for chave in ouvidas_recentes:
        if len(escolhidas) >= limit:
            break
        env = por_id.get(chave)
        if env is None or _chave(env) in ja:
            continue
        escolhidas.append(env)
        ja.add(_chave(env))

    for env in por_id.values():
        if len(escolhidas) >= limit:
            break
        if _chave(env) in ja:
            continue
        escolhidas.append(env)
        ja.add(_chave(env))
    return escolhidas
_VERSOES_POR_MUSICA = 2
def _uma_vaga_por_musica(
    pool: list[MediaEnvelope],
    fame_tables: dict[str, dict[str, int]],
    limit: int,
    nomes: dict[str, str] | None = None,
) -> list[MediaEnvelope]:
    """O lote sem a mesma música repetida em embalagens diferentes.

    `nomes` é `{sk: nomeMusica}` do índice — a resposta que o modelo já deu,
    lida de graça. Ver `fame.nomes_do_catalogo`. Ausente, a função decide como
    antes, pelo vocabulário das tabelas.
    """
    if not pool or not (fame_tables or nomes):
        return pool

    canonico = identity.nomes_canonicos(fame_tables)
    # ⚠️ O VOCABULÁRIO É DO POOL, não do artista creditado — e isto é o
    # conserto. A linha abaixo pedia a canção só à tabela de quem está
    # creditado; um CANAL não tem tabela, então o título inteiro virava a
    # "canção" e nunca colidia com a gravação de verdade.
    #
    # MEDIDO nos pools vivos — gravações em que o dedupe não reconhecia a
    # canção, e por isso nunca contavam como repetição:
    #
    #     forró          10 de 39     classic rock   11 de 33
    #     fado           10 de 19     maracatu        1 de  5
    #
    # e eram exatamente as que o fundador vê repetidas: `Luiz Poderoso Chefão ·
    # Xote da Alegria`, `IZA & Falamansa · Xote da Alegria`, `AXS TV · Dream
    # On`. Com o vocabulário do pool, o crivo de código resolve 19 das 35 órfãs
    # dos cinco pools, a custo zero — as outras 16 são canções realmente
    # diferentes, que nenhum teto deveria cortar.
    #
    # ⚠️ É IDENTIDADE, e por isso é do código: "este título contém esta
    # canção?" é substring, a pergunta que `clean_title` já responde em 2.400
    # entradas sem fusão falsa. A pergunta de SIGNIFICADO — se duas grafias são
    # a mesma composição — continua sendo do modelo, em
    # `shared/mesma_musica.py`, e nenhuma regra de texto entra na frente dele.
    cancoes_do_pool = {t for tab in fame_tables.values() for t in tab}

    def _cancao_de(env: MediaEnvelope) -> tuple[str, str]:
        """(a canção que este upload contém, o artista a quem ela pertence).

        ⚠️ UMA FUNÇÃO, DOIS LEITORES. O laço e a reposição precisam da MESMA
        resposta: enquanto cada um tinha a sua, o laço reconhecia a canção pelo
        vocabulário do pool e a reposição não, e a gravação cortada voltava. É
        a armadilha da IRMÃ, que já custou três reversões a este arquivo —
        duas respostas para a mesma pergunta.
        """
        display = artist_of(env)
        chave = identity.artist_key(display)
        bruto = identity.clean_title(env.title or "", artist=display)
        # ⚠️ O ÍNDICE PRIMEIRO, e de graça. `nomeMusica` é o que o modelo
        # respondeu e o catálogo confirmou, gravado na ESCRITA; `artist_of` é
        # um palpite do título, e nas gravações de canal ele devolve a CANÇÃO
        # como se fosse o artista. Quando o índice sabe, ele vence.
        do_indice = (nomes or {}).get(fame.chave_de(env).sk, "")
        if do_indice:
            return identity.clean_title(do_indice, artist=display), (
                canonico.get(chave, chave)
            )
        tabela = fame_tables.get(chave) or {}
        if not tabela:
            dono = _dono_da_gravacao(display, bruto, fame_tables)
            if dono:
                chave = dono
                tabela = fame_tables.get(dono) or {}
        cancao = (
            _musica_do_titulo(bruto, set(tabela))
            or _musica_do_titulo(bruto, cancoes_do_pool)
            or bruto
        )
        return cancao, canonico.get(chave, chave)

    mantidos: list[MediaEnvelope] = []
    por_artista: dict[str, list[str]] = {}
    # Quantas gravacoes de cada musica ja entraram — ver `_VERSOES_POR_MUSICA`.
    versoes: dict[str, int] = {}
    for env in pool:
        # A MÚSICA que este upload contém, e não o título que ele mostra.
        titulo, chave_artista = _cancao_de(env)
        vistos = por_artista.setdefault(chave_artista, [])
        if titulo and titulo in vistos:
            continue
        # REPERTORIO TEM TETO. O mesmo interprete nunca repete (acima); dois
        # interpretes sao repertorio; o terceiro e repeticao para quem ouve.
        if titulo and versoes.get(titulo, 0) >= _VERSOES_POR_MUSICA:
            continue
        if titulo:
            vistos.append(titulo)
            versoes[titulo] = versoes.get(titulo, 0) + 1
        mantidos.append(env)

    # ⚠️ A REPOSIÇÃO DEVOLVIA O QUE O TETO ACABOU DE CORTAR. `sobra` era só
    # ORDENADA por `_quantas_ja`, nunca filtrada: já ter 2 gravações da mesma
    # canção punha a terceira no FIM da fila de reposição, e não fora dela.
    # Com a fila curta — que é o caso sempre que o teto corta — o fim da fila
    # é alcançado, e a canção volta.
    #
    # MEDIDO antes deste conserto, na fila servida:
    #     classic rock   4 canções ocupando 11 das 21 vagas
    #     forró          3 canções ocupando  7 das 21 vagas
    #
    # Agora a reposição PULA quem já bateu o teto, e para no piso: abaixo de
    # `PISO_SERVIVEL` a fila ainda degrada (é o que impede fila de 2), daí para
    # cima entrega curta em vez de repetir. É a regra do fundador — *"piso de 8
    # a 20 famosas sem repetição"* — aplicada ao degrau que repete.
    if len(mantidos) < limit:
        faltam = limit - len(mantidos)
        ja = {id(e) for e in mantidos}
        def _quantas_ja(env: MediaEnvelope) -> int:
            return versoes.get(_cancao_de(env)[0], 0)

        sobra = sorted(
            (e for e in pool if id(e) not in ja), key=_quantas_ja
        )
        if len(mantidos) >= policy.PISO_SERVIVEL:
            # Acima do piso, nenhuma gravação de canção já no teto volta.
            sobra = [e for e in sobra if _quantas_ja(e) < _VERSOES_POR_MUSICA]
        repostas = sobra[:faltam]
        if not repostas:
            return mantidos
        # Preserva a ordem do pool: uma reposta não pode saltar à frente do que
        # a dobra escolheu manter.
        ordem = {id(e): i for i, e in enumerate(pool)}
        return sorted(mantidos + repostas, key=lambda e: ordem.get(id(e), 0))
    if len(mantidos) < len(pool):
        log.info(
            "radio_embalagens_dobradas",
            antes=len(pool), depois=len(mantidos),
        )
    return mantidos
_musica_do_titulo = identity.musica_do_titulo
_dono_da_gravacao = identity.dono_da_gravacao
_RANK_QUE_O_MUNDO_CANTA = 1
_DEGRAUS_DO_RANK = 3
_DEGRAUS_DA_EVIDENCIA = 2
async def _das_famosas_do_banco(b: "_Batch", nomes: list[str], faltam: int) -> "Yield":
    """As músicas que a flag já marcou como famosas, prontas para tocar."""
    from hearqa_ai.home.discovery.search import envelope_from_stored_song

    try:
        # UMA leitura: a linha que tem o vídeo é a que tem o veredito.
        linhas = await song_store.famosas_de(nomes, ainda_vale=fame.ainda_vale)
    except Exception as exc:  # noqa: BLE001 - a cadeia segue no catálogo geral
        log.info("radio_famosas_do_banco_falhou", error=type(exc).__name__)
        return Yield(fonte="famosas")

    fora: list[MediaEnvelope] = []
    for linha in linhas:
        for c in (linha.get("candidates") or [])[:1]:
            try:
                fora.append(envelope_from_stored_song(c))
            except Exception:  # noqa: BLE001 - uma linha torta nao afunda a fila
                continue
    log.info(
        "radio_famosas_do_banco",
        pedidas=faltam, conhecidas=len(linhas), tocaveis=len(fora),
    )
    # ⚠️ `prevetted`: uma linha do índice já carrega o veredicto do juiz, e a
    # flag de fama é um julgamento a MAIS sobre ela — não um substituto.
    return Yield(fonte="famosas", tracks=fora)
async def _drop_unheard(
    pool: list[MediaEnvelope], seed: str | None
) -> list[MediaEnvelope]:
    """Tira do lote as faixas que NINGUÉM escuta. Zero unidades do YouTube."""
    if not pool:
        return pool
    try:
        audiencia = await asyncio.gather(*[
            track_listeners(
                artist_of(e), identity.clean_title(e.title or "", artist=artist_of(e))
            )
            for e in pool
        ], return_exceptions=True)
    except Exception as exc:  # noqa: BLE001
        log.info("radio_listener_filter_skipped", error=type(exc).__name__)
        return pool

    mudos: set[str] = set()
    for e, n in zip(pool, audiencia, strict=True):
        if not (isinstance(n, int) and n == 0):
            continue
        a = artist_of(e)
        try:
            tabela = await artist_top_tracks(a, limit=TOP_TRACKS_FETCH_LIMIT)
        except Exception:  # noqa: BLE001
            continue
        if not tabela:
            continue  # artista desconhecido: o silêncio é do sinal
        k = identity.clean_title(e.title or "", artist=a)
        if k and not identity.musica_do_titulo(
            k, {identity.clean_title(t, artist=a) for t in tabela}
        ):
            mudos.add(e.id)

    if not mudos:
        return pool
    ficam = [e for e in pool if e.id not in mudos]
    if not ficam:
        # Se TODAS têm zero, o sinal não está dizendo nada útil sobre este
        # artista — devolver vazio seria pior que devolver o que se tem.
        return pool
    log.info(
        "radio_dropped_unheard",
        seed=(seed or "")[:40], dropped=len(mudos), kept=len(ficam),
    )
    return ficam
