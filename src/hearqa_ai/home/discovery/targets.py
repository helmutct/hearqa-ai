"""Transforma um pedido do usuário numa lista de músicas NOMEADAS.

O CASAMENTO QUE FALTAVA
=======================
As duas metades existem há tempos e nunca se conheceram:

    QUEM toca isto?     `seeds.artists_for_genre` — escada de 6 degraus, até
                        100 nomes, grátis
    QUAIS são os hits?  `lastfm.artist_top_tracks` — 30 por artista, cacheado
                        7 dias, sem cota

`artist_top_tracks` é chamada em doze lugares do código, e nas doze como DICA
DE ORDENAÇÃO. Nenhuma como lista de alvos. É esse o buraco, e ele estava a três
linhas de distância.

POR QUE ISTO COBRE PEDIDOS INFINITOS
====================================
Medido, e é o que garante que o mecanismo não é ajustado a um gênero. O Last.fm
falha em nomear CENAS, e o modelo cobre exatamente esse buraco:

    pedido                      lastfm  modelo
    "jazz"                          10       8
    "musica pra correr"              0       8   <- só o modelo
    "musica pra relaxar"             0       8   <- só o modelo
    "rock alternativo anos 90"       0       8   <- só o modelo
    "enka"                          10       0   <- só o Last.fm
    "como fazer bolo"                0       0   <- recusa correta

Juntos cobrem 13 de 14 tipos de pedido testados, e o 14º é a recusa que deve
acontecer. E o Last.fm NUNCA falha na segunda metade — 30 hits para Hans
Zimmer, Amália Rodrigues, 氷川きよし e Luiz Gonzaga igualmente.

Então qualquer coisa que o usuário digite vira uma lista de artistas (tag OU
modelo), e todo artista vira uma lista de músicas nomeadas. Nenhum pedido fica
sem alvo, e nenhum caso precisa de tratamento próprio.

CUSTO: ZERO UNIDADES DO YOUTUBE
===============================
Uma chamada de tag (cacheada 7 dias) mais N de top-tracks (idem), todas em
paralelo. 20 artistas × 30 = 600 alvos; 100 artistas × 30 = 3.000.

⚠️ QUEM SE CALA É A FONTE, NUNCA O APP — e confundir os dois foi o que levou
uma sessão inteira a concluir "esta cena tem pouca música boa" a partir de um
provedor calado. O produto NUNCA se abstém: ele entrega 20 músicas famosas
para qualquer pedido, e quando uma fonte não sabe, a cadeia continua nas
outras. Abaixo, "abstenção" descreve só o que o Last.fm faz.

⚠️ ABSTENÇÃO DA FONTE, NUNCA FILTRO. Um artista que o Last.fm não conhece contribui zero
alvos — e continua na lista de artistas, alcançável pela busca por nome puro. É
a mesma regra que `_from_banked_names` e `fame_tables` já documentam, e é o que
protege forró, enka e fado. Um artista sem tabela não é um artista rejeitado.
"""

from __future__ import annotations

import asyncio

from hearqa_ai.home.discovery import target
from hearqa_ai.home.discovery.target import Target
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantos hits pedir por artista.
#:
#: ⚠️ TRINTA, E DELIBERADAMENTE MENOS QUE `TOP_TRACKS_FETCH_LIMIT` (200) — as
#: duas perguntas precisam de profundidades diferentes.
#:
#: A tabela cacheada é funda porque a pergunta "esta gravação é famosa?" precisa
#: alcançar o rank 76 (Elvis / "My Way"). Esta lista é outra coisa: são os ALVOS
#: que a descoberta vai comprar, e comprar o rank 150 de um artista não é o que
#: o plano quer — ele pede as músicas famosas de MUITOS artistas, não a cauda de
#: poucos.
#:
#: O custo de confundir as duas é medido: 12 artistas × 200 são 2.400 alvos por
#: lote, que `coverage.measure` resolve em 24 `BatchGet` em vez de 4 — num
#: caminho com prazo, por alvos que não deveriam ser comprados.
#:
#: A leitura continua sendo a mesma linha compartilhada e funda; só o corte é
#: mais curto aqui. `artist_top_tracks` já fatia por `limit` no retorno.
_HITS_POR_ARTISTA = 30


