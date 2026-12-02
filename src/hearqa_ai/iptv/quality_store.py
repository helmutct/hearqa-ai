"""DynamoDB persistence for REAL-PLAYBACK quality verdicts.

Why this exists: the TV (AVPlay) and web (`<video>`/hls.js) players already decode
and play streams, so they already KNOW the real resolution, codec, bitrate, whether
it stalled, and whether it needed the proxy/HEVC-failover. Instead of a costly
server-side probe farm, we **harvest what the player already measured** on each play
and persist a tiny verdict. Over normal use this accumulates an honest, real quality
picture per source — and because verdicts are keyed by ``source_id`` (a URL
fingerprint) they are **anonymous quality facts** that pool across every user on the
same source: the more a source is watched, the sharper the picture.

Schema (single-table):
    PK = IPTV#QUALITY#{source_id}   SK = CH#<sha256(channelKey)[:32]>
        → { channelKey, played, resolutionH, videoCodec, audioCodec, bitrateKbps,
            usedProxy, usedHevcFailover, errorClass, plays, fails, stalls,
            updatedAt, expiresAt, ttlSeconds }

One rolling row per (source, channel): the LATEST verdict's descriptive fields plus
monotonic counters (plays / fails / stalls). ``summarize_source`` folds the rows into
a small summary the Source-Health card + the persisted META snapshot read. No AI, no
probing, no decode — the data is a free byproduct of playback the user chose.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import query_by_pk_with_sk_prefix, update_item

log = get_logger(__name__)

_PK_PREFIX = "IPTV#QUALITY#"
_SK_PREFIX = "CH#"
TTL_SECONDS = 45 * 24 * 60 * 60  # 45 days — quality is stable; let stale plays age out
_KNOWN_CODECS = frozenset({"h264", "hevc", "h265", "av1", "vp9", "mpeg2", "mpeg4", "vc1"})


def _pk(source_id: str) -> str:
    return f"{_PK_PREFIX}{source_id}"


def _sk(channel_key: str) -> str:
    return f"{_SK_PREFIX}{hashlib.sha256(channel_key.encode('utf-8')).hexdigest()[:32]}"


def _norm_codec(raw: str | None) -> str | None:
    """Fold a codec string (FOURCC / mime / Tizen extra_info) to a canonical token.
    Best-effort — an unrecognized codec is kept lower-cased so the mix stays honest."""
    if not raw:
        return None
    s = "".join(c for c in str(raw).lower() if c.isalnum())
    if not s:
        return None
    if "hevc" in s or "h265" in s or s in {"hvc1", "hev1"}:
        return "hevc"
    if "avc" in s or "h264" in s or s in {"avc1"}:
        return "h264"
    if "av01" in s or s == "av1":
        return "av1"
    if "vp9" in s or "vp09" in s:
        return "vp9"
    for k in _KNOWN_CODECS:
        if k in s:
            return k
    return s[:12]


async def record_verdict(source_id: str, verdict: dict[str, Any]) -> None:
    """Persist one play's quality verdict (atomic counter increments + latest fields).

    ``verdict`` (all optional except channel_key): channel_key, played(bool),
    resolution_h(int), video_codec, audio_codec, bitrate_kbps(int), stalled(bool),
    used_proxy(bool), used_hevc_failover(bool), error_class(str). Non-fatal — telemetry
    must never break playback."""
    channel_key = str(verdict.get("channel_key") or "").strip()
    if not source_id or not channel_key:
        return
    played = bool(verdict.get("played"))
    stalled = bool(verdict.get("stalled"))
    now = int(time.time())

    # ⚠️ `ttl` É PALAVRA RESERVADA NO DYNAMODB e precisa de placeholder. Escrito
    # cru, a chamada INTEIRA falha com ValidationException — e o `except`
    # best-effort no fim desta função a engolia, então a rota devolvia 204 e
    # NADA era gravado. Medido em 2026-09-01: um celular tocou um canal, o POST
    # respondeu 204 e a tabela seguiu com 0 linhas. Consequência: `proven_feeds`
    # (a lição aprendida cross-user do Passo 1) nunca teve o que ler.
    # `ttlSeconds`/`expiresAt` não são reservados — só `ttl`.
    sets = ["channelKey = :ck", "played = :pl", "updatedAt = :now",
            "expiresAt = :exp", "#ttl = :exp", "ttlSeconds = :exp"]
    names: dict[str, str] = {"#ttl": "ttl"}
    values: dict[str, Any] = {
        ":ck": channel_key[:256], ":pl": played, ":now": now, ":exp": now + TTL_SECONDS,
    }
    # Descriptive fields — only stamp the ones the player actually reported (a failed
    # play carries none), so a later good play's resolution/codec isn't wiped by a blip.
    res_h = verdict.get("resolution_h")
    if isinstance(res_h, (int, float)) and res_h > 0:
        sets.append("resolutionH = :rh"); values[":rh"] = int(res_h)
    vcodec = _norm_codec(verdict.get("video_codec"))
    if vcodec:
        sets.append("videoCodec = :vc"); values[":vc"] = vcodec
    acodec = _norm_codec(verdict.get("audio_codec"))
    if acodec:
        sets.append("audioCodec = :ac"); values[":ac"] = acodec
    br = verdict.get("bitrate_kbps")
    if isinstance(br, (int, float)) and br > 0:
        sets.append("bitrateKbps = :br"); values[":br"] = int(br)
    if verdict.get("used_proxy") is not None:
        sets.append("usedProxy = :up"); values[":up"] = bool(verdict.get("used_proxy"))
    if verdict.get("used_hevc_failover") is not None:
        sets.append("usedHevcFailover = :uh"); values[":uh"] = bool(verdict.get("used_hevc_failover"))
    # TEMPO ATÉ O PRIMEIRO QUADRO — a métrica da queixa "demora muito para tocar".
    # Guardado só quando a sintonia REALMENTE tocou: sem primeiro quadro não há
    # tempo-até-o-primeiro-quadro, e um 0 entraria nas médias como "instantâneo"
    # justamente nos casos mais lentos (a escada de heal roda inteira antes de
    # desistir). `> 0` também descarta relógio zerado.
    ttff = verdict.get("ttff_ms")
    if played and isinstance(ttff, (int, float)) and ttff > 0:
        sets.append("ttffMs = :tf"); values[":tf"] = int(ttff)
    # ⚠️ `>= 0`, NÃO truthy: 0 é o valor MAIS informativo aqui ("acertou de
    # primeira") e um teste de truthiness o descartaria justamente no caso bom,
    # enviesando a estatística inteira para "o app erra sempre".
    fi = verdict.get("feed_idx")
    if isinstance(fi, int) and fi >= 0:
        sets.append("feedIdx = :fi"); values[":fi"] = int(fi)
    err = verdict.get("error_class")
    if not played and err:
        sets.append("errorClass = :ec"); values[":ec"] = str(err)[:40]

    # Monotonic counters via ADD — concurrent plays from many devices accumulate safely.
    # ADD já trata o atributo ausente como 0, então somar 0 é o que "semeia" o
    # contador não-incrementado nesta rodada e o ALL_NEW volta completo.
    # ⚠️ NÃO declare `:one`/`:zero` "para um if_not_exists": ele nunca foi escrito
    # aqui, e um valor DECLARADO E NÃO USADO faz o DynamoDB rejeitar a chamada
    # inteira (`unused in expressions`) — falha que o `except` best-effort esconde.
    adds = ["plays :pInc", "fails :fInc", "stalls :sInc"]
    values[":pInc"] = 1 if played else 0
    values[":fInc"] = 0 if played else 1
    values[":sInc"] = 1 if stalled else 0

    update_expr = "SET " + ", ".join(sets) + " ADD " + ", ".join(adds)
    try:
        row = await update_item(
            _pk(source_id), _sk(channel_key),
            update_expression=update_expr,
            expression_attribute_names=names or None,
            expression_attribute_values=values,
        )
        # ⚠️ AVANÇA O CARIMBO DA FONTE QUANDO A ORDEM PODE TER MUDADO — senão a
        # lição fica presa aqui. O cliente cacheia a lista de canais por carimbo
        # no IndexedDB; se `list_channels` passa a entregar outro feed como
        # primário (ver `proven_feeds`) e o carimbo não muda, a TV serve a ordem
        # antiga do cache. Ver `bump_quality_epoch`.
        #
        # SÓ NA PRIMEIRA PROVA de que este canal toca (`plays == 1` no ALL_NEW):
        # é exatamente quando `proven_feeds` passa a incluí-lo. Confirmações
        # posteriores não mudam ordem nenhuma e não devem invalidar o cache de
        # lista de todo mundo — o que transformaria telemetria em custo.
        if played and isinstance(row, dict) and int(row.get("plays") or 0) == 1:
            from hearqa_ai.iptv.cache import bump_quality_epoch
            await bump_quality_epoch(source_id)
    except Exception as exc:
        log.warning("iptv_quality_write_failed", source_id=source_id, error=str(exc))


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold per-channel verdict rows into a small, honest source-level summary.
    Returns ``{}`` when there's nothing learned yet (caller shows "learning…")."""
    if not rows:
        return {}
    channels = len(rows)
    plays = fails = stalls = 0
    codec_mix: dict[str, int] = {}
    res_heights: list[int] = []
    for r in rows:
        plays += int(r.get("plays") or 0)
        fails += int(r.get("fails") or 0)
        stalls += int(r.get("stalls") or 0)
        vc = r.get("videoCodec")
        if vc:
            codec_mix[str(vc)] = codec_mix.get(str(vc), 0) + 1
        rh = r.get("resolutionH")
        if rh:
            res_heights.append(int(rh))
    attempts = plays + fails
    hevc = codec_mix.get("hevc", 0)
    codec_known = sum(codec_mix.values())
    top_res = max(res_heights) if res_heights else None
    # A representative "usual" resolution = the most common height seen.
    common_res = None
    if res_heights:
        counts: dict[int, int] = {}
        for h in res_heights:
            counts[h] = counts.get(h, 0) + 1
        common_res = max(counts, key=lambda h: counts[h])
    return {
        "samples": channels,
        "plays": plays,
        "fails": fails,
        "reliabilityPct": round(100 * plays / attempts) if attempts else None,
        "stallRate": round(100 * stalls / plays) if plays else None,
        "topResolutionH": top_res,
        "commonResolutionH": common_res,
        "codecMix": codec_mix,
        "hevcShare": round(100 * hevc / codec_known) if codec_known else None,
    }


