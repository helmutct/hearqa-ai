"""Per-user music play history — the "don't repeat recently" memory for Radio.

Music mode (a continuous radio) must never replay a song the user just heard.
That requires a small, durable, per-user record of recently-played tracks so the
exclusion survives across refills, page navigations, cold starts, AND devices
(the same song shouldn't come up on the phone right after it played on desktop).

Single-table design (shares the HearQA table):

    PK = MUSIC#USER#{user_sub}   SK = PLAYED#{epochMs:013d}#{envId}
        → { envId, videoId, title, provider, playedAt, ttlSeconds }

``user_sub`` is the CANONICAL sub (from ``get_user_sub``) so history unifies
across Google + email sign-in and across devices — the exact fix from the
``python_canonical_sub_fix`` memory. Build the PK from that value, never a raw
token sub.

Numbers are written as ``int`` (epoch seconds / ms), never ``float`` — boto3
DDB rejects Python floats (the documented ``dynamodb_float_decimal_trap``). We
store only ids + strings + ints here, so no JSON-string wrapping is needed (the
float trap only bites when persisting a ``MediaEnvelope`` whose
``durationSeconds`` is a float — we don't).

Every write is best-effort: a storage hiccup must never break playback. A failed
history write just means a track *might* repeat — degraded, not broken.
"""

from __future__ import annotations

import time

from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import put_items, query_by_pk_with_sk_prefix

log = get_logger(__name__)

# How long a played track stays in the "don't repeat" window. After this it may
# resurface — a month is long enough that a station never feels repetitive, short
# enough that a user's favourites can come back around. DDB TTL prunes old rows.
RADIO_HISTORY_TTL_SECONDS = 30 * 86400  # 30 days

# Anonymous listeners (music.hearqa.com browse-without-an-account) get a much
# shorter window. Their pseudo-sub lives only in one browser's localStorage, so
# a 30-day row would outlive any session that could ever read it — pure storage
# cost. A day still covers the case that matters: a station must not repeat
# itself within a single sitting.
ANON_HISTORY_TTL_SECONDS = 86400  # 1 day

# Cap how many recent ids we read for the exclusion set. 400 ≈ a full long day of
# listening; bounds the query cost and the in-memory set.
_RECENT_READ_LIMIT = 400

# Hard cap on a single record_played batch (defensive — the endpoint bounds the
# request too). The client records one track at a time in practice.
_MAX_RECORD_BATCH = 50


def _pk(user_sub: str) -> str:
    return f"MUSIC#USER#{user_sub}"


async def record_played(user_sub: str, envelopes: list[MediaEnvelope]) -> None:
    """Append actually-played tracks to the user's history (best-effort).

    Called when a track *actually* starts/finishes — NOT when it's merely queued
    — so the exclusion reflects what the user really heard (skipping a queued
    track must not poison it out of future stations). Idempotent enough: the same
    track played twice writes two rows, both carrying the same ``envId``; reads
    de-dup into a set, so duplicates are harmless.
    """
    if not user_sub or not envelopes:
        return
    # Defensive cap (the endpoint also bounds the request) so a buggy/malicious
    # client can't trigger an unbounded batch write under this user's PK.
    envelopes = envelopes[:_MAX_RECORD_BATCH]
    pk = _pk(user_sub)
    now = int(time.time())
    # Anonymous sessions expire fast (see ANON_HISTORY_TTL_SECONDS).
    ttl_window = (
        ANON_HISTORY_TTL_SECONDS
        if user_sub.startswith("anon:")
        else RADIO_HISTORY_TTL_SECONDS
    )
    expires_at = now + ttl_window
    base_ms = int(time.time() * 1000)
    rows: list[dict] = []
    for offset, env in enumerate(envelopes):
        if env is None or not getattr(env, "id", None):
            continue
        # +offset so a batch written in the same millisecond keeps stable order
        # and unique SKs even before the envId disambiguator.
        sk = f"PLAYED#{base_ms + offset:013d}#{env.id}"
        rows.append(
            {
                "PK": pk,
                "SK": sk,
                "envId": env.id,
                "videoId": env.src,
                "title": env.title[:200],
                # THE WHOLE ENVELOPE, as JSON — the same shape `library.py`
                # stores a liked track in. Without it these rows can be LISTED
                # but not PLAYED: the scalars carry no artist, no artwork and
                # no provider config, so a "Recently played" shelf built from
                # them would render blank second lines and dead rows.
                #
                # Model-dumped to a string rather than a nested map: DynamoDB
                # rejects raw floats, and `durationSeconds` is one.
                "env": env.model_dump_json(),
                "provider": (env.provider.id if env.provider else "") or "",
                "playedAt": now,
                "ttl": expires_at,  # native DynamoDB TTL attribute
            }
        )
    if not rows:
        return
    try:
        await put_items(rows)
        log.info("radio_history_recorded", user_sub=user_sub[:8], count=len(rows))
    except Exception as exc:  # never break playback over a history write
        log.warning("radio_history_write_failed", error=str(exc))