async def targets_da_cena(
    cena: str, *, tag_top_tracks, limite: int = 100
) -> list[Target]:
    """Os alvos que a CENA nomeia — as músicas, não os artistas.

    ⚠️ A PERGUNTA QUE `targets_for` NÃO FAZ. Aquela parte de artistas e pede as
    melhores DE CADA UM, o que é sempre relativo: o topo de um artista pequeno
    pontua 100% de si mesmo. `tag.gettoptracks` compara dentro da cena, que é a
    pergunta do produto — "quem gosta de enka reconhece esta música?".

    ⚠️ E ISTO EXISTE PORQUE O BANCO NÃO SABIA O QUE PROCURAR. Medido, das 100
    músicas canônicas de cada cena o índice tinha:

        enka       1 de 100        qawwali   3 de 100
        maracatu   1 de  86        jazz     15 de 100

    Não é que a colheita traga lixo — ela nunca soube que essas músicas
    existiam, porque busca por ARTISTA e o artista certo entrega a discografia
    inteira (91 faixas de Falamansa, 2 famosas).

    ⚠️ `rank` É A POSIÇÃO NA CENA, e não no artista. A diferença é o ponto
    inteiro desta função, e quem lê `Target.rank` precisa saber de onde ele
    veio — é para isso que `source` existe.

    ⚠️ QUEM SE CALA É A FONTE, E NUNCA O APP. Uma cena que o Last.fm não
    cataloga contribui zero alvos aqui — e a cadeia SEGUE: os alvos por artista
    valem, a busca por nome vale, e a colheita vale. O produto entrega 20
    músicas famosas para QUALQUER pedido, inclusive um que não é tag de coisa
    alguma; verificado, "musica pra dormir" e "funk anos 2000" saem com 20.
    Nenhuma linha deste módulo pode ser lida como permissão para entregar menos.

    ⚠️ E JAMAIS COMO FILTRO. Medido, a tag reconhece 18 de 20 faixas numa fila
    de `new wave` e 1 de 20 em `qawwali`, e não lista "Georgia on My Mind" nem
    "Summertime". Usar isto para CORTAR esvaziaria as cenas de nicho — o
    filtro que este produto já pagou para aprender a não fazer.
    """
    cena = (cena or "").strip()
    if not cena:
        return []
    try:
        faixas = await tag_top_tracks(cena, limit=limite)
    except Exception:  # noqa: BLE001 - sem cena, os alvos de artista bastam
        return []

    alvos = [
        Target(artist=artista, title=titulo, rank=i, source="cena")
        for i, (artista, titulo) in enumerate(faixas)
        if artista and titulo
    ]
    alvos = target.dedupe(alvos)
    log.info(
        "targets_da_cena",
        cena=cena[:40], alvos=len(alvos),
        artistas=len({a.artist for a in alvos}),
    )
    return alvos


async def targets_for(
    artistas: list[str],
    *,
    source: str,
    artist_top_tracks,
    hits_por_artista: int = _HITS_POR_ARTISTA,
) -> list[Target]:
    """Os alvos nomeados destes artistas, em ordem de fama dentro de cada um.

    `artist_top_tracks` é RECEBIDA em vez de importada, pelo mesmo motivo que
    `seeds.artists_for_genre` documenta: importá-la criaria um segundo lugar
    onde ela pode ser substituída, e um teste que troca a de `radio` continuaria
    vendo a rede de verdade por aqui. Um ponto de substituição, o de sempre.

    `source` diz de qual degrau da escada estes artistas vieram. Sem isso, uma
    queda de qualidade não tem como ser atribuída — e a escada tem seis degraus.
    """
    nomes = [a.strip() for a in artistas if a and a.strip()]
    if not nomes:
        return []

    async def _hits(nome: str) -> tuple[str, list[str]]:
        try:
            return nome, await artist_top_tracks(nome, limit=hits_por_artista)
        except Exception:  # noqa: BLE001 - um artista falho não custa os outros
            return nome, []

    # PARALELO, e não é otimização: são N leituras independentes de uma linha
    # cacheada. Em série, 20 artistas custariam 20 rodadas de latência dentro de
    # um caminho que tem 2,5s para a fila inteira.
    resultados = await asyncio.gather(*(_hits(n) for n in nomes))

    alvos: list[Target] = []
    sem_tabela = 0
    for nome, hits in resultados:
        if not hits:
            sem_tabela += 1
            continue
        for i, titulo in enumerate(hits):
            alvos.append(
                Target(artist=nome, title=titulo, rank=i, source=source)
            )

    alvos = target.dedupe(alvos)
    log.info(
        "targets_built",
        source=source,
        artistas=len(nomes),
        sem_tabela=sem_tabela,
        alvos=len(alvos),
    )
    return alvos


__all__ = ["targets_for"]
