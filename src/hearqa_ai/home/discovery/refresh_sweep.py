"""Keep stored YouTube data fresh, because the policy requires it.

WHY THIS EXISTS
===============
YouTube's Developer Policies (§III.E.4) allow storing non-authorized API data
for "not longer than 30 calendar days", after which a client "must either
delete or refresh the stored data".

`HOME#SONG` rows store `videoId`, `title`, `artist`, `durationSeconds` and
`categoryId` — all YouTube API response fields — and they have **no TTL, by
design**. That design is right for correctness: a video id does not expire on a
clock, and freezing a resolution was a real bug this codebase already fixed. It
simply never engaged with the compliance clock, which is not about whether the
data is still accurate.

Measured before writing this: all 4,730 song rows were under 30 days old, the
oldest 10 days. So nothing is out of policy today — but `lastConfirmedAt` is
refreshed only when a song is WRITTEN (re-confirmed by a search), never when it
is READ from the index. A popular song served purely from cache therefore ages
indefinitely, and the corpus is only young because it is new.

WHY IT IS CHEAP, WHICH IS THE WHOLE REASON IT IS PRACTICAL
==========================================================
Revalidation is `videos.list`, which costs **1 unit per 50 ids** from the
10,000/day pool. `search.list` — the scarce resource, capped at 100 CALLS a day
and the binding constraint on the entire product — is never touched. The full
4,730-row corpus is ~95 units, about 1% of the non-search pool.

It also pays for itself: `videos.list` on a stored id is exactly how deleted,
private and region-blocked videos are detected. Today the station and karaoke
paths discover those only when a listener hits one.
"""

from __future__ import annotations

import time
from typing import Any

from hearqa_ai.home.discovery import song_key
from hearqa_ai.home.providers.youtube import enrich_videos
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import (
    delete_item,
    query_by_pk_with_sk_prefix,
    update_item,
)

log = get_logger(__name__)

# The policy ceiling is 30 days. Sweeping at 21 leaves nine days of slack for a
# tripped quota, a failed run, or a Lambda that did not fire — a sweep that only
# just meets the deadline is one bad night away from missing it.
REFRESH_AFTER_SECONDS = 21 * 24 * 3600

# `videos.list` accepts 50 ids per call, and that is exactly one quota unit.
BATCH = 50

# A bound on one run, so a sweep can never become the runaway process it is
# meant to prevent. At 1 unit per 50 ids this is 40 units — well inside the
# 10,000/day non-search pool, and enough for 2,000 rows per invocation.
MAX_BATCHES_PER_RUN = 40


def _newest_confirmation(row: dict[str, Any]) -> int:
    """The most recent `lastConfirmedAt` across a row's candidates."""
    newest = 0
    for candidate in row.get("candidates") or []:
        try:
            newest = max(newest, int(candidate.get("lastConfirmedAt") or 0))
        except (TypeError, ValueError):
            continue
    return newest


def _falta_metadado(row: dict[str, Any]) -> bool:
    """A linha está INCOMPLETA — falta o que só `videos.list` responde.

    ⚠️ IDADE NÃO É A ÚNICA RAZÃO PARA REVISITAR UMA LINHA, e tratá-la como se
    fosse deixou 5.166 linhas paradas para sempre. Medido no índice vivo:

        linhas sem `categoryId`:           5.198
          velhas o bastante (>21d):           32   <- as unicas que o sweep via
          RECENTES, e portanto INVISIVEIS:  5.166

    O log dizia `stale: 32` e o teto por execução é 2.000 — o sweep não estava
    limitado, estava CEGO. Uma linha gravada ontem sem categoria nunca
    envelhece o suficiente para ser corrigida, porque cada leitura re-carimba
    `lastConfirmedAt` e a mantém "fresca".

    `categoryId` e `channelId` vêm da MESMA resposta que a revalidação já paga,
    então preencher é de graça: nenhuma chamada a mais, nenhuma busca gasta.

    ⚠️ E ISTO NÃO JULGA NADA. A linha é revisitada para GANHAR o campo, nunca
    para ser descartada por não tê-lo — ver `refresh_row`, que só remove o que
    o `videos.list` deixou de devolver.
    """
    for c in row.get("candidates") or []:
        if not c.get("categoryId") or not c.get("channelId"):
            return True
    return False


async def find_stale(now: float | None = None) -> list[dict[str, Any]]:
    """Rows whose newest confirmation is older than the refresh window, OR
    whose metadata is incomplete.

    A row with NO timestamp at all counts as stale: it cannot be shown to be
    within policy, and "we don't know" is not a defence.
    """
    now = time.time() if now is None else now
    # `SCHEMA_PREFIX`, never a hand-written literal. A copied prefix goes stale
    # the moment the row schema is versioned, and a stale prefix returns zero
    # rows — indistinguishable from "nothing is stale", so the sweep would
    # quietly stop working. `test_song_key.py` caught exactly this in review.
    #
    # Not `song_store.iter_all()`, which reshapes rows and drops PK/SK: the
    # sweep needs the real keys to write back.
    rows = await query_by_pk_with_sk_prefix(
        song_key.SONG_PK, f"{song_key.SCHEMA_PREFIX}|"
    )
    cutoff = now - REFRESH_AFTER_SECONDS
    # ⚠️ A IDADE PRIMEIRO, e a lacuna depois: a revalidação é obrigação de
    # POLÍTICA (30 dias) e não pode ficar atrás de um backfill que é só
    # qualidade. Com o teto por execução, uma lista que começa pelas vencidas
    # garante que a conformidade nunca perde a vez.
    vencidas = [r for r in rows if _newest_confirmation(r) < cutoff]
    ja = {id(r) for r in vencidas}
    incompletas = [
        r for r in rows if id(r) not in ja and _falta_metadado(r)
    ]
    if incompletas:
        log.info(
            "refresh_incompletas", vencidas=len(vencidas), sem_metadado=len(incompletas)
        )
    return vencidas + incompletas


