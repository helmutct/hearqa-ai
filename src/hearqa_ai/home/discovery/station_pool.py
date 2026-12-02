"""Permanent station pools — the fix for the quota ceiling."""

from __future__ import annotations

import time

from hearqa_ai.home.discovery import classify, e_musica, identity, policy
from hearqa_ai.home.discovery.funil import Funil, passo
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import recording_judge
from hearqa_ai.shared.dynamodb import (
    delete_item,
    get_items,
    put_items,
    query_by_pk_with_sk_prefix,
)

log = get_logger(__name__)

_PK = "HOME#STATION"

_POOL_VERSION = "s8"

# Serve immediately, refresh in the background past this age. Two weeks is
# chosen so a station drifts with the catalogue over time without ever making
# a user wait — nothing about "best rock songs" changes hour to hour.
_REFRESH_AFTER_SECONDS = 14 * 24 * 3600

_MAX_POOL = 200

_MIN_FRACAO_DA_CENA = 10

_PERDA_MAXIMA = 10

_JUDGED_FIELD = "notTheRecord"

_EXAMINED_FIELD = "judgedIds"


def pool_key(
    seed: str,
    country: str | None,
    lang: str | None,
    background_capable: bool = False,
    genre: bool = False,
) -> str:
    """Key for one station pool."""
    market = f"|{(country or '').lower()}|" if genre else "||"
    return f"{_POOL_VERSION}|{identity.normalise(seed)}{market}"


async def _judge(
    envelopes: list[MediaEnvelope], funil: Funil | None = None,
) -> tuple[set[str], set[str]]:
    """`(rejected_ids, answered_ids)` — which uploads are not a track a station should serve, and which the model actually answered for."""
    verdicts, answered = await recording_judge.judge_titles(
        [recording_judge.label(e.title or "", e.subtitle) for e in envelopes]
    )
    if len(answered) < len(envelopes):
        log.warning(
            "station_pool_judge_incomplete",
            judged=len(answered), of=len(envelopes),
        )
    rejeitados = {envelopes[i].id for i in verdicts if 0 <= i < len(envelopes)}
    passo(funil, "N5", envelopes, [e for e in envelopes if e.id not in rejeitados],
          motivo="nao_canta")
    respondidos = {envelopes[i].id for i in answered if 0 <= i < len(envelopes)}

    try:
        nao_musicas = await classify.non_song_indexes(
            [recording_judge.label(e.title or "", e.subtitle) for e in envelopes]
        )
    except Exception as exc:  # noqa: BLE001 - o portão falha, a escrita não
        log.warning("station_pool_classify_falhou", error=type(exc).__name__)
        nao_musicas = set()
    passo(funil, "N4", envelopes,
          [e for i, e in enumerate(envelopes) if i not in nao_musicas],
          motivo="nao_e_musica")
    if nao_musicas:
        rejeitados |= {
            envelopes[i].id for i in nao_musicas if 0 <= i < len(envelopes)
        }
        log.info(
            "station_pool_nao_musica",
            flagged=len(nao_musicas), of=len(envelopes),
        )

    return rejeitados, respondidos


def _decode(row: dict) -> tuple[list[MediaEnvelope], set[str], set[str]]:
    """One stored row -> (envelopes, rejected ids, examined ids)."""
    envelopes: list[MediaEnvelope] = []
    for item in row.get("envelopes") or []:
        try:
            envelopes.append(MediaEnvelope.model_validate_json(item))
        except Exception:
            # One unparseable row must not poison the whole station; a
            # schema change should degrade the pool, not empty it.
            continue
    rejected = {str(v) for v in (row.get(_JUDGED_FIELD) or [])}
    # A row written before `_EXAMINED_FIELD` existed knows only its rejects;
    # treating those as the examined set keeps it correct (nothing is wrongly
    # skipped) and its next save records the full set.
    examined = {str(v) for v in (row.get(_EXAMINED_FIELD) or [])} | rejected
    return envelopes, rejected, examined


async def _raw(key: str) -> tuple[list[MediaEnvelope], set[str], set[str]]:
    """The stored row, undecorated. Missing row is `([], set(), set())`."""
    rows = await get_items([(_PK, key)])
    row = rows.get((_PK, key))
    if not row:
        return [], set(), set()
    return _decode(row)


