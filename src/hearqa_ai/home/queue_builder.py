"""A fila da PRIMEIRA música — do banco, sem buscar, para o som começar já.

⚠️ ESTA NÃO É A FILA FINAL, e confundir as duas custou quatro diagnósticos.

`/play` tem `QUEUE_DEADLINE_S = 2.5` para a primeira faixa, e uma busca no
YouTube não cabe nesse prazo. Então aqui a fila sai só do que já está guardado
(`no_spend=True`). O cliente chama `/radio` em seguida — essa busca, e a fila
dela SUBSTITUI esta.

Quem mede a estação tem de rodar as duas: medir só esta é medir o BANCO, não o
produto. É o que `scripts/rastro.py` documenta na rodada 0 × rodada 1.
"""

from __future__ import annotations

import asyncio

from hearqa_ai.home.discovery.funil import Funil, passo
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

QUEUE_TARGET = 20

QUEUE_DEADLINE_S = 2.5


async def queue_for(
    user_sub: str,
    *,
    seed: str,
    genre: bool,
    exclude: list[str] | None = None,
    country: str | None = None,
    lang: str | None = None,
    background_capable: bool = False,
    limit: int = QUEUE_TARGET,
    funil: Funil | None = None,
) -> list[MediaEnvelope]:
    """Tracks to play after the current one. Never raises, never blocks long."""
    if not seed.strip() or not user_sub:
        return []

    from hearqa_ai.home.radio import build_radio_batch

    parcial: list[MediaEnvelope] = []
    try:
        items = await asyncio.wait_for(
            build_radio_batch(
                user_sub,
                seed,
                country=country,
                lang=lang,
                limit=limit,
                exclude=list(exclude or []),
                genre=genre,
                background_capable=background_capable,
                funil=funil,
                # Só o banco, sem gastar busca — é o que caber nos 2,5s.
                # Ver o docstring do módulo: a fila que BUSCA é a de `/radio`,
                # e ela substitui esta.
                no_spend=True,
                parcial=parcial,
            ),
            timeout=QUEUE_DEADLINE_S,
        )
    except (TimeoutError, asyncio.TimeoutError):
        if funil is not None:
            funil.anota("Z", prazo_venceu=True, parcial=len(parcial))
        items = list(parcial)
        log.info(
            "play_queue_timeout", seed=seed[:40], parcial=len(items),
        )
    except Exception as exc:  # noqa: BLE001 - a queue must never cost the play
        log.warning("play_queue_failed", seed=seed[:40], error=str(exc)[:120])
        return []

    banned = set(exclude or [])
    antes_do_banned = list(items)
    if banned:
        items = [e for e in items if e.id not in banned]
    passo(funil, "F1a", antes_do_banned, items, motivo="ja_tocou")

    antes_do_corte = list(items)
    items = items[:limit]
    passo(funil, "Z", antes_do_corte, items, motivo="corte")

    if not items:
        # LOUD ON PURPOSE. Every one of the five historical failures was
        # silent, which is why the bug survived being fixed repeatedly. An
        # empty queue is now a searchable event with the seed that produced it.
        log.warning("play_queue_empty", seed=seed[:40], genre=genre)
    return items


async def seed_for(
    envelope: MediaEnvelope | None, *, query: str, station: str
) -> tuple[str, bool]:
    """What to build the queue FROM, and whether it names a tag."""
    if station.strip():
        from hearqa_ai.home.stations import semente_declarada

        return semente_declarada(station) or station.strip(), True
    # `artist` só é não-vazio quando há envelope, então não existe um terceiro
    # ramo aqui: ou perguntamos, ou caímos na query.
    canal = ((envelope.subtitle if envelope else "") or "").strip()
    if envelope is not None and canal:
        from hearqa_ai.shared.artist_of_upload import artist_of

        resolvido = await artist_of(envelope.title or "", canal)
        if resolvido:
            if resolvido.strip().casefold() != canal.casefold():
                log.info(
                    "seed_channel_resolved",
                    channel=canal[:40], artist=resolvido[:40],
                )
            return resolvido, False
        # Abstenção: o canal não nomeia um artista, então semear com ele é o que
        # produziu o pool de vallenato. A query é o que a pessoa pediu.
        log.info(
            "seed_channel_is_not_an_artist",
            channel=canal[:40],
            title=(envelope.title or "")[:60],
        )
    return query.strip(), False


__all__ = ["QUEUE_DEADLINE_S", "QUEUE_TARGET", "queue_for", "seed_for"]
