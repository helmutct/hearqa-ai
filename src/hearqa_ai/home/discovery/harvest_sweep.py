"""Aprofunda os artistas rasos que já temos. De graça, e numa agenda.

O TETO QUE ISTO QUEBRA
======================
`youtube.py` registra a limitação em uma frase: *"o harvester só enumera canais
que o rádio já serviu, então **um canal filtrado da BUSCA nunca pode entrar no
catálogo**"*. O caminho 100× mais barato era inteiramente refém do caro, e
limitado a 2 canais por lote de rádio.

Medido em produção, o que isso custava:

    artistas no índice                    1.845
    com EXATAMENTE UMA faixa              1.446 = 78%
    com >=10 faixas (estação de verdade)    113 =  6%

Pedir "2pac" devolvia uma fila de UM. O canal dele tem 30 faixas, por 2
unidades.

POR QUE AGORA É POSSÍVEL
========================
`harvest_channel` precisa de um `channelId`, e o índice não o guardava — apesar
de ele chegar de graça no `snippet` que o `enrich_videos` já paga. Guardá-lo e
retro-preencher o corpus transformou o índice num DIRETÓRIO DE CANAIS: esta
varredura lê dele e não depende de busca nenhuma.

A ECONOMIA, E É POR ISSO QUE ELA PODE SER AGRESSIVA
===================================================
`playlistItems.list` e `videos.list` custam 1 unidade por 50 vídeos, do pool de
**10.000/dia** — o mesmo que a varredura de conformidade usa, e que está quase
intocado. Ela **nunca** toca as 100 buscas diárias, que são o recurso escasso.

    ~4 unidades por canal (200 faixas = 4 páginas × 2 chamadas)
    × MAX_CHANNELS_PER_RUN
    = uma fração do pool, por execução

⚠️ **OS PORTÕES DE QUALIDADE FICAM MAIS IMPORTANTES AQUI, NÃO MENOS.** No
volume que isto propõe — milhares de canais em vez de dois por lote — um
`performs_track` enfraquecido envenena o índice muito mais rápido, e **o índice
não tem TTL**. `harvest.py` registra os dois impostores que esse portão barrou:
"The Rock Heroes - Topic" (3.480 uploads, banda cover cujo "Paint It Black" tem
31 segundos) e "Highway To Hell - Topic" (uma banda com o nome da música, que
passa duração e categoria limpo).

JULGUE PELO NÚMERO DE LINHAS, NÃO DE CHAMADAS. Uma execução que reporta muitos
canais e zero faixas está quebrada, não minuciosa — já aconteceu neste projeto,
reportando ~90 músicas "bancadas" contra zero linhas escritas.
"""

from __future__ import annotations

import collections
from typing import Any

from hearqa_ai.home.discovery import song_store
from hearqa_ai.home.discovery.harvest import harvest_and_bank
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Abaixo disto um artista é RASO e vale colher. Acima, a rotação já toca
#: quase o catálogo inteiro dele e não há o que aprofundar — o mesmo raciocínio
#: que `jukebox._FAME_MIN_SONGS` usa para decidir quando a fama importa.
SHALLOW_BELOW = 8

#: Quantos canais por execução — e este número vem de uma MEDIÇÃO, não de um
#: palpite sobre quota.
#:
#: O gargalo não é a quota (o pool de 10.000 mal é tocado), é o RELÓGIO: o
#: Lambda tem 300s de teto, e medido contra a API real, colher 200 faixas de um
#: canal leva ~40s — quase tudo em rede e no `performs_track` por faixa.
#:
#:     colher 200 faixas          ~40s
#:     colher E GRAVAR, ponta a ponta   67-93s   <- medido em canais reais
#:
#: A gravação é metade do custo e não é quota: `upsert` é uma
#: leitura-modificação-escrita (~1,5s) e `remember_attribution` escreve cinco
#: chaves (~0,7s). Em série custavam 237s para 108 faixas; agora rodam doze de
#: cada vez, e o que sobra é sobretudo o `performs_track` por faixa.
#:
#: TRÊS, não seis, e a diferença é uma medição contra dois canais de verdade:
#:
#:     8d bollywood gaana   93s, 0 faixas   <- o portão de qualidade agindo
#:     8d fusion            67s, 1 -> 11
#:
#: Um canal que RENDE ZERO custa tempo igual, então o pior caso governa: 3 × 93s
#: ≈ 280s contra o teto de 300s do Lambda. A primeira versão pedia 40 canais
#: (~27 minutos) e seria morta no meio, perdendo o trabalho e deixando
#: reclamações penduradas.
#:
#: A cadência compensa o tamanho: de hora em hora são ~72 canais por dia contra
#: os 1.678 rasos — o corpus inteiro em ~23 dias, sem nunca chegar perto do
#: teto de tempo nem tocar as 100 buscas.
MAX_CHANNELS_PER_RUN = 3