async def recent_env_ids(user_sub: str, *, limit: int = _RECENT_READ_LIMIT) -> set[str]:
    """Return the set of recently-played envelope ids for exclusion.

    Newest-first query, capped. Returns an empty set on any error (the station
    just loses cross-device dedup for that call — the client-side recents ring is
    the second line of defence)."""
    if not user_sub:
        return set()
    try:
        rows = await query_by_pk_with_sk_prefix(
            _pk(user_sub),
            "PLAYED#",
            scan_forward=False,
            limit=limit,
            # Project ONLY the id. This fires on every radio refill and was
            # pulling up to 400 whole rows (title, provider, timestamps — ~80KB,
            # ~10 RRU) purely to build a set of ids. DynamoDB bills on bytes
            # scanned, so projecting the one field it needs makes this ~1 RRU
            # and measurably faster, for identical behaviour.
            attributes=["envId"],
        )
    except Exception as exc:  # storage hiccup → no server-side exclusion this call
        log.warning("radio_history_read_failed", error=str(exc))
        return set()
    return {r["envId"] for r in rows if r.get("envId")}


async def recent_env_ids_ordered(
    user_sub: str, *, limit: int = _RECENT_READ_LIMIT
) -> list[str]:
    """O mesmo histórico, do MAIS ANTIGO para o mais recente.

    POR QUE A ORDEM IMPORTA, e é a diferença entre secar e renovar. O conjunto
    acima responde "o ouvinte já ouviu isto?", que é uma PREFERÊNCIA — e quando
    o pool acaba, uma preferência tem de ceder em vez de entregar fila curta.
    Para ceder bem é preciso saber POR ONDE começar: repetir o que tocou há três
    semanas passa despercebido, repetir o que acabou de tocar soa como defeito.

    A consulta já vem ordenada (`scan_forward=False`, mais recente primeiro), e
    esta função só preserva essa informação em vez de jogá-la fora num `set` —
    invertida, para que a primeira posição seja a candidata mais segura a
    repetir.

    Devolve `[]` em qualquer falha, como a irmã: sem histórico a estação serve
    o que tem, que é o comportamento correto e não uma degradação.
    """
    if not user_sub:
        return []
    try:
        rows = await query_by_pk_with_sk_prefix(
            _pk(user_sub),
            "PLAYED#",
            scan_forward=False,
            limit=limit,
            attributes=["envId"],
        )
    except Exception as exc:  # noqa: BLE001 - ver o docstring
        log.warning("radio_history_read_failed", error=str(exc))
        return []
    ids = [r["envId"] for r in rows if r.get("envId")]
    ids.reverse()  # mais ANTIGO primeiro
    return ids


async def recent_played(user_sub: str, *, limit: int = 50) -> list[MediaEnvelope]:
    """The user's recently-played tracks, newest first, deduplicated.

    SEPARATE FROM `recent_env_ids`, deliberately. That one fires on every radio
    refill and projects a single attribute because DynamoDB bills on bytes
    scanned; this one needs whole rows and runs once when a person opens a
    shelf. Two readers, two shapes — widening the hot one to serve this would
    be an invisible cost regression on the path that matters.

    DEDUPED BY ENVELOPE ID. The same track played twice writes two rows (the
    SK carries a timestamp), and a "Recently played" shelf that repeats one
    song five times is worse than no shelf at all.

    OLD ROWS DEGRADE, they do not break the list: rows written before `env` was
    stored have no envelope to rebuild, so they are skipped rather than
    rendered as blank, unplayable entries. Every row carries `env` within the
    existing TTL window (30 days signed-in), so this is self-healing and needs
    no migration.
    """
    if not user_sub:
        return []
    try:
        rows = await query_by_pk_with_sk_prefix(
            _pk(user_sub),
            "PLAYED#",
            scan_forward=False,
            # Over-read, because dedup collapses repeats: someone who looped one
            # album yesterday would otherwise return a handful of distinct rows.
            limit=limit * 4,
        )
    except Exception as exc:
        log.warning("recent_played_read_failed", error=str(exc))
        return []

    out: list[MediaEnvelope] = []
    seen: set[str] = set()
    for row in rows:
        env_id = str(row.get("envId") or "")
        if env_id in seen:
            continue
        raw = row.get("env")
        if not raw:
            continue
        try:
            env = MediaEnvelope.model_validate_json(raw)
        except Exception:  # a malformed/old blob must not break the whole list
            continue
        seen.add(env_id)
        out.append(env)
        if len(out) >= limit:
            break
    return out