async def load(
    seed: str,
    country: str | None,
    lang: str | None,
    background_capable: bool = False,
    genre: bool = False,
    funil: Funil | None = None,
) -> tuple[list[MediaEnvelope], bool] | None:
    """Return `(envelopes, is_stale)` for a station, or None when unknown."""
    key = pool_key(seed, country, lang, background_capable, genre)
    try:
        rows = await get_items([(_PK, key)])
    except Exception as exc:
        log.warning("station_pool_read_failed", error_type=type(exc).__name__, error=str(exc) or repr(exc))
        return None

    row = rows.get((_PK, key))
    if not row:
        return None

    envelopes, rejected, _ = _decode(row)

    dropped = 0
    if rejected:
        antes_das_reprovadas = list(envelopes)
        envelopes = [e for e in envelopes if e.id not in rejected]
        passo(funil, "F1c", antes_das_reprovadas, envelopes, motivo="reprovada")
        dropped = len(rejected)

    if envelopes:
        try:
            from hearqa_ai.home.discovery import fame, song_store

            chaves = [k for k in (fame.chave_de(e) for e in envelopes) if k]
            proibidos = await song_store.rejeitados_de(chaves)
        except Exception as exc:  # noqa: BLE001 - o índice é um bônus, nunca um portão
            log.info("station_pool_indice_indisponivel", error=str(exc)[:120])
            proibidos = set()
        if proibidos:
            antes = len(envelopes)
            antes_das_proibidas = list(envelopes)
            envelopes = [e for e in envelopes if (e.src or "") not in proibidos]
            passo(funil, "F1c", antes_das_proibidas, envelopes, motivo="reprovada_na_ficha")
            if antes != len(envelopes):
                dropped += antes - len(envelopes)
                log.info(
                    "station_pool_indice_reprovou",
                    seed=seed[:40], antes=antes, depois=len(envelopes),
                )

    if not envelopes:
        return None

    age = time.time() - float(row.get("refreshedAt") or 0)
    stale = age > _REFRESH_AFTER_SECONDS
    # A pool the judge has thinned is treated as STALE, so the caller refreshes
    # it in the background even when it can still fill today's batch. Without
    # this a thinned pool is frozen at whatever survived.
    return envelopes, stale or dropped > 0




def _artists_of(envelopes: list[MediaEnvelope]) -> set[str]:
    """Distinct acts in a pool, folded so two spellings are one artist."""
    return {identity.artist_key(e.subtitle or "") for e in envelopes if e.subtitle}


# A PROPORÇÃO É POLÍTICA DE PRODUTO, e mora em `policy.py` com a medição
# que a fixou. O apelido mantém os pontos de uso intactos.
_MAX_POR_ARTISTA_GENERO = policy.MAX_POR_ARTISTA_GENERO

_COPIAS_POR_MUSICA = 2


def _cap_por_artista(
    envelopes: list[MediaEnvelope], cap: int
) -> list[MediaEnvelope]:
    """Nenhum artista passa de `cap` faixas, preservando a ordem recebida."""
    contagem: dict[str, int] = {}
    out: list[MediaEnvelope] = []
    for env in envelopes:
        chave = identity.artist_key(identity.artist_of(env))
        if not chave:
            out.append(env)
            continue
        for vista in contagem:
            if identity.mesmo_ato(chave, vista):
                chave = vista
                break
        if contagem.get(chave, 0) >= cap:
            continue
        contagem[chave] = contagem.get(chave, 0) + 1
        out.append(env)
    return out


#: Fração do pool que o juiz de cena pode remover numa escrita. Acima disto a
#: remoção é RECUSADA inteira e registrada.
#:
#: ⚠️ NÃO É RÉGUA DE QUALIDADE — é a mesma guarda relativa que este arquivo já
#: aplica à variedade (`_PERDA_MAXIMA`): nenhuma escrita deixa o pool muito
#: pior do que o encontrou. Um juiz que marcasse a cena inteira estaria
#: errado sobre a cena, não sobre as faixas, e o certo é descartar a RESPOSTA
#: dele — não o pool. Medido nos 5 pools do banco, a remoção real fica muito
#: abaixo disto.
_METADE = 2


