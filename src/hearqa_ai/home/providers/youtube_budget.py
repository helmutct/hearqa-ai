"""An account-wide budget for YouTube quota, spent BEFORE the API is called.

THE PROBLEM THIS SOLVES
=======================
YouTube grants 10,000 units a day per Google Cloud project — not per user, per
project — and a `search.list` costs 100 (plus 1 to enrich). So the entire
product gets about **99 uncached searches a day**, and when they are gone music
stops working for everyone until midnight Pacific. This has happened.

Two mechanisms existed and neither could prevent it:

  * `youtube._quota_tripped_until` is a CIRCUIT BREAKER — it reacts to a 429
    that has already been returned, which is to say after the quota is already
    spent. It stops the thrashing; it cannot stop the exhaustion.

  * `party/router._SEARCH_DAILY_CAP = 400` is a per-IP counter in a MODULE
    GLOBAL. Two problems, each fatal on its own. It permits one IP to spend
    400 x 101 = 40,400 units, four times the whole day's grant. And a Lambda
    module global is per-CONTAINER: N warm containers mean N x 400, and a cold
    start resets it to zero.

So nothing in the system knew how much of the day's budget was left.

WHAT THIS DOES
==============
One shared counter in DynamoDB, incremented atomically before a call that would
spend quota, and checked against a reserve. When the reserve is gone, callers
that can degrade (radio refills, background revalidation) are refused while the
ones a user is waiting on still get through.

⚠️ ESTE CONTADOR É SÓ DA BUSCA, E A COLHEITA NÃO PASSA POR ELE. Verificado:
`try_spend` tem UM chamador em todo o repositório, `search_youtube`;
`list_channel_uploads` — o caminho da colheita — não o chama. E está certo
assim, porque são baldes DIFERENTES do Google:

    search.list            100 unidades, de um balde de ~100 CHAMADAS/dia
    playlistItems/videos     1 unidade,  de um balde de 10.000 unidades/dia

Cobrar a colheita deste contador desligaria o caminho barato exatamente no dia
em que ele é a única coisa que resta — que é o oposto do que o produto precisa.
`plan.py` já enuncia a regra ("a colheita CONTINUA — é o balde de 10.000, que a
busca nunca tocou"); este arquivo dizia o contrário em três lugares.

    PK = HOME#YTBUDGET   SK = <YYYY-MM-DD in America/Los_Angeles>

The date key is Pacific because that is when Google resets the grant; using UTC
would refuse calls for up to eight hours after the budget actually refilled, and
allow spending eight hours before it did.

The row expires on its own (`ttl`), so no cleanup job exists to forget.

WHY A RESERVE RATHER THAN A HARD CAP
====================================
A hard cap at 10,000 fails the wrong way: the last user of the day gets an
error, and the FIRST user of a busy morning can still burn the entire budget on
background refills before anybody sings. The reserve inverts that — background
work is refused while there is still budget left for someone who is actually
waiting, which is the only spend that a person can perceive.

NEVER RAISES
============
Every failure — DynamoDB down, throttled, malformed row — resolves to "allow".
A budget guard that blocked search because its own bookkeeping broke would turn
a storage blip into the outage it exists to prevent.
"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, update_item

log = get_logger(__name__)

_PK = "HOME#YTBUDGET"

# THE UNIT OF SCARCITY IS A SEARCH CALL, NOT A "UNIT".
#
# This file used to model `DAILY_UNITS = 10_000` with `SEARCH_UNITS = 101`,
# i.e. "a search costs 100 units of a 10,000 pool, plus 1 to enrich". That is
# the widely-repeated model and it is WRONG. Google's own quota table says, in
# these words:
#
#     "The search.list and videos.insert methods have their own quota
#      buckets. Each of these methods has a default daily limit of 100 per
#      day. The quota cost is 1 per call."
#
# and the allocation is stated as "100 search.list calls, 100 videos.insert
# calls, and 10,000 units per day combined for all other endpoints".
#
# The old arithmetic landed on the right CEILING by coincidence
# (10,000 ÷ 101 ≈ 99 searches, versus the true hard cap of 100), which is why
# it survived. But it got the MECHANISM wrong in a way that matters:
# it made `videos.list` enrichment compete with search, when enrichment is
# actually drawn from a completely separate 10,000-unit pool that search never
# touches. Any code that rations enrichment to protect search is rationing the
# wrong resource.
#
# Beware of "proving" this from our own numbers: the DynamoDB row this module
# writes is OUR bookkeeping, not Google's meter, so a day showing 18,887
# "units" only proves we charged ourselves 101 per search 187 times. It says
# nothing about Google's accounting. (I made exactly that mistake.)
DAILY_SEARCHES = 100

# One `search.list` call. Kept as a named constant rather than a literal 1 so
# the budget row stays a count of CALLS and reads honestly.
SEARCH_UNITS = 1

# Retained under its old name so callers and the prewarm script keep working;
# it now means "the daily search-call allowance".
DAILY_UNITS = DAILY_SEARCHES

# Below this many SEARCHES remaining, only work a user is WAITING on may spend.
#
# 20 searches held back. Sized from the failure it prevents rather than tuned:
# a party arriving in the evening, after a day of background refills, must
# still be able to find the songs it wants to sing. Um refil de rádio pode
# servir um pool levemente velho; um convidado digitando o título de uma música
# não pode receber outra coisa.
#
# ⚠️ A COLHEITA NÃO ENTRA NESTA CONTA — ela não gasta deste balde (ver o
# docstring do módulo).
#
# Was 2,000 under the old units model — the SAME 20 searches, since that model
# charged 101 per search. The reserve is unchanged in real terms.
INTERACTIVE_RESERVE = 20


def _reserva() -> int:
    """Quantas buscas ficam guardadas para quem está esperando.

    ⚠️ ZERO NA CHAVE DE DESENVOLVIMENTO, e a regra é do fundador: **100% da
    cota de dev, 80% da de produção**. A chave de dev vive noutro projeto do
    Google, com o próprio balde de 100 buscas/dia — e ele é `use-it-or-lose-it`:
    o que não se gastar hoje some à meia-noite do Pacífico. Guardar reserva
    nela é jogar fora cota que não protege ninguém, porque não há usuário
    esperando numa máquina de desenvolvimento.

    Em produção a reserva fica: 20 de 100 é exatamente os 80% que a regra
    autoriza para trabalho de fundo, e os 20 restantes são o convidado que
    digita o título de uma música e não pode receber outra coisa.
    """
    if get_settings().service_environment == "prod":
        return INTERACTIVE_RESERVE
    return 0

# Rows are per-day and worthless after it. Two days of TTL so a clock skew or a
# late-night party never reads a row that has just been reaped.
_TTL_SECONDS = 2 * 24 * 3600

# Emit a spend line at every 10% of the daily grant — frequent enough to see a
# trend within an hour, rare enough not to log once per search.
#
# `max(1, ...)` because the grant is now 100 rather than 10,000: an integer
# divide that reaches 0 would make `total % _LOG_EVERY` a ZeroDivisionError on
# the very first search of the day.
_LOG_EVERY = max(1, DAILY_UNITS // 10)

# Google resets the grant at midnight Pacific.
_PACIFIC_OFFSET = timedelta(hours=-8)


def _grant_id() -> str:
    """Which grant this counter tracks. THE QUOTA BELONGS TO A KEY, NOT TO US.

    The 10,000 units/day are granted per GCP PROJECT, and the dev key lives in
    a different project with its own independent grant. A counter keyed only on
    the date therefore describes two unrelated grants as if they were one.

    That is not theoretical. Measured 2026-08-07 while warming the catalogue
    before a party: production had spent its day, the shared row read 26,665,
    and `try_spend` then refused every DEV-key search too. The warm-up ran to
    completion reporting songs "banked" and wrote **zero rows** — YouTube was
    never called. A whole night of use-it-or-lose-it dev quota was spent on
    nothing, and the report said it worked.

    A short fingerprint of the key is enough to separate the grants and keeps
    no secret material in DynamoDB (the key itself must never be stored).
    Falls back to a literal when no key is configured, so a keyless local run
    still shares one coherent row rather than crashing.

    ⚠️ LÊ A MESMA FUNÇÃO QUE BUSCA, e isto é a correção de uma IRMÃ silenciosa.
    Isto fazia `get_settings().youtube_api_key` enquanto `youtube._api_key()`
    preferia `os.environ` — duas respostas para "qual chave?". Hoje coincidiam
    por acaso (as duas fontes tinham o mesmo valor), e no instante em que a
    RESERVA entrou em cena passariam a divergir: o contador registaria gastos
    no balde da principal enquanto a busca consumia o da reserva, e nenhuma das
    duas teria um número verdadeiro.

    É exatamente o incidente que o parágrafo acima descreve, pela outra ponta
    (`decisoes-medidas §4.79`).
    """
    from hearqa_ai.home.providers.youtube import _api_key

    key = _api_key() or ""
    if not key:
        return "nokey"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def _today_key() -> str:
    """The row this spend belongs to: which grant, and which of its days.

    Deliberately a fixed offset rather than a tz database lookup: the error
    during a DST changeover is one hour at the boundary of a 24-hour window,
    which costs at most a few refused background calls, while a missing tzdata
    in a slim Lambda image would be an import error on the hot path.
    """
    day = (datetime.now(UTC) + _PACIFIC_OFFSET).strftime("%Y-%m-%d")
    # `v2` MIGRATES THE SCALE, and is not cosmetic.
    #
    # Rows written before this change count in the old "units" scale, where a
    # search cost 101 of a 10,000 grant — today's live row already held 4,747.
    # Read against the corrected grant of 100 SEARCHES, any such row is
    # instantly and hugely over budget, so every search would be refused until
    # midnight Pacific: music down, for hours, for everyone.
    #
    # Changing the key means the new scale starts on a fresh row. The stale
    # rows are simply never read again and expire on their existing 2-day TTL.
    return f"{day}#v2#{_grant_id()}"


async def spent_today() -> int:
    """Units spent so far today. 0 when unknown — see the never-raises rule."""
    try:
        row = await get_item(_PK, _today_key())
    except Exception as exc:
        log.warning("yt_budget_read_failed", error=str(exc)[:120])
        return 0
    if not row:
        return 0
    try:
        return int(row.get("units") or 0)
    except (TypeError, ValueError):
        return 0


async def remaining_today() -> int:
    return max(0, DAILY_UNITS - await spent_today())


async def try_spend(units: int = SEARCH_UNITS, *, interactive: bool) -> bool:
    """Claim `units` of today's budget. True when the caller may proceed.

    `interactive` means a person is waiting on this result — a guest typing a
    song title, a room asking for a menu. Those may spend into the reserve.
    Everything else (radio refills, prewarm, background revalidation) is
    refused once the reserve is reached, so the budget that remains belongs to
    somebody who would notice its absence.

    ⚠️ A COLHEITA NÃO CHEGA AQUI, e citá-la nesta lista era falso: ela usa
    `playlistItems`, de outro balde. Ver o docstring do módulo.

    Increments FIRST and compares after. Two containers racing must not both
    read "enough left" and both spend; `ADD` is atomic and returns the new
    total, so the loser sees the higher number and backs off. The cost of that
    ordering is that a refused caller has still incremented the counter, which
    overstates spend slightly under contention — the safe direction, since it
    can only make the guard more conservative.
    """
    try:
        row = await update_item(
            _PK,
            _today_key(),
            update_expression="ADD #u :n SET #t = :ttl",
            expression_attribute_names={"#u": "units", "#t": "ttl"},
            expression_attribute_values={
                ":n": int(units),
                ":ttl": int(time.time()) + _TTL_SECONDS,
            },
        )
    except Exception as exc:
        log.warning("yt_budget_write_failed", error=str(exc)[:120])
        return True

    try:
        total = int((row or {}).get("units") or 0)
    except (TypeError, ValueError):
        return True

    floor = 0 if interactive else _reserva()
    if total > DAILY_UNITS - floor:
        # ⚠️ DEVOLVE O QUE NÃO GASTOU, e sem isto o contador vira bola de neve.
        #
        # O incremento vem ANTES da comparação de propósito — é o que faz dois
        # contêineres em corrida não gastarem os dois (ver o docstring). Mas
        # uma chamada RECUSADA não tocou a API, e cobrá-la faz o contador subir
        # a cada recusa: uma vez estourado, toda tentativa seguinte o empurra
        # mais para cima e ele nunca mais volta abaixo do teto até a virada do
        # dia.
        #
        # MEDIDO em produção: o contador marcava **422 de 100** enquanto uma
        # chamada direta ao Google respondia **HTTP 200 com resultados**. A
        # cota real não tinha acabado; a nossa contabilidade é que havia
        # estourado, e o app se autobloqueava — servindo estação degradada com
        # busca disponível.
        #
        # E a devolução é segura na direção certa: se ela falhar, o contador
        # fica como estava (conservador), nunca mais permissivo.
        try:
            await update_item(
                _PK,
                _today_key(),
                update_expression="ADD #u :n",
                expression_attribute_names={"#u": "units"},
                expression_attribute_values={":n": -int(units)},
            )
        except Exception as exc:  # noqa: BLE001 - devolver e' melhor-esforco
            log.warning("yt_budget_refund_failed", error=str(exc)[:120])
        log.warning(
            "yt_budget_exhausted",
            spent=total - units,
            of=DAILY_UNITS,
            interactive=interactive,
            reserve=floor,
        )
        # ⚠️ A RESERVA ENTRA AQUI, e só aqui: no instante em que o balde desta
        # chave acaba de verdade.
        #
        # A outra chave vive noutro projeto Google, logo tem o SEU balde de
        # 100 buscas/dia. Então isto não é "cota maior" — é um segundo dia de
        # busca, e por isso só se toca nele depois de gastar o primeiro.
        #
        # Uma única nova tentativa, contra o balde da outra chave: `_grant_id()`
        # passa a devolver o fingerprint dela, então `_today_key()` aponta para
        # OUTRA LINHA e a contagem recomeça do zero para o grant certo. Sem
        # recursão — se a reserva também estiver esgotada, cai no `return False`
        # de dentro e acabou (`decisoes-medidas §4.79`).
        from hearqa_ai.home.providers import youtube

        if not youtube.reserva_ativa() and youtube._chave_reserva():
            youtube.usar_reserva(True)
            return await try_spend(units, interactive=interactive)
        return False

    # REPORT THE RUNNING TOTAL, not just the exhaustion.
    #
    # `spent_today` / `remaining_today` existed with ZERO callers, so nothing
    # could observe the one resource that actually caps this product — the
    # first sign of trouble was the app degrading. `try_spend` already holds
    # the atomic total, so the number is free here; emitting it turns quota
    # into something a dashboard can watch rather than something you discover.
    #
    # Logged at every 10% of the day's grant so a busy hour is a handful of
    # lines, not one per search.
    if total // _LOG_EVERY != (total - units) // _LOG_EVERY:
        log.info(
            "yt_budget_spent",
            spent=total,
            of=DAILY_UNITS,
            remaining=max(0, DAILY_UNITS - total),
            searches_left=max(0, DAILY_UNITS - total),
        )
    return True

__all__ = [
    "DAILY_UNITS",
    "INTERACTIVE_RESERVE",
    "SEARCH_UNITS",
    "remaining_today",
    "spent_today",
    "try_spend",
]