async def refresh_row(row: dict[str, Any], now: float | None = None) -> tuple[int, int]:
    """Revalidate one row's candidates. Returns (kept, dropped).

    A candidate still returned by `videos.list` is re-stamped. One that is
    ABSENT is deleted rather than kept: absence means the video is gone,
    private, or blocked everywhere, so keeping it serves a listener a dead
    playback — and deleting satisfies the policy's "delete or refresh" either
    way.
    """
    now = int(time.time() if now is None else now)
    candidates = row.get("candidates") or []
    ids = [str(c.get("videoId")) for c in candidates if c.get("videoId")]
    if not ids:
        return (0, 0)

    live = await enrich_videos(ids)
    if not live:
        # No key, tripped quota, or a network failure. DO NOT treat this as
        # "every video is dead" — that would empty the corpus on an outage.
        # Leaving the row untouched means it stays stale and is retried next
        # run, which is the safe direction.
        log.info("refresh_skipped_no_data", sk=row.get("SK"))
        return (len(candidates), 0)

    kept: list[dict[str, Any]] = []
    for candidate in candidates:
        vid = str(candidate.get("videoId") or "")
        if vid and vid in live:
            fresh = dict(candidate)
            fresh["lastConfirmedAt"] = now
            # Take the provider's current facts while we have them — this is
            # what makes the call a REFRESH rather than a liveness ping.
            # `channelId` RIDES ALONG FOR FREE, and it backfills the corpus.
            #
            # This sweep already calls `enrich_videos` on exactly the ids that
            # need it, and `channelId` is already in that response — it comes
            # in the `snippet` part the call pays for either way. So adding it
            # here backfills all 5,278 rows for ~106 units of the 10,000/day
            # pool, as a side effect of the compliance sweep that must run
            # regardless. No new job, no new quota, one field.
            #
            # What it unblocks: `harvest_channel` needs a channelId, and 78%
            # of banked artists have exactly one track. Asking for "2pac"
            # returns a queue of ONE; his channel holds 30, for 2 units.
            for field in ("durationSeconds", "categoryId", "channelId"):
                if live[vid].get(field):
                    fresh[field] = live[vid][field]
            # ⚠️ `viewCount` SEPARADO, e o motivo é o ZERO. O laço acima testa
            # verdade-falsidade, então um vídeo com zero view nunca seria
            # re-carimbado — e zero medido é evidência, não silêncio.
            #
            # ISTO BACKFILLA O CORPUS INTEIRO DE GRAÇA. Esta varredura já chama
            # `enrich_videos` exatamente nos ids que precisam, e `viewCount` já
            # vem na resposta (`statistics`, a mesma 1 unidade por 50 do balde
            # de 10.000). Sem esta linha, só as escritas NOVAS enxergam o campo
            # e as 16.677 linhas já gravadas ficam cegas para sempre — que é
            # exatamente o que aconteceu com `channelId` até alguém notar.
            if live[vid].get("viewCount") is not None:
                fresh["viewCount"] = live[vid]["viewCount"]
            kept.append(fresh)

    dropped = len(candidates) - len(kept)
    pk, sk = row["PK"], row["SK"]
    if kept:
        # PARTIAL WRITE, not a put. `HOME#SONG` has two writers (both apps), so
        # a whole-row overwrite would discard whatever the other one added
        # between our read and our write — the exact hazard `update_item`'s
        # docstring exists for.
        await update_item(
            pk,
            sk,
            update_expression="SET candidates = :c, refreshedAt = :r",
            expression_attribute_values={":c": kept, ":r": now},
        )
    else:
        # Every candidate is gone. The row names nothing playable, so it is
        # deleted outright — the policy's other permitted outcome.
        await delete_item(pk, sk)
    return (len(kept), dropped)


async def run_sweep(now: float | None = None) -> dict[str, int]:
    """Refresh what is stale, bounded. Safe to run repeatedly."""
    stale = await find_stale(now)
    if not stale:
        log.info("refresh_sweep_clean")
        return {"stale": 0, "refreshed": 0, "dropped": 0, "rows_deleted": 0}

    refreshed = dropped = rows_deleted = 0
    for row in stale[: MAX_BATCHES_PER_RUN * BATCH]:
        try:
            kept, gone = await refresh_row(row, now)
            refreshed += kept
            dropped += gone
            if kept == 0 and gone:
                rows_deleted += 1
        except Exception as exc:  # pragma: no cover — one bad row must not stop the sweep
            log.warning("refresh_row_failed", sk=row.get("SK"), error=str(exc))

    result = {
        "stale": len(stale),
        "refreshed": refreshed,
        "dropped": dropped,
        "rows_deleted": rows_deleted,
    }
    log.info("refresh_sweep_done", **result)
    return result