async def _sem_as_de_outra_cena(
    merged: list[MediaEnvelope],
    seed: str,
    *,
    funil: Funil | None = None,
) -> list[MediaEnvelope]:
    """As mesmas faixas, sem as dos artistas que não são desta cena.

    Ver o comentário no ponto de chamada e `shared/cena_do_artista.py`.
    NUNCA levanta e NUNCA esvazia: sem modelo, ou com uma resposta que
    removeria metade do pool, devolve a lista como estava.
    """
    if not merged or not (seed or "").strip():
        return merged

    from hearqa_ai.shared.cena_do_artista import de_outra_cena

    por_artista: dict[str, str] = {}
    for env in merged:
        nome = identity.artist_of(env)
        chave = identity.artist_key(nome)
        if chave and chave not in por_artista:
            por_artista[chave] = nome
    if not por_artista:
        return merged

    try:
        fora_crus = await de_outra_cena(seed, list(por_artista.values()))
    except Exception as exc:  # falha ABERTA — ver o cabeçalho do juiz
        log.info("station_pool_cena_indisponivel", erro=type(exc).__name__)
        return merged
    if not fora_crus:
        return merged

    fora = {identity.artist_key(n) for n in fora_crus}
    fica = [
        e for e in merged
        if identity.artist_key(identity.artist_of(e)) not in fora
    ]
    if len(fica) < len(merged) // _METADE:
        # O juiz marcou a cena inteira: é a RESPOSTA que está errada.
        log.warning(
            "station_pool_cena_recusada",
            seed=seed[:40], antes=len(merged), sobraria=len(fica),
        )
        return merged

    passo(funil, "B6", merged, fica, motivo="outra_cena")
    log.info(
        "station_pool_cena_cortou",
        seed=seed[:40], antes=len(merged), depois=len(fica),
        artistas=sorted(fora_crus)[:6],
    )
    return fica


def _merge(stored: list[MediaEnvelope], incoming: list[MediaEnvelope]) -> list[MediaEnvelope]:
    """Union of what is known and what was just found, newest first."""
    stored = [
        e for e in stored
        if e_musica.e_faixa_tocavel(
            is_live=e.isLive, duration_seconds=e.durationSeconds
        )
    ]
    out: list[MediaEnvelope] = []
    seen_ids: set[str] = set()
    seen_songs: set[str] = set()
    for env in [*incoming, *stored]:
        if env.id in seen_ids:
            continue
        key = identity.song_key(env.subtitle or "", env.title or "")
        if key and key in seen_songs:
            continue
        seen_ids.add(env.id)
        if key:
            seen_songs.add(key)
        out.append(env)
    return out


def _corta_preservando_artistas(
    envelopes: list[MediaEnvelope], teto: int
) -> list[MediaEnvelope]:
    """As `teto` faixas que cabem, SEM perder artista enquanto houver vaga."""
    if len(envelopes) <= teto:
        return envelopes
    por_artista: dict[str, list[MediaEnvelope]] = {}
    for env in envelopes:
        # A ORDEM DE CHEGADA É A PRIORIDADE DENTRO DO ARTISTA. Quem monta a
        # lista já a ordenou (fama, no caminho do catálogo), e reordenar aqui
        # desfaria esse trabalho sem ter a tabela para refazê-lo.
        por_artista.setdefault(identity.artist_key(env.subtitle or ""), []).append(env)
    saida: list[MediaEnvelope] = []
    rodada = 0
    while len(saida) < teto:
        levou = False
        for faixas in por_artista.values():
            if rodada < len(faixas):
                saida.append(faixas[rodada])
                levou = True
                if len(saida) >= teto:
                    break
        if not levou:
            break
        rodada += 1
    return saida


async def _so_o_que_falta_resolver(
    envelopes: list[MediaEnvelope],
    stored: list[MediaEnvelope],
    funil: Funil | None = None,
) -> list[MediaEnvelope]:
    """As faixas com o artista resolvido, PAGANDO SÓ PELAS NOVAS."""
    ja_resolvidos = {e.id: e.subtitle for e in stored if e.subtitle}
    pendentes = [e for e in envelopes if e.id not in ja_resolvidos]
    resolvidos: dict[str, str | None] = {}
    if pendentes:
        resolvidos = {
            e.id: e.subtitle
            for e in await _com_artista_resolvido(pendentes, funil=funil)
        }
    nomes = {**ja_resolvidos, **resolvidos}
    return [
        e.model_copy(update={"subtitle": nomes[e.id]})
        if nomes.get(e.id) and nomes[e.id] != e.subtitle else e
        for e in envelopes
    ]


