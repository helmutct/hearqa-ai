"""Esta MÚSICA é reconhecida?"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from hearqa_ai.home.discovery import identity, song_key, song_store, station_pool
from hearqa_ai.home.discovery.song_key import SongKey
from hearqa_ai.home.providers.lastfm import (
    TOP_TRACKS_FETCH_LIMIT,
    artist_top_tracks,
    audiencia_de,
    nome_da_musica,
    em_quantas_cenas,
)
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import track_quality

log = get_logger(__name__)

ARTIST_CAP = station_pool._MAX_POOL


def nomes_de(pool: list[MediaEnvelope]) -> dict[str, str]:
    """`{artist_key: nome de exibição}` para este lote."""
    names: dict[str, str] = {}
    for env in pool:
        display = identity.artist_of(env)
        key = identity.artist_key(display)
        if key and key not in names:
            names[key] = display
        if len(names) >= ARTIST_CAP:
            break
    return names


async def tables_for(pool: list[MediaEnvelope]) -> dict[str, dict[str, int]]:
    """`{artist_key: {título_limpo: rank}}` para os artistas deste lote."""
    names = nomes_de(pool)

    async def _table(display: str) -> list[str]:
        try:
            return await artist_top_tracks(display, limit=TOP_TRACKS_FETCH_LIMIT)
        except Exception:  # noqa: BLE001 - uma dica nunca pode quebrar a estação
            return []

    keys = list(names)
    results = await asyncio.gather(
        *(_table(names[k]) for k in keys), return_exceptions=True
    )
    out: dict[str, dict[str, int]] = {}
    for key, titles in zip(keys, results, strict=True):
        if isinstance(titles, BaseException) or not titles:
            continue
        tabela: dict[str, int] = {}
        for i, t in enumerate(titles):
            tabela.setdefault(identity.clean_title(t, artist=names[key]), i)
        out[key] = _sem_grafias_repetidas(tabela)

    return out


def _sem_grafias_repetidas(tabela: dict[str, int]) -> dict[str, int]:
    """A mesma tabela, com as grafias duplicadas de um hit colapsadas em uma."""
    if len(tabela) < 2:
        return tabela
    ordenados = sorted(tabela, key=lambda t: tabela[t])
    vistos: set[str] = set()
    descartar: set[str] = set()
    for titulo in ordenados:
        if identity._hit_ignorando_palavras_curtas(titulo, vistos):
            # Já existe uma grafia melhor ranqueada desta mesma música.
            descartar.add(titulo)
            continue
        vistos.add(titulo)
    if not descartar:
        return tabela
    log.info(
        "fame_grafias_colapsadas", antes=len(tabela), depois=len(tabela) - len(descartar)
    )
    return {t: r for t, r in tabela.items() if t not in descartar}


_PAR_CANDIDATO = 0.5


def _sobreposicao(a: str, b: str) -> float:
    """Jaccard entre as palavras de dois títulos."""
    A, B = set(a.split()), set(b.split())
    return len(A & B) / max(len(A | B), 1)


async def sem_variantes(tabela: dict[str, int]) -> dict[str, int]:
    """A mesma tabela, com as grafias duplicadas de um hit colapsadas em uma."""
    if len(tabela) < 2:
        return tabela

    from hearqa_ai.shared.mesma_musica import mesma_composicao

    ordenados = sorted(tabela, key=lambda t: tabela[t])
    descartar: set[str] = set()
    for i, menor in enumerate(ordenados):
        if menor in descartar:
            continue
        for maior in ordenados[i + 1:]:
            if maior in descartar:
                continue
            if _sobreposicao(menor, maior) < _PAR_CANDIDATO:
                continue
            try:
                if await mesma_composicao(menor, maior):
                    descartar.add(maior)
            except Exception as exc:  # noqa: BLE001 - ver o docstring
                log.warning("fame_variantes_failed", error=str(exc)[:120])
                return tabela
    if not descartar:
        return tabela
    log.info("fame_variantes_colapsadas", antes=len(tabela), depois=len(tabela) - len(descartar))
    return {t: r for t, r in tabela.items() if t not in descartar}




async def _pelo_reconhecimento(
    musicas: list[tuple[str, str]],
) -> dict[int, bool]:
    """`{índice: reconhecida}` — só para as que o juiz soube responder."""
    if not musicas:
        return {}
    try:
        from hearqa_ai.shared import reconhecimento

        vistas, respondeu = await reconhecimento.julga_todas_ou_queda(musicas)
    except Exception as exc:  # noqa: BLE001 - o juiz falha, o veredito não
        log.info("fame_reconhecimento_indisponivel", erro=type(exc).__name__)
        return {}
    if not respondeu:
        log.info("fame_reconhecimento_indisponivel", erro="lote_mudo")
        return {}
    return {i: (i in vistas) for i in range(len(musicas))}


#: ⚠️ SOBE QUANDO A PERGUNTA MUDA, e é o que impede um veredito respondido por
#: uma pergunta antiga de valer para sempre. Um veredito com `regua` diferente
#: lê como "nunca perguntei" — rebaixa, nunca apaga.
#:
#: 7: a pergunta de fama passou a ser sobre HOJE. O prompt antigo aprovava
#: sucesso de rádio que ninguém mais toca (medido em 4 faixas de `anos 80`,
#: recusadas pelo fundador) e apagava `Allah Hoo` e `Funiculì Funiculà` em 3
#: de 5 rodadas. Ver `decisoes-medidas §4.44` e `shared/reconhecimento.py`.
VERSAO_DA_REGUA = 7

#: Quanto tempo um veredito vale. Sete dias é o TTL do próprio cache do
#: Last.fm — além disso a resposta seria mais velha que a fonte dela.
VALIDADE_S = 7 * 86400


def chave_de(env: Any) -> SongKey:
    """A chave desta faixa — a MESMA identidade que o índice usa."""
    artista = identity.artist_of(env)
    titulo = getattr(env, "title", "") or ""
    return song_key.parts(artista, identity.clean_title(titulo, artist=artista))


def ainda_vale(fatos: dict[str, Any]) -> bool:
    """Este veredito guardado ainda responde?"""
    if not fatos or not fatos.get("julgadaEm"):
        return False
    if int(fatos.get("regua") or 0) != VERSAO_DA_REGUA:
        return False
    julgada = int(fatos.get("julgadaEm") or 0)
    return bool(julgada) and (time.time() - julgada) < VALIDADE_S


async def _como_o_catalogo_chama(
    pool: list[Any],
) -> list[tuple[str, str]]:
    """`[(artista, título)]` como um catálogo de música os escreve."""
    from hearqa_ai.shared.nome_real import nomes_reais

    nossos = [
        (identity.artist_of(e),
         nome_da_musica(getattr(e, "title", "") or "", identity.artist_of(e)))
        for e in pool
    ]
    try:
        propostos = await nomes_reais(
            [(identity.artist_of(e), getattr(e, "title", "") or "")
             for e in pool]
        )
    except Exception:  # noqa: BLE001 - sem modelo, o nome de sempre vale
        return nossos

    #: Só o que o modelo mudou vai à confirmação — perguntar pelo resto seria
    #: pagar duas vezes pela mesma resposta.
    candidatos = [
        (i, (p.artist, p.title))
        for i, p in enumerate(propostos)
        if p is not None and p.is_song and (p.artist, p.title) != nossos[i]
    ]
    if not candidatos:
        return nossos
    medidos = await audiencia_de([c for _i, c in candidatos])
    nossos_medidos = await audiencia_de([nossos[i] for i, _c in candidatos])

    def _ouvintes(tabela, par: tuple[str, str]) -> int:
        a, t = par
        chave = (identity.artist_key(a), identity.clean_title(t, artist=a))
        return (tabela.get(chave) or (0, 0))[0] or 0

    trocados = 0
    for i, proposto in candidatos:
        if _ouvintes(medidos, proposto) > _ouvintes(nossos_medidos, nossos[i]):
            nossos[i] = proposto
            trocados += 1
    log.info(
        "fame_nome_real", pedidos=len(pool),
        propostos=len(candidatos), trocados=trocados,
    )
    return nossos


async def _rank_pelo_dono(
    casos: list[tuple[SongKey, Any, Any]],
    guardado: dict[str, dict[str, Any]],
) -> list[tuple[SongKey, Any, int]]:
    """Para as faixas com `rank = -1`: o rank na tabela de quem GRAVOU.

    PROPOR E VERIFICAR, e os dois passos são necessários:

      propor      o modelo escolhe de uma LISTA FECHADA — os artistas que o
                  próprio pool já tem. Não pode inventar nome de outra cena.
      verificar   o rank é procurado na tabela do artista PROPOSTO. Um palpite
                  errado não tem a música na tabela dele, então não há rank e
                  nada é gravado.

    Medido nas 3 cenas: 19 contradições, 5 recuperadas, 14 abstenções e **zero
    escritas erradas** — os dois erros do modelo (`Amália Rodrigues` para "O
    pastor" e para "Fado Hilário") foram pegos pela verificação.

    ⚠️ A lista fechada usa `nomeArtista` do índice, que é o nome do catálogo
    que o modelo já resolveu e a audiência confirmou (§4.28). Sem ele, o nome
    lido do upload serve — é o que já havia.
    """
    from hearqa_ai.shared.dono_da_gravacao import donos_de

    nomes: list[str] = []
    for linha in guardado.values():
        n = str((linha or {}).get("nomeArtista") or "").strip()
        if n and n not in nomes:
            nomes.append(n)
    for _k, _v, env in casos:
        n = identity.artist_of(env)
        if n and n not in nomes:
            nomes.append(n)
    if not nomes:
        return []

    titulos = [getattr(env, "title", "") or "" for _k, _v, env in casos]
    try:
        donos = await donos_de(titulos, nomes)
    except Exception as exc:  # sem dono, o rank fica como está
        log.info("fame_dono_indisponivel", erro=type(exc).__name__)
        return []
    if not donos:
        return []

    fora: list[tuple[SongKey, Any, int]] = []
    for i, (k, veredito, env) in enumerate(casos):
        dono = donos.get(i)
        if not dono:
            continue
        try:
            hits = await artist_top_tracks(dono, limit=TOP_TRACKS_FETCH_LIMIT)
        except Exception:  # uma tabela ausente não custa as outras
            continue
        if not hits:
            continue
        tabela = {
            identity.clean_title(h, artist=dono): j for j, h in enumerate(hits)
        }
        titulo = identity.clean_title(
            getattr(env, "title", "") or "", artist=dono
        )
        cancao = identity.musica_do_titulo(titulo, set(tabela))
        if cancao is None:
            continue  # o proposto não tem esta música: abstém, não grava
        fora.append((k, veredito, int(tabela[cancao])))
    log.info(
        "fame_rank_pelo_dono",
        contraditas=len(casos), recuperadas=len(fora),
    )
    return fora


async def grava_o_rank_que_falta(
    pool: list[Any],
    chaves: dict[int, SongKey],
    guardado: dict[str, dict[str, Any]],
    tabelas: dict[str, dict[str, int]],
) -> int:
    """Grava `rankNoArtista` nas linhas que já têm veredito e ainda não o têm.

    ⚠️ E CONSERTA O `rank = -1` DE QUEM FOI CREDITADO ERRADO. `-1` significa
    "o artista tem tabela e esta gravação não está nela", e medido nos pools
    vivos é a razão de 6 de 6 das faixas que o classic rock não conta como
    famosa — "Sultans of Swing" creditada ao canal `TopPop`, "Canoas do Tejo"
    a `treboratk`. A música É famosa; o rank estava sendo procurado na tabela
    de quem o upload credita. Ver `shared/dono_da_gravacao.py`.
    """
    pendentes: list[tuple[SongKey, Any, int]] = []
    sem_rank: list[tuple[SongKey, Any, Any]] = []
    for env in pool:
        k = chaves.get(id(env))
        if not k:
            continue
        linha = guardado.get(k.sk) or {}
        if not linha:
            continue
        atual = linha.get("rankNoArtista")
        if atual is not None:
            # Já tem rank. Só o `-1` pede uma segunda pergunta: ele significa
            # "não achei a música na tabela DESTE artista", e o artista pode
            # ser o errado.
            if int(atual) == track_quality.MISSING_FROM_TABLE:
                sem_rank.append((k, linha.get("verdict"), env))
            continue
        artista = identity.artist_of(env)
        r = _rank_na_tabela(
            tabelas,
            identity.artist_key(artista),
            identity.clean_title(getattr(env, "title", "") or "", artist=artista),
        )
        if r is None:
            continue
        pendentes.append((k, linha.get("verdict"), r))

    if sem_rank:
        pendentes += await _rank_pelo_dono(sem_rank, guardado)
    if not pendentes:
        return 0
    escritas = 0
    for k, veredito, r in pendentes:
        try:
            await song_store.julga(
                k, veredito, rank_no_artista=r, carimba=False,
            )
            escritas += 1
        except Exception:  # uma linha ruim não derruba a fila
            continue
    log.info("fame_rank_gravado", pedidos=len(pool), escritas=escritas)
    return escritas


def _rank_na_tabela(
    tabelas: dict[str, dict[str, int]] | None,
    chave_do_artista: str,
    musica: str,
) -> int | None:
    """A posição desta música no catálogo do PRÓPRIO artista."""
    if not tabelas:
        return None
    tabela = tabelas.get(chave_do_artista or "")
    if not tabela:
        return None
    achada = identity.musica_do_titulo(musica, set(tabela))
    if achada is None:
        return track_quality.MISSING_FROM_TABLE
    return int(tabela.get(achada, track_quality.MISSING_FROM_TABLE))


async def vereditos_de(
    pool: list[Any], *, julgar_faltantes: bool = True, cena: str = "",
    tabelas: dict[str, dict[str, int]] | None = None,
) -> dict[str, Verdict]:
    """`{sk: veredito}` para um lote — O BANCO PRIMEIRO, o provedor só no que falta."""
    if not pool:
        return {}
    chaves = {id(e): chave_de(e) for e in pool}
    validas = [k for k in chaves.values() if k]
    guardado = await song_store.fatos_de(validas)

    out: dict[str, Verdict] = {}
    faltam: list[Any] = []
    for env in pool:
        k = chaves[id(env)]
        if not k:
            continue
        fatos = guardado.get(k.sk) or {}
        if ainda_vale(fatos):
            out[k.sk] = fatos.get("verdict")
        else:
            faltam.append(env)

    if tabelas:
        await grava_o_rank_que_falta(pool, chaves, guardado, tabelas)

    if not faltam or not julgar_faltantes:
        log.info(
            "song_store_vereditos",
            pedidos=len(pool), do_banco=len(out), faltando=len(faltam),
        )
        return out

    # Só aqui o provedor é tocado, e só pelo que o banco não sabia.
    #
    cenas_por_musica = await em_quantas_cenas()
    # OS NÚMEROS DA MÚSICA, guardados junto com o veredito para que ordenar por
    # audiência depois seja uma Query em vez de uma chamada por faixa.
    try:
        catalogados = await _como_o_catalogo_chama(faltam)
        numeros = await audiencia_de(catalogados)
    except Exception:  # noqa: BLE001 - sem números, o veredito ainda vale
        numeros = {}
        catalogados = []
    reconhecidas = await _pelo_reconhecimento(catalogados or [
        (
            identity.artist_of(e),
            nome_da_musica(getattr(e, "title", "") or "", identity.artist_of(e)),
        )
        for e in faltam
    ])
    for i, env in enumerate(faltam):
        k = chaves[id(env)]
        artista = identity.artist_of(env)
        chave_art = identity.artist_key(artista)
        titulo = identity.clean_title(getattr(env, "title", "") or "", artist=artista)
        #: Os títulos deste artista que as cenas conhecem. Serve para casar
        #: "Hells Bells (fantastic version)" com "Hells Bells".
        titulos_conhecidos = {
            t for (a, t) in cenas_por_musica if a == chave_art
        }
        musica = (
            identity.musica_do_titulo(titulo, titulos_conhecidos)
            or identity.hit_que_contem(titulo, titulos_conhecidos)
            or titulo
        )
        # ⚠️ `musica` (o título casado) decide sob qual linha gravar — era a
        # única coisa que `e_conhecida` ainda fazia, e ela não julgava mais
        # nada: o corpo era `return None`. Quem move o veredito é só o juiz.
        v = reconhecidas.get(i)
        veredito: Verdict = (
            "famosa" if v is True else "funda" if v is False else None
        )
        out[k.sk] = veredito
        if not cenas_por_musica and v is None:
            continue
        ouvintes, execucoes = numeros.get((chave_art, musica), (None, None))
        nome_a, nome_m = catalogados[i] if i < len(catalogados) else ("", "")
        await song_store.julga(
            k,
            veredito,
            cenas=cenas_por_musica.get((chave_art, musica)),
            listeners=ouvintes,
            playcount=execucoes,
            nome_artista=nome_a,
            nome_musica=nome_m,
            rank_no_artista=_rank_na_tabela(tabelas, chave_art, musica),
            carimba=v is not None,
        )
    log.info(
        "song_store_vereditos",
        pedidos=len(pool), do_banco=len(pool) - len(faltam), perguntados=len(faltam),
    )
    return out




async def vereditos_do_banco(pool: list[MediaEnvelope]) -> dict[str, str | None]:
    """`{sk: veredito}` do banco de fama, para o score usar. NUNCA pergunta ao modelo."""
    if len(pool) <= 1:
        return {}
    try:
        vereditos = await vereditos_de(pool, julgar_faltantes=False)
    except Exception as exc:  # noqa: BLE001 - preferir e melhoria, nao requisito
        log.warning("radio_fama_indisponivel", error=str(exc))
        return {}
    conhecidas = sum(1 for v in vereditos.values() if v == "famosa")
    log.info(
        "radio_vereditos_do_banco",
        pool=len(pool), no_banco=len(vereditos), conhecidas=conhecidas,
    )
    return vereditos
async def nomes_do_catalogo(
    pool: list[MediaEnvelope],
) -> dict[str, str]:
    """`{sk: nomeMusica}` — a CANÇÃO que o catálogo diz que esta gravação é.

    ⚠️ O SINAL QUE O APP JÁ PAGOU E A FILA NÃO LIA. `nomeMusica` é escrito por
    `vereditos_de`, no mesmo passo que julga a fama: o modelo
    (`shared/nome_real.py`) propõe o nome como um catálogo o escreve, e a
    proposta só vence se tiver MAIS ouvintes que a nossa leitura — propor e
    verificar, nunca aceitar. Medido no banco local: **422 das 446 linhas** já
    têm o campo.

    E ele resolve o que nenhuma regra de texto resolve. Cinco gravações com
    quatro "artistas" diferentes, todas a mesma canção:

        Fly Like An Eagle                              -> Fly Like An Eagle
        Fly Like An Eagle - Steve Miller Band (1976)   -> Fly Like An Eagle
        Steve Miller Band Ft Joe Satriani "- Fly Lik…  -> Fly Like An Eagle
        Fly Like An Eagle (acoustic) *RARE* - Steve…   -> Fly Like An Eagle
        1964 Animals - The House Of The Rising Sun…    -> The House of the Rising Sun

    ⚠️ POR QUE `artist_of` NÃO BASTA, e foi o que escondeu o defeito: nas três
    do meio o `subtitle` do pool é o CANAL (`MetalGuruMessiah`, `Live Music
    HD`, `The45Prof`), e `artist_of` então cai no prefixo do título — que é a
    CANÇÃO. A fila via "Fly Like An Eagle" como um ARTISTA, e a mesma canção
    contava como quatro diferentes. O pool guarda cópias gravadas antes da
    resolução; o ÍNDICE tem o nome certo para todas.

    ⚠️ CUSTO ZERO E NUNCA PERGUNTA AO MODELO: `fatos_de` é uma leitura que o
    caminho da fila já faz, e o nome viaja na mesma linha do veredito. Sem
    linha, a resposta é ausente — e ausente é abstenção, não "canção nova".
    """
    if len(pool) <= 1:
        return {}
    chaves = {}
    for env in pool:
        k = chave_de(env)
        if k:
            chaves[k.sk] = k
    if not chaves:
        return {}
    try:
        fatos = await song_store.fatos_de(list(chaves.values()))
    except Exception as exc:  # um nome é melhoria, nunca requisito
        log.warning("radio_nomes_do_catalogo_indisponivel", error=str(exc)[:120])
        return {}
    fora = {
        sk: nome
        for sk, f in (fatos or {}).items()
        if (nome := str((f or {}).get("nomeMusica") or "").strip())
    }
    log.info(
        "radio_nomes_do_catalogo", pool=len(pool), com_nome=len(fora),
    )
    return fora


async def cached_fame_tables(pool: list[MediaEnvelope]) -> dict[str, dict[str, int]]:
    """Delegado para `discovery.fame`, que e onde isto pertence (L0)."""
    return await tables_for(pool)
_PESO_DA_CENA = 0.5
def ordem_da_cena(seeds: list[str] | None, *, genre: bool) -> dict[str, int] | None:
    """`{chave_do_artista: posição}` a partir das sementes JÁ escolhidas."""
    if not genre or not seeds:
        return None
    fora: dict[str, int] = {}
    for i, nome in enumerate(seeds):
        k = identity.artist_key(nome)
        if k:
            fora.setdefault(k, i)
    return fora or None
def _cena_score_of(ordem_da_cena: dict[str, int] | None):
    """Quanto o ARTISTA desta faixa pertence ao topo da cena pedida."""
    def _score(env: MediaEnvelope) -> float:
        if not ordem_da_cena:
            return 0.0
        pos = ordem_da_cena.get(identity.artist_key(identity.artist_of(env)))
        if pos is None:
            return 0.0
        return max(0.0, 1.0 - pos / max(len(ordem_da_cena), 1))

    return _score
_PESO_DO_VEREDITO = 0.5
_PESO_DO_RANK = 0.4
_AUDIENCIA_QUE_DEFENDE = 0.70
def fame_score_of(
    audiencia: dict[str, int],
    anchor: str,
    ordem_da_cena: dict[str, int] | None = None,
    vereditos: dict[str, str | None] | None = None,
    rank: dict[str, int] | None = None,
):
    """A `score_of` para `_spaced` — quão reconhecida é cada MÚSICA."""
    da_cena = _cena_score_of(ordem_da_cena)

    def _com_a_cena(fama: float, env: MediaEnvelope) -> float:
        if not ordem_da_cena:
            return fama
        return (1 - _PESO_DA_CENA) * fama + _PESO_DA_CENA * da_cena(env)

    def ouvintes_de(env: MediaEnvelope) -> int | None:
        chave = chave_de(env)
        return audiencia.get(chave.sk) if chave else None

    def _com_o_rank(fama: float, env: MediaEnvelope) -> float:
        """A posição no catálogo do próprio artista, como SEGUNDO fator."""
        chave = chave_de(env)
        r = rank.get(chave.sk) if (rank and chave) else None
        if r is None:
            return fama
        return (1 - _PESO_DO_RANK) * fama + _PESO_DO_RANK * track_quality.fame_score(r)

    def _score(env: MediaEnvelope) -> float:
        return _com_a_cena(
            _com_o_rank(track_quality.fama_da_musica(ouvintes_de(env)), env), env
        )

    def _com_veredito(env: MediaEnvelope) -> float:
        """O veredito corrige a audiência onde os dois discordam."""
        base = _score(env)
        if not vereditos:
            return base
        chave = chave_de(env)
        v = vereditos.get(chave.sk) if chave else None
        if v == "famosa":
            return base + _PESO_DO_VEREDITO
        if v == "funda":
            if ouvintes_de(env) is not None and base >= _AUDIENCIA_QUE_DEFENDE:
                return base
            return base - _PESO_DO_VEREDITO
        return base

    return _com_veredito
async def audiencia_do_banco(pool: list[MediaEnvelope]) -> dict[str, int]:
    """`{sk: ouvintes}` das músicas deste lote. Uma leitura, zero provedor."""
    chaves = [k for k in (chave_de(e) for e in pool) if k]
    if not chaves:
        return {}
    try:
        fatos = await song_store.fatos_de(chaves)
    except Exception:  # noqa: BLE001 - sem números, a fila segue
        return {}
    return {
        sk: int(f["listeners"])
        for sk, f in fatos.items() if f.get("listeners") is not None
    }
async def _rank_do_banco(pool: list[MediaEnvelope]) -> dict[str, int]:
    """`{sk: posição no catálogo do próprio artista}`. Uma leitura, zero provedor."""
    chaves = [k for k in (chave_de(e) for e in pool) if k]
    if not chaves:
        return {}
    try:
        fatos = await song_store.fatos_de(chaves)
    except Exception:  # sem rank, a fila segue
        return {}
    return {
        sk: int(f["rankNoArtista"])
        for sk, f in fatos.items() if f.get("rankNoArtista") is not None
    }
async def sinais_da_fama(
    pool: list[MediaEnvelope],
) -> tuple[dict[str, str | None], dict[str, int], dict[str, int]]:
    """Os TRÊS sinais de fama deste lote, numa leitura por sinal."""
    return (
        await vereditos_do_banco(pool),
        await _rank_do_banco(pool),
        await audiencia_do_banco(pool),
    )

__all__ = [
    "audiencia_do_banco",
    "cached_fame_tables",
    "fame_score_of",
    "ordem_da_cena",
    "sinais_da_fama",
    "vereditos_do_banco",
    "ARTIST_CAP",
    "nomes_de",
    "nomes_do_catalogo",
    "vereditos_de",
    "sem_variantes",
    "tables_for",
    "ainda_vale",
    "grava_o_rank_que_falta",
]
