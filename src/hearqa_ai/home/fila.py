"""Como a fila é MONTADA: reserva, espaçamento e as famosas na frente.

Substrato compartilhado por `_ordered` (a ordenação) e `_publica_o_parcial_cedo`
(o parcial dos 2,5s). Responde UMA pergunta: dadas as faixas candidatas, quais
entram na fila e com que espaçamento — não em que ordem tocam (ordenação) nem
quais existem (descoberta). Só aponta para `discovery/`, a camada de baixo; o
`_Batch` entra só sob `TYPE_CHECKING`, senão vira ciclo com `radio.py`.

Caixas do mapa (`docs/mapa/caixas.csv`): B7, O1, O2. Medições: `docs/decisoes-medidas.md §5.20`.
"""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearqa_ai.home.radio import _Batch

from hearqa_ai.home.discovery import (
    dedupe,
    fame,
    identity,
    musicas_do_pedido,
    policy,
)
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.home.taste import artist_of
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.sequencing import round_robin_by_key

log = get_logger(__name__)


#: Candidatos por vaga que o pedido traz: o sorteio só varia entre visitas se
#: houver mais candidatos que vagas (§5.20).
_CANDIDATOS_POR_VAGA = 5
_ANCHOR_SHARE = policy.ANCHOR_SHARE
def _spaced(
    pool: list[MediaEnvelope],
    limit: int,
    tail: list[str],
    *,
    anchor: str = "",
    score_of=None,
    rng: random.Random | None = None,
) -> list[MediaEnvelope]:
    """Rodízio por artista (caixa O1): um artista não pode dominar o lote.

    `anchor` nomeia o artista de uma estação DE artista: ele reserva uma fatia
    (`_ANCHOR_SHARE`) e o resto roda como sempre — reserva, nunca teto. `tail`
    é o artista que acabou de tocar, para o refil não abrir com ele.
    """
    # Dobrado por `artist_of`, não lido do canal: senão um VEVO e um "- Topic"
    # do mesmo artista contam como dois e o rodízio alterna entre eles.
    key_of = lambda env: identity.artist_key(artist_of(env))  # noqa: E731
    anchor_key = identity.artist_key(anchor or "")
    if not anchor_key:
        return round_robin_by_key(
            pool,
            key_fn=key_of,
            limit=limit,
            tail=[identity.artist_key(a) for a in tail if a],
            score_of=score_of,
            rng=rng,
        )

    # As vagas do próprio âncora também variam: um por faixa, com o mesmo
    # sorteio por banda — fatiar a ordem guardada servia os mesmos 5 sempre.
    mine = round_robin_by_key(
        [e for e in pool if key_of(e) == anchor_key],
        key_fn=lambda env: env.id,
        limit=limit,
        tail=[],
        score_of=score_of,
        rng=rng,
    )
    rest = [e for e in pool if key_of(e) != anchor_key]
    take = min(len(mine), max(1, int(limit * _ANCHOR_SHARE)))
    spread = round_robin_by_key(
        rest,
        key_fn=key_of,
        limit=max(0, limit - take),
        tail=[identity.artist_key(a) for a in tail if a],
        score_of=score_of,
        rng=rng,
    )

    # A reserva dos vizinhos é preferência, não teto que encurta: o que eles
    # não preenchem volta para o âncora (a intercalação abaixo mantém a mistura).
    if len(mine) > take and len(spread) < limit - take:
        take = min(len(mine), limit - len(spread))
    out: list[MediaEnvelope] = []
    anchored, others = mine[:take], list(spread)
    while anchored or others:
        if anchored:
            out.append(anchored.pop(0))
        if others:
            out.append(others.pop(0))
    return out[:limit]
#: Quantos candidatos o sorteio recebe, como fração do pedido (§5.20).
_RESERVA = 2.0
def _so_a_fama(vereditos: dict[str, str | None] | None):
    """`score_of` de TRÊS valores para o rodízio: famosa 1, sem veredito 0.5,
    funda 0. Abstenção fica no MEIO, nunca no chão (enka, qawwali e fado são o
    caso normal). Sem vereditos devolve `None` e o rodízio sorteia puro."""
    if not vereditos:
        return None

    def _score(env: MediaEnvelope) -> float:
        chave = fame.chave_de(env)
        v = vereditos.get(chave.sk) if chave else None
        return 1.0 if v == "famosa" else 0.0 if v == "funda" else 0.5

    return _score