async def _com_artista_resolvido(
    envelopes: list[MediaEnvelope],
    funil: Funil | None = None,
) -> list[MediaEnvelope]:
    """As mesmas faixas, com `subtitle` trocado pelo ARTISTA quando se sabe."""
    if not envelopes:
        return envelopes
    try:
        from hearqa_ai.shared.artist_of_upload import artists_of

        nomes = await artists_of([(e.title or "", e.subtitle) for e in envelopes])
    except Exception as exc:  # noqa: BLE001 - ver o docstring
        log.warning("station_pool_artist_resolve_failed", error=str(exc)[:120])
        return envelopes

    trocados = 0
    invertidos = 0
    mantidos = 0
    saida: list[MediaEnvelope] = []
    for env, nome in zip(envelopes, nomes, strict=False):
        if nome and nome != (env.subtitle or ""):
            corrigido = await _ordem_confirmada(nome, env.title or "")
            if corrigido != nome:
                invertidos += 1
            if (
                (env.subtitle or "").strip()
                and corrigido == nome
                and not await _o_catalogo_apoia(nome, env.title or "")
            ):
                mantidos += 1
                saida.append(env)
                continue
            saida.append(env.model_copy(update={"subtitle": corrigido}))
            trocados += 1
        else:
            saida.append(env)
    if trocados or mantidos:
        log.info(
            "station_pool_artist_resolved",
            faixas=len(envelopes), trocados=trocados, invertidos=invertidos,
            mantidos=mantidos,
        )
    passo(funil, "LB", envelopes, saida, renomeadas={
        s.id: f"{e.subtitle or '?'} → {s.subtitle}"
        for e, s in zip(envelopes, saida, strict=False)
        if (e.subtitle or "") != (s.subtitle or "")
    })
    return saida


async def _com_a_ordem_do_gravado(
    envelopes: list[MediaEnvelope],
) -> list[MediaEnvelope]:
    """As mesmas faixas, com a ordem do `subtitle` JÁ GRAVADO conferida."""
    saida: list[MediaEnvelope] = []
    invertidos = 0
    for env in envelopes:
        atual = (env.subtitle or "").strip()
        if not atual:
            saida.append(env)
            continue
        corrigido = await _ordem_confirmada(atual, env.title or "")
        if corrigido != atual:
            invertidos += 1
            saida.append(env.model_copy(update={"subtitle": corrigido}))
        else:
            saida.append(env)
    if invertidos:
        log.info(
            "station_pool_ordem_do_gravado",
            faixas=len(envelopes), invertidos=invertidos,
        )
    return saida


async def _o_catalogo_apoia(artista: str, titulo_cru: str) -> bool:
    """O catálogo confirma que ESTE artista tem ESTA gravação?"""
    titulo = identity.clean_title(titulo_cru, artist=artista)
    if not artista or not titulo:
        return False
    try:
        from hearqa_ai.home.providers.lastfm import performs_track

        return bool(await performs_track(artista, titulo))
    except Exception as exc:  # sem apoio, não troca
        log.debug("station_pool_apoio_falhou", error=type(exc).__name__)
        return False


async def _ordem_confirmada(artista: str, titulo_cru: str) -> str:
    """`artista`, ou o título se o Last.fm disser que a ordem está invertida."""
    titulo = identity.clean_title(titulo_cru, artist=artista)
    if not artista or not titulo or artista.casefold() == titulo.casefold():
        return artista
    cru = (titulo_cru or "").strip()
    inicio = cru.casefold().find(titulo.casefold())
    titulo_grafado = cru[inicio : inicio + len(titulo)] if inicio >= 0 else titulo
    try:
        from hearqa_ai.home.providers.lastfm import performs_track

        if await performs_track(artista, titulo):
            return artista
        if await performs_track(titulo, artista):
            log.info(
                "station_pool_ordem_invertida",
                lido=artista[:40], corrigido=titulo_grafado[:40],
            )
            return titulo_grafado
    except Exception as exc:  # dúvida mantém o que o modelo disse
        log.debug("station_pool_ordem_falhou", error=type(exc).__name__)
    return artista


def _mede_a_cena(
    envelopes: list[MediaEnvelope], ordem_da_cena: dict[str, int]
) -> tuple[int, float]:
    """`(quantas FAIXAS da cena, posição média delas)` — a régua do pool."""
    posicoes = [
        ordem_da_cena[k]
        for k in (identity.artist_key(identity.artist_of(e)) for e in envelopes)
        if k in ordem_da_cena
    ]
    if not posicoes:
        return 0, 999.0
    return len(posicoes), sum(posicoes) / len(posicoes)