async def summarize_source(source_id: str) -> dict[str, Any]:
    """Read every per-channel verdict for a source and fold into a summary. Never
    raises — degrades to ``{}`` (the card shows "learning from what you watch")."""
    if not source_id:
        return {}
    try:
        rows = await query_by_pk_with_sk_prefix(_pk(source_id), _SK_PREFIX, limit=5000)
    except Exception as exc:
        log.warning("iptv_quality_read_failed", source_id=source_id, error=str(exc))
        return {}
    return summarize(rows)


async def proven_feeds(source_id: str) -> dict[str, bool]:
    """``{channel_key: usou_proxy}`` para os canais que PROVADAMENTE tocaram.

    ⚠️ POR QUE ISTO EXISTE. Cada TV descobria sozinha, canal a canal, qual feed
    de `[direto, alt, proxy]` funciona — pagando `probeTimeoutMs` (2 s) +
    `prepareTimeoutMs` (até 13 s) por hop morto, em toda sintonia, até acertar.
    O aprendizado local (`streamPref.ts`) conserta a REPETIÇÃO, mas nasce vazio:
    uma TV nova, ou uma que limpou o cache, recomeça do zero.

    Estas linhas já existem e são **cross-user** — a chave é `source_id`, um
    fingerprint da URL, então o que uma TV aprendeu serve a todas as outras na
    mesma fonte. O docstring do módulo já dizia: "the more a source is watched,
    the sharper the picture". Faltava alguém devolver isso à reprodução; até
    agora só o cartão de saúde lia.

    ⚠️ SÓ RELATA O QUE TOCOU (`plays > 0`). Uma falha isolada não é veredito —
    pode ser a origem em manutenção ou a rede do outro. O consumidor REORDENA
    com isto, nunca REMOVE: a cadeia continua com todos os feeds.

    Best-effort: qualquer erro devolve ``{}`` e a rota se comporta como antes.
    """
    if not source_id:
        return {}
    try:
        rows = await query_by_pk_with_sk_prefix(_pk(source_id), _SK_PREFIX, limit=5000)
    except Exception as exc:
        log.warning("iptv_quality_proven_read_failed", source_id=source_id, error=str(exc))
        return {}
    out: dict[str, bool] = {}
    for r in rows:
        key = str(r.get("channelKey") or "")
        if not key or int(r.get("plays") or 0) <= 0:
            continue
        # `usedProxy` ausente numa linha antiga = não sabemos; trate como direto,
        # que é a ordem que o servidor já entrega (nada muda).
        out[key] = bool(r.get("usedProxy"))
    return out