#: Quão fundo ir no canal de um artista. `_harvest_one` usa 50 porque roda
#: dentro da requisição de alguém; aqui não há ninguém esperando, e é
#: literalmente onde vive o "mesmo com as 20, aquecer mais".
#:
#: Medido: 200 rende 108 faixas úteis num canal grande (o resto cai nos portões
#: de qualidade), contra 30 com o limite de 50 — 3,6× mais catálogo pelo mesmo
#: número de execuções.
MAX_TRACKS_PER_CHANNEL = 200


def shallow_channels(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """`(artistKey, channelId)` dos artistas rasos, mais raso primeiro.

    PURA, para que a escolha seja testável sem tocar no DynamoDB nem na rede —
    e é a escolha que decide se a varredura gasta bem.

    MAIS RASO PRIMEIRO porque é onde o ganho por unidade é maior: um artista de
    uma faixa vira uma estação; um de sete ganha alguns b-sides.
    """
    por_artista: collections.Counter[str] = collections.Counter()
    canal: dict[str, str] = {}
    for row in rows:
        key = str(row.get("artistKey") or "")
        if not key:
            continue
        por_artista[key] += 1
        if key not in canal:
            for c in row.get("candidates") or []:
                if c.get("channelId"):
                    canal[key] = str(c["channelId"])
                    break
    rasos = [
        (k, canal[k]) for k, n in por_artista.items()
        if n < SHALLOW_BELOW and k in canal
    ]
    rasos.sort(key=lambda pair: por_artista[pair[0]])
    return rasos


async def run_sweep() -> dict[str, int]:
    """Uma execução. Nunca levanta — uma varredura que quebra o agendador é
    pior que uma que não roda."""
    try:
        rows = await song_store.iter_all()
    except Exception as exc:  # noqa: BLE001
        log.warning("harvest_sweep_read_failed", error=str(exc)[:120])
        return {"considered": 0, "harvested": 0, "tracks": 0}

    # ⚠️ A FILA TEM DE ANDAR, E ELA NÃO ANDAVA. `shallow_channels` é pura de
    # propósito — não sabe o que já foi colhido — e cortar os
    # `MAX_CHANNELS_PER_RUN` primeiros ANTES de consultar a reclamação fazia a
    # varredura pegar sempre os mesmos três. Medido neste banco: 3 execuções
    # seguidas colheram ZERO, com 17 canais livres mais abaixo na lista.
    #
    # A reclamação (`claim_harvest`, dentro de `harvest_and_bank`) impede o
    # desperdício de cota, mas não faz o cursor avançar: quem avança é percorrer
    # a lista até juntar `MAX_CHANNELS_PER_RUN` que ainda rendam.
    #
    # ⚠️ E O TETO CONTINUA SENDO O DE COLHEITAS, não o de tentativas: o `break`
    # é por canal COLHIDO. Sem isso uma lista cheia de já-colhidos viraria uma
    # varredura sem fim.
    todos = shallow_channels(rows)
    colhidos = faixas = considerados = 0
    for artist_key, channel_id in todos:
        if colhidos >= MAX_CHANNELS_PER_RUN:
            break
        considerados += 1
        # `harvest_and_bank` carrega a reclamação entre contêineres, devolve-a
        # quando o canal rende zero, e semeia a atribuição sem a qual as linhas
        # ficam inalcançáveis. Nada disso se repete aqui — é por isso que ela
        # foi extraída em vez de copiada.
        got = await harvest_and_bank(
            channel_id, channel_title=artist_key, max_tracks=MAX_TRACKS_PER_CHANNEL
        )
        if got:
            colhidos += 1
            faixas += got

    # LINHAS, não chamadas — ver o docstring do módulo. E `considered` conta
    # quantos canais a varredura TENTOU, não quantos existiam: com a fila
    # andando, tentar 9 para colher 3 é o normal, e o número tem de mostrar
    # isso em vez de esconder atrás do teto.
    log.info(
        "harvest_sweep_done",
        considered=considerados, harvested=colhidos, tracks=faixas,
        na_fila=len(todos),
    )
    return {
        "considered": considerados,
        "harvested": colhidos,
        "tracks": faixas,
        "na_fila": len(todos),
    }


__all__ = ["MAX_CHANNELS_PER_RUN", "SHALLOW_BELOW", "run_sweep", "shallow_channels"]