def _uma_musica_por_artista(
    envelopes: list[MediaEnvelope],
    tabelas: dict[str, dict[str, int]],
) -> list[MediaEnvelope]:
    """O pool sem a mesma música do mesmo artista ocupando várias vagas."""
    if not envelopes:
        return envelopes
    # DOIS NOMES, UMA PESSOA — `Rolling Stones` e `The Rolling Stones` sao o
    # mesmo artista e tinham um teto por musica CADA. Medido: a fila de `rock
    # internacional` saiu com tres "Wild Horses". Ver `identity.nomes_canonicos`.
    canonico = identity.nomes_canonicos(tabelas)
    vistos: dict[tuple[str, str], int] = {}
    out: list[MediaEnvelope] = []
    #: `(ato, título)` das faixas que abstiveram — o par que a tabela não pode
    #: julgar e que mesmo assim não pode entrar duas vezes.
    sem_tabela: list[tuple[str, str]] = []
    for env in envelopes:
        nome = identity.artist_of(env)
        chave = canonico.get(identity.artist_key(nome) or "",
                             identity.artist_key(nome) or "")
        tabela = tabelas.get(chave) or {}
        if not tabela:
            titulo_cru = identity.clean_title(env.title or "", artist=nome)
            if any(
                t == titulo_cru and identity.mesmo_ato(chave, a)
                for a, t in sem_tabela
            ):
                continue
            sem_tabela.append((chave, titulo_cru))
            out.append(env)  # abstenção — ver o docstring
            continue
        titulo = identity.clean_title(env.title or "", artist=nome)
        musica = identity.musica_do_titulo(titulo, set(tabela)) or titulo
        anterior = next(
            (p for p in vistos if p[1] == musica and identity.mesmo_ato(chave, p[0])),
            None,
        )
        par = anterior or (chave, musica)
        if vistos.get(par, 0) >= _COPIAS_POR_MUSICA:
            continue
        vistos[par] = vistos.get(par, 0) + 1
        out.append(env)
    return out


async def _garante_linha_no_indice(
    envelopes: list[MediaEnvelope],
    tabelas: dict[str, dict[str, int]] | None = None,
) -> int:
    """Toda faixa que entra no pool ganha LINHA no índice. Nunca levanta."""
    from hearqa_ai.home.discovery import song_key, song_store

    novas: list[tuple[Any, dict[str, Any], str, str]] = []
    try:
        chaves = [
            (e, song_key.parts(identity.artist_of(e),
                               identity.clean_title(e.title or "",
                                                    artist=identity.artist_of(e))))
            for e in envelopes
        ]
        chaves = [(e, k) for e, k in chaves if k]
        if not chaves:
            return 0
        existentes = await song_store.fatos_de([k for _, k in chaves])
    except Exception as exc:  # noqa: BLE001 - sem índice, o pool grava igual
        log.warning("station_pool_indice_falhou", error=type(exc).__name__)
        return 0

    for env, k in chaves:
        if k.sk in existentes:
            continue
        if env.adapter != "youtube" or not env.src:
            continue
        artista = identity.artist_of(env)
        novas.append((k, {
            "videoId": env.src,
            "title": env.title or "",
            "artist": artista,
            "durationSeconds": env.durationSeconds,
            "srcKind": "youtube",
            "lastConfirmedAt": int(time.time()),
        }, artista, env.title or ""))

    escritas = 0
    for k, linha, artista, titulo in novas:
        try:
            await song_store.upsert(k, [linha], artist_raw=artista,
                                    title_raw=titulo)
            escritas += 1
        except Exception:  # noqa: BLE001 - uma linha ruim não derruba o pool
            continue
    if escritas:
        log.info(
            "station_pool_indice_completado",
            faixas=len(chaves), orfas=len(novas), escritas=escritas,
        )

    try:
        from hearqa_ai.home.discovery import fame

        await fame.vereditos_de(
            [e for e, _ in chaves], julgar_faltantes=True, tabelas=tabelas,
        )
    except Exception as exc:  # noqa: BLE001 - o juiz falha, a escrita não
        log.warning("station_pool_fama_falhou", error=type(exc).__name__)

    return escritas


