"""Quanto ler do banco, quanto colher e quanto buscar — para ESTE pedido."""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil

OVERSHOOT = 10

TRACKS_PER_HARVEST = 22

#: Faixas que uma busca rende. É `_PER_SEED_LIMIT`, o mesmo teto que o fan-out
#: já usa por semente.
TRACKS_PER_SEARCH = 25

#: Quantos canais colher por requisição. 4 x 2 unidades = 8 do balde de 10.000
#: — praticamente nada, e é por isso que a colheita nunca precisa competir.
HARVEST_MAX = 4

HARVEST_POR_RODADA = 2

#: Quando a busca acabou, o balde barato ganha folga: não há mais nada
#: disputando a latência da requisição.
HARVEST_WHEN_BROKE = 6

MIN_DISCOVERY = 1

#: Teto de buscas por requisição. É `_MAX_SEED_SET`, inalterado.
MAX_SEARCHES = 4

INTERACTIVE_RESERVE = 20


@dataclass(frozen=True, slots=True)
class Plan:
    """Quanto cada fonte deve produzir nesta requisição."""

    #: Faixas a ler do índice.
    from_index: int

    #: Chamadas de `search.list` a gastar — do balde de 100/dia.
    searches: int

    #: Canais a colher — do balde de 10.000/dia.
    harvests: int

    #: Por que este plano. Vai para o log: sem isso, um plano estranho em
    #: produção não tem como ser explicado depois.
    reason: str


def plan_for(
    *,
    limit: int,
    hits: int,
    searches_left: int,
    interactive: bool = True,
    faltam_famosos: int | None = None,
    alvos_do_pedido: int | None = None,
) -> Plan:
    """O plano para um pedido, dado o que o banco cobre e a cota que resta."""
    alvo = max(0, limit) * OVERSHOOT
    if alvos_do_pedido is not None:
        alvo = min(alvo, max(0, alvos_do_pedido))
    do_indice = min(max(0, hits), alvo) if alvo else max(0, hits)
    falta = max(0, alvo - do_indice)

    if faltam_famosos:
        falta = max(falta, max(0, faltam_famosos) * OVERSHOOT)

    piso_por_fama = min(max(0, faltam_famosos or 0), MAX_SEARCHES)

    reserva = 0 if interactive else INTERACTIVE_RESERVE
    disponivel = max(0, searches_left - reserva)
    if disponivel <= 0:
        return Plan(
            from_index=max(0, hits),
            searches=0,
            harvests=HARVEST_WHEN_BROKE,
            reason="quota_exhausted",
        )

    harvests = (
        min(HARVEST_MAX, ceil(falta / TRACKS_PER_HARVEST))
        if falta
        else MIN_DISCOVERY
    )

    entregaveis = min(harvests, HARVEST_POR_RODADA)
    apos_colheita = max(0, falta - entregaveis * TRACKS_PER_HARVEST)
    searches = ceil(apos_colheita / TRACKS_PER_SEARCH) if apos_colheita else 0

    if falta:
        searches = max(MIN_DISCOVERY, searches)

    # O piso de FAMA entra DEPOIS da subtração da colheita — ver a nota acima.
    # É ele que faz "faltam 10 famosas" comprar mais que "faltam 1".
    searches = max(searches, piso_por_fama)

    if do_indice == 0 and falta:
        searches = max(searches, MAX_SEARCHES)
    searches = min(searches, MAX_SEARCHES, disponivel)

    if falta == 0:
        motivo = "index_rich"
    elif do_indice == 0:
        motivo = "cold"
    else:
        motivo = "topping_up"

    return Plan(
        from_index=do_indice, searches=searches, harvests=harvests, reason=motivo
    )


__all__ = [
    "HARVEST_MAX",
    "HARVEST_WHEN_BROKE",
    "MAX_SEARCHES",
    "MIN_DISCOVERY",
    "OVERSHOOT",
    "TRACKS_PER_HARVEST",
    "TRACKS_PER_SEARCH",
    "Plan",
    "plan_for",
]