def _so_as_famosas(
    servidas: list[MediaEnvelope],
    vereditos: dict[str, str | None] | None,
    limit: int,
) -> list[MediaEnvelope]:
    """As `famosa` primeiro; sem veredito completa; `funda` por último (caixa O2).

    Promove, nunca filtra — é o que mantém o app multicultural. A ordem DENTRO
    de cada grupo é a que `_spaced` já decidiu.

    ⚠️ ACIMA DO PISO, A `funda` NÃO ENTRA. Até 2026-11-22 o `[:limit]` do fim
    anexava o grupo `funda` sempre que as famosas não enchessem a fila — o
    comprimento mandava. O fundador inverteu: *"em casos dificeis podemos
    retornar menos de 20 musicas (...) mas o que trazer precisa ser famoso e
    sem repeticao"*. Então com `PISO_SERVIVEL` famosas na mão, uma fila mais
    curta é a resposta certa, e a `funda` fica de fora.

    ⚠️ A ABSTENÇÃO CONTINUA ENTRANDO. `sem` é "ninguém perguntou", e o grupo
    fica no MEIO — é a invariante que o C418 custou, e é o que mantém fado,
    enka e qawwali servíveis quando o juiz nunca rodou naquela cena. Só a
    `funda` (o juiz disse que NÃO é famosa) é que sai.
    """
    if not vereditos or not servidas:
        return servidas
    famosas: list[MediaEnvelope] = []
    sem: list[MediaEnvelope] = []
    fundas: list[MediaEnvelope] = []
    for env in servidas:
        chave = fame.chave_de(env)
        v = vereditos.get(chave.sk) if chave else None
        (famosas if v == "famosa" else fundas if v == "funda" else sem).append(env)
    if len(famosas) >= limit:
        return famosas[:limit]
    if len(famosas) >= policy.PISO_SERVIVEL:
        return (famosas + sem)[:limit]
    return (famosas + sem + fundas)[:limit]
async def _publica_as_famosas(
    b: "_Batch",
    candidatas: list[MediaEnvelope],
    *,
    limit: int,
    anchor: str,
    motivo: str,
) -> None:
    """Publica em `b.parcial` o melhor-até-agora, com as famosas na frente.

    É o que o ouvinte recebe quando o prazo de 2,5s vence. Ganho, nunca portão:
    sem vereditos publica o pool espaçado. A condição de QUANDO publicar é do
    chamador; `motivo` vai para o log.
    """
    if b.parcial is None:
        return
    try:
        vereditos = await fame.vereditos_do_banco(candidatas)
    except Exception as exc:  # noqa: BLE001 - sem vereditos, publica cru
        log.info(
            "radio_vereditos_indisponiveis", motivo=motivo,
            error=type(exc).__name__,
        )
        vereditos = {}
    b.parcial[:] = _so_as_famosas(
        _spaced(
            candidatas, _com_reserva(limit), [], anchor=anchor,
            score_of=_so_a_fama(vereditos),
        ),
        vereditos,
        _com_reserva(limit),
    )
def _com_reserva(limit: int) -> int:
    """Quantos candidatos ordenar para entregar `limit`: `limit × _RESERVA`.

    Os filtros que rodam DEPOIS do espaçamento comem a folga, não a fila; sem
    reserva uma fila de 20 saía com 16 com material sobrando (§5.20). O teto
    mantém o trabalho proporcional ao pedido numa rota de 2,5s.
    """
    return max(limit, int(limit * _RESERVA))
async def _com_as_famosas(
    b: "_Batch", pool: list[MediaEnvelope], limit: int
) -> list[MediaEnvelope]:
    """As músicas que respondem ESTE pedido, na frente do pool (caixa B7).

    Lê o top do PEDIDO (não um rótulo global) pelo texto que o ouvinte digitou,
    acrescenta na frente e nunca substitui. O que acha também vai para
    `b.shareable`, para o pool guardado crescer. Zero YouTube.
    """
    # O pedido do usuário, e o `seed` só como reserva: `b.seed` já passou por
    # normalizações que servem à busca e podem destruir a frase (§5.20).
    pedido = (b.pedido or b.seed or "").strip()
    if not pedido:
        return pool
    try:
        do_pedido = await musicas_do_pedido.do_banco(
            pedido, limite=limit * _CANDIDATOS_POR_VAGA
        )
    except Exception as exc:  # noqa: BLE001 - a cadeia segue no pool
        log.info("radio_musicas_do_pedido_falhou", error=type(exc).__name__)
        return pool
    if not do_pedido:
        return pool
    ja = {e.id for e in pool}
    novas = [e for e in do_pedido if e.id not in ja]
    if not novas:
        return pool
    b.do_pedido.update(e.id for e in do_pedido if e.id)
    # Mesma dedupe do fan-out, e nunca o histórico do ouvinte: o pool é
    # cross-user, e misturar os dois o encolheria a cada refil.
    for env in do_pedido:
        if not dedupe.e_duplicata(env, b.shared_seen, b.shared_keys):
            b.shareable.append(env)
    log.info(
        "radio_pool_com_as_do_pedido",
        pedido=pedido[:40], antes=len(pool), acrescentadas=len(novas),
        para_o_pool=len(b.shareable),
    )
    return novas + pool