async def save(
    seed: str,
    country: str | None,
    lang: str | None,
    envelopes: list[MediaEnvelope],
    background_capable: bool = False,
    genre: bool = False,
    #: `{chave_do_artista: posição na tag}` — a ordem da cena, passada como
    #: DADO porque `station_pool` é L0 e `radio.ordem_da_cena` é L2. Sem ela a
    #: guarda cai na contagem de artistas, que é o comportamento antigo.
    ordem_da_cena: dict[str, int] | None = None,
    #: O rastro por faixa (`docs/mapa`); `None` em produção.
    funil: Funil | None = None,
) -> tuple[set[str], set[str], list[MediaEnvelope]]:
    """Persist a station pool. Returns `(rejected_ids, examined_ids, resolvidos)`."""
    if not envelopes:
        log.info("station_pool_empty_not_saved", seed=seed[:40])
        return set(), set(), []

    key = pool_key(seed, country, lang, background_capable, genre)

    stored: list[MediaEnvelope] = []
    known: set[str] = set()      # already rejected
    examined: set[str] = set()   # already has a verdict, either way
    try:
        stored, known, examined = await _raw(key)
    except Exception as exc:  # a read failure just means we write what we have
        log.warning("station_pool_merge_read_failed", error=str(exc))

    passos: dict[str, int] = {"entraram": len(envelopes), "guardadas": len(stored)}
    envelopes = await _so_o_que_falta_resolver(envelopes, stored, funil=funil)

    if envelopes:
        from hearqa_ai.home.discovery import fame

        try:
            tabelas = await fame.tables_for(envelopes)
        except Exception as exc:  # noqa: BLE001 - sem tabela, nada é dobrado
            log.warning("station_pool_fame_failed", error=str(exc)[:120])
            tabelas = {}
    else:
        tabelas = {}


    merged = _merge(stored, envelopes)
    passos["apos_merge"] = len(merged)
    if genre:
        # SÓ EM GÊNERO. Um pool de ARTISTA deve ser concentrado — `radiohead`
        # com 20 de 20 faixas do Radiohead é a resposta certa, e medido em
        # produção os 8 pools de artista estão todos assim, corretamente.
        antes = len(merged)
        antes_do_teto = list(merged)
        merged = _cap_por_artista(merged, _MAX_POR_ARTISTA_GENERO)
        passo(funil, "B6", antes_do_teto, merged, motivo="teto_artista")
        # E UMA MÚSICA NÃO OCUPA NOVE VAGAS — ver `_uma_musica_por_artista`.
        # O teto acima conta ARTISTAS; nove uploads de "Spanish Flea" são um
        # artista só e passavam inteiros.
        antes_mus = len(merged)
        antes_da_musica = list(merged)
        merged = _uma_musica_por_artista(merged, tabelas)
        passo(funil, "B6", antes_da_musica, merged, motivo="mesma_musica")
        if antes_mus != len(merged):
            log.info(
                "station_pool_musica_capped",
                seed=seed[:40], antes=antes_mus, depois=len(merged),
            )
        if antes != len(merged):
            log.info(
                "station_pool_artist_capped",
                seed=seed[:40], antes=antes, depois=len(merged),
            )
        # ⚠️ E É DESTA CENA? A pergunta que NENHUM degrau fazia, e o fundador
        # a recebeu na fila: `Xangai` é cantor de forró, a busca por ele
        # devolveu **Shanghai**, e Orange Caramel (k-pop), Lee Marrow (italo
        # disco) e Nicki Minaj foram servidos numa estação de forró.
        #
        # Ver `shared/cena_do_artista.py` para a medição: o modelo SOZINHO
        # recusa `Xangai` (chama de MPB); o catálogo SOZINHO não confirma
        # qawwali legítimo. Juntos — etiquetas como evidência, modelo como
        # juiz — acertam 34 de 34 em 9 cenas e 6 línguas.
        #
        # ⚠️ AQUI E NÃO NA FILA porque é ESCRITA: conserta o pool de todos os
        # ouvintes uma vez, em vez de re-perguntar a cada visita dentro dos
        # 2,5s. E falha ABERTO — sem modelo, ninguém é marcado.
        merged = await _sem_as_de_outra_cena(merged, seed, funil=funil)
    # ⚠️ NÃO `merged[:_MAX_POOL]`. Ver `_corta_preservando_artistas`: o corte
    # por posição descartava artistas inteiros e fazia a guarda logo abaixo
    # recusar toda escrita num pool cheio.
    passos["apos_capes"] = len(merged)
    antes_do_corte = list(merged)
    merged = _corta_preservando_artistas(merged, _MAX_POOL)
    passo(funil, "B6", antes_do_corte, merged, motivo="corte_200")
    passos["apos_corte"] = len(merged)

    perdeu_artista = (
        bool(stored) and len(_artists_of(merged)) < len(_artists_of(stored))
    )
    if perdeu_artista and ordem_da_cena:
        _, media_antes = _mede_a_cena(stored, ordem_da_cena)
        n_depois, media_depois = _mede_a_cena(merged, ordem_da_cena)
        perda = len(_artists_of(stored)) - len(_artists_of(merged))
        melhorou = (
            media_depois < media_antes
            and n_depois >= max(1, len(merged) // _MIN_FRACAO_DA_CENA)
            and perda <= max(1, len(_artists_of(stored)) // _PERDA_MAXIMA)
        )
        if melhorou:
            log.info(
                "station_pool_write_aprofundou_a_cena",
                seed=seed[:40],
                media_antes=round(media_antes, 1),
                media_depois=round(media_depois, 1),
                atos_da_cena=n_depois,
            )
            perdeu_artista = False

    if perdeu_artista:
        if funil is not None:
            funil.anota("B6", guarda_de_variedade_recusou=len(merged))
        log.info(
            "station_pool_write_would_reduce_variety",
            passos=passos,
            seed=seed[:40],
            stored_artists=len(_artists_of(stored)),
            merged_artists=len(_artists_of(merged)),
        )
        # The write is refused, but the verdicts were still paid for and are
        # still true — hand them back rather than making the caller re-judge.
        return set(known), set(examined), list(envelopes)

    # JUDGE ONLY WHAT HAS NEVER BEEN JUDGED. A verdict is a property of the
    # upload, not of this save, so re-saving a warm pool costs nothing and the
    # steady-state price is one call per genuinely new batch of tracks.
    rejected = set(known)
    fresh = [e for e in merged if e.id not in examined]
    if fresh:
        # Only what the model ANSWERED for is recorded as examined; a chunk
        # that failed stays unjudged and is retried by the next save.
        new_rejects, answered = await _judge(fresh, funil=funil)
        rejected |= new_rejects
        examined |= answered

    await _garante_linha_no_indice(
        [e for e in merged if e.id not in rejected], tabelas,
    )

    now = int(time.time())
    try:
        await put_items(
            [
                {
                    "PK": _PK,
                    "SK": key,
                    "seed": seed[:200],
                    "country": (country or "")[:8],
                    "lang": (lang or "")[:8],
                    "genre": bool(genre),
                    "envelopes": [e.model_dump_json() for e in merged],
                    # Keep verdicts only for tracks still in the pool, or this
                    # list grows without bound as a station churns.
                    _JUDGED_FIELD: sorted(rejected & {e.id for e in merged}),
                    _EXAMINED_FIELD: sorted(examined & {e.id for e in merged}),
                    "resolvedAt": now,
                    "refreshedAt": now,
                }
            ]
        )
        log.info(
            "station_pool_saved",
            seed=seed[:40], count=len(merged), was=len(stored),
            judged=len(fresh), rejected=len(rejected & {e.id for e in merged}),
            # O funil da ESCRITA num só campo: quantas entraram, e quanto cada
            # degrau deixou passar. Sem isto, "o pool não recebeu o cânone" é
            # uma conclusão que exige reproduzir o `save` à mão.
            passos=passos,
        )
    except Exception as exc:
        log.warning("station_pool_write_failed", error_type=type(exc).__name__, error=str(exc) or repr(exc))

    # The verdicts are true whether or not the row was written.
    return rejected, examined, list(envelopes)


async def forget(seed: str, video_id: str) -> int:
    """Drop one dead video from every stored pool for this seed."""
    if not seed or not video_id:
        return 0
    prefix = f"{_POOL_VERSION}|{identity.normalise(seed)}|"
    try:
        rows = await query_by_pk_with_sk_prefix(_PK, prefix)
    except Exception as exc:
        log.warning("station_pool_forget_read_failed", error=str(exc))
        return 0

    changed = 0
    for row in rows:
        raw = row.get("envelopes") or []
        kept = [
            item for item in raw
            if f'"src":"{video_id}"' not in item and f'"id":"yt-{video_id}"' not in item
        ]
        if len(kept) == len(raw):
            continue
        try:
            await put_items([{**row, "envelopes": kept}])
            changed += 1
        except Exception as exc:  # one failed row must not stop the others
            log.warning("station_pool_forget_write_failed", error=str(exc))
    if changed:
        log.info("station_pool_forgot", seed=seed[:40], video=video_id, pools=changed)
    return changed


async def purge_old_versions(*, limit: int = 200) -> int:
    """Apaga os pools escritos sob uma versão de schema anterior."""
    try:
        # SÓ A CHAVE. Um pool carrega dezenas de envelopes JSON, e ler a tabela
        # inteira para depois olhar cinco caracteres de prefixo seria trazer
        # megabytes para descartar. A projeção é o que torna isto barato.
        rows = await query_by_pk_with_sk_prefix(_PK, "", attributes=["SK"])
    except Exception as exc:  # noqa: BLE001
        log.warning("station_pool_purge_read_failed", error=str(exc)[:120])
        return 0

    velhos = [
        str(r.get("SK") or "")
        for r in rows
        if str(r.get("SK") or "") and not str(r["SK"]).startswith(f"{_POOL_VERSION}|")
    ][:limit]

    apagados = 0
    for sk in velhos:
        try:
            await delete_item(_PK, sk)
            apagados += 1
        except Exception as exc:  # uma linha falha não para as outras
            log.warning("station_pool_purge_write_failed", error=str(exc)[:120])

    if apagados:
        log.info(
            "station_pool_purged",
            deleted=apagados, version=_POOL_VERSION, remaining=len(velhos) - apagados,
        )
    return apagados


async def repair_artists(*, limit: int = 50) -> dict[str, int]:
    """Reescreve o `subtitle` dos pools JÁ GRAVADOS com o artista de verdade."""
    try:
        rows = await query_by_pk_with_sk_prefix(_PK, f"{_POOL_VERSION}|")
    except Exception as exc:  # noqa: BLE001
        log.warning("station_pool_repair_read_failed", error=str(exc)[:120])
        return {"pools": 0, "faixas": 0, "trocados": 0}

    pools = faixas = trocados = 0
    for row in rows[:limit]:
        sk = str(row.get("SK") or "")
        if not sk:
            continue
        try:
            envs, _known, _examined = await _raw(sk)
        except Exception as exc:  # noqa: BLE001 - um pool falho não para os outros
            log.warning("station_pool_repair_row_failed", error=str(exc)[:120])
            continue
        if not envs:
            continue

        corrigidos = await _com_artista_resolvido(envs)
        corrigidos = await _com_a_ordem_do_gravado(corrigidos)
        mudou = sum(
            1 for a, b in zip(envs, corrigidos, strict=False)
            if a.subtitle != b.subtitle
        )
        faixas += len(envs)
        if not mudou:
            continue

        try:
            # ESCREVE A LINHA INTEIRA, preservando o que já foi julgado: um
            # reparo que apagasse os veredictos faria toda faixa ser re-julgada
            # na próxima leitura, e o juiz é uma chamada de modelo por título.
            item = dict(row)
            item["envelopes"] = [e.model_dump_json() for e in corrigidos]
            await put_items([item])
            pools += 1
            trocados += mudou
        except Exception as exc:  # noqa: BLE001
            log.warning("station_pool_repair_write_failed", error=str(exc)[:120])

    if trocados:
        log.info(
            "station_pool_artists_repaired",
            pools=pools, faixas=faixas, trocados=trocados,
        )
    return {"pools": pools, "faixas": faixas, "trocados": trocados}


_ORCAMENTO_DA_LIMPEZA_S = 120.0


async def purge_unfamous(*, limit: int = 50) -> dict[str, int]:
    """Remove dos pools JÁ GRAVADOS as músicas que nenhuma cena reconhece."""
    from hearqa_ai.home.discovery import fame

    try:
        rows = await query_by_pk_with_sk_prefix(_PK, f"{_POOL_VERSION}|")
    except Exception as exc:  # noqa: BLE001
        log.warning("station_pool_purge_read_failed", error=str(exc)[:120])
        return {"pools": 0, "faixas": 0, "removidas": 0}

    pools = faixas = removidas = 0
    inicio = time.monotonic()
    for row in rows[:limit]:
        sk = str(row.get("SK") or "")
        if not sk:
            continue
        try:
            envs, known, examined = await _raw(sk)
        except Exception as exc:  # noqa: BLE001 - um pool falho não para os outros
            log.warning("station_pool_purge_row_failed", error=str(exc)[:120])
            continue
        if not envs:
            continue
        faixas += len(envs)

        try:
            tabelas = await fame.tables_for(envs)
        except Exception as exc:  # noqa: BLE001 - sem tabela, nada é removido
            log.warning("station_pool_purge_fame_failed", error=str(exc)[:120])
            continue

        # Ver `save`: as duas réguas de artista foram removidas. O que a
        # limpeza ainda faz é tirar CÓPIA da mesma música — variedade, não fama.
        ficam = envs

        ficam = _uma_musica_por_artista(ficam, tabelas)
        if len(ficam) == len(envs):
            continue
        if not ficam:
            # Ver o docstring: uma linha vazia é pior que uma linha suja.
            log.info("station_pool_purge_would_empty", seed=sk[:40])
            continue

        try:
            item = dict(row)
            item["envelopes"] = [e.model_dump_json() for e in ficam]
            vivos = {e.id for e in ficam}
            item[_JUDGED_FIELD] = sorted(known & vivos)
            item[_EXAMINED_FIELD] = sorted(examined & vivos)
            await put_items([item])
            pools += 1
            removidas += len(envs) - len(ficam)
        except Exception as exc:  # noqa: BLE001
            log.warning("station_pool_purge_write_failed", error=str(exc)[:120])

    if removidas:
        log.info(
            "station_pool_unfamous_purged",
            pools=pools, faixas=faixas, removidas=removidas,
        )
    return {"pools": pools, "faixas": faixas, "removidas": removidas}


__all__ = [
    "forget",
    "load",
    "pool_key",
    "purge_old_versions",
    "purge_unfamous",
    "repair_artists",
    "save",
]
