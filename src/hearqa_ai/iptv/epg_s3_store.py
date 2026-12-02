"""EPG programme storage in S3 — replaces the DynamoDB ``PROG#`` rows.

COST: a rolling multi-day EPG guide is bulk-written (whole source, every
refresh cycle) and bulk-read (``/epg/bulk`` already pulls many channels'
windows in one call) — the opposite of what a per-item, per-request-billed
store (DynamoDB) is good at. One gzipped JSON blob per source in S3 turns an
hourly refresh into 1 PutObject (instead of hundreds/thousands of PutItem
calls) and a guide read into 1 GetObject (instead of a Query per channel
window). Storage itself is also ~10x cheaper per GB than DynamoDB.

Schema: ``s3://{LIBRARY_BUCKET}/epg/{source_id}.json.gz`` — a JSON array of
``{channel_id, start_epoch, stop_epoch, title, sub_title, description,
category}``, ALL channels/programmes for that source in one object. Each
refresh cycle overwrites the object wholesale — there's no per-item TTL to
manage; a stale/dropped programme just isn't in the next write.
"""

from __future__ import annotations

import gzip
import json
import time
from typing import Any

from hearqa_ai.config import get_settings
from hearqa_ai.iptv.charset import fold_text
from hearqa_ai.iptv.xmltv_parser import XmltvProgramme
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import s3 as s3_client

log = get_logger(__name__)


def _key(source_id: str) -> str:
    return f"epg/{source_id}.json.gz"


def _bucket() -> str:
    return get_settings().library_bucket


async def write_epg_blob(source_id: str, programmes: list[XmltvProgramme]) -> int:
    """Serialize + gzip ALL programmes for a source into one S3 object,
    overwriting whatever was there before. Best-effort: any S3 failure is
    logged and swallowed so an EPG-storage hiccup never fails the whole
    refresh (the DynamoDB path — while both exist — remains the source of
    truth for reads)."""
    if not _bucket():
        return 0
    rows = [
        {
            "channel_id": p.channel_id,
            "start_epoch": int(p.start.timestamp()),
            "stop_epoch": int(p.stop.timestamp()),
            "title": p.title,
            "sub_title": p.sub_title,
            "description": p.description,
            "category": p.category,
        }
        for p in programmes
    ]
    payload = gzip.compress(json.dumps(rows, separators=(",", ":")).encode("utf-8"))
    try:
        await s3_client.put_bytes_object(_bucket(), _key(source_id), payload, "application/gzip")
    except Exception:
        log.warning("epg_s3_write_failed", source_id=source_id[:12], exc_info=True)
        return 0
    return len(rows)


#: Blob já lido nesta invocação: ``source_id -> (linhas, momento)``.
#:
#: ⚠️ SEM ISTO, LER O GUIA DE N CANAIS BAIXAVA O MESMO OBJETO N VEZES. A chave
#: do S3 é por FONTE (``epg/{source_id}.json.gz``), mas ``read_epg_window`` é
#: por CANAL — e todo chamador percorre canais em laço:
#:
#:     live_now._compute_source ... até 80 canais de esporte, em `gather`
#:     router `/epg/bulk` ......... N canais pedidos, em `gather`
#:     recommend.py ............... um laço de candidatos
#:
#: MEDIDO em produção: o blob da fonte do fundador tem **856 KB** comprimido, e
#: `/v1/iptv/live-now` levava **26.857 ms** no navegador, com o Lambda
#: reportando mediana de 26.695 ms. São ~68 MB baixados e 80 `gzip.decompress`
#: do MESMO conteúdo — e como o `gather` dispara tudo junto, os 80 blobs
#: coexistem na memória.
#:
#: ⚠️ O DOCSTRING DESTE MÓDULO JÁ PROMETIA O CONTRÁRIO: *"a guide read into 1
#: GetObject (instead of a Query per channel window)"*. A economia existia no
#: desenho e era desfeita pelo laço de quem chama.
#:
#: TTL curto e por processo: o guia muda a cada refresh (~3 h) e o container do
#: Lambda vive minutos. 60 s cobre uma requisição inteira — que é o objetivo —
#: sem servir guia velho numa requisição seguinte.
_BLOB_TTL = 60.0
_blob_cache: dict[str, tuple[list[dict[str, Any]], float]] = {}


async def _rows(source_id: str) -> list[dict[str, Any]]:
    """As linhas do guia da fonte, lidas UMA vez por invocação."""
    # ⚠️ A GUARDA DE CONFIGURAÇÃO VEM ANTES DO CACHE, e a ordem inversa quebrou
    # um teste existente (`test_no_bucket_configured_returns_empty`): com o
    # bucket desconfigurado, um blob que já estivesse em memória continuaria
    # sendo servido. Uma configuração ausente tem de vencer o cache — senão
    # "sem armazenamento configurado" passa a significar "sem armazenamento,
    # exceto pelo que sobrou de antes", que é um estado que ninguém pediu.
    if not _bucket():
        return []
    hit = _blob_cache.get(source_id)
    now = time.monotonic()
    if hit and now - hit[1] < _BLOB_TTL:
        return hit[0]
    try:
        raw = await s3_client.get_object_bytes(_bucket(), _key(source_id))
        if raw is None:
            return []
        rows = json.loads(gzip.decompress(raw))
    except Exception:
        log.warning("epg_s3_read_failed", source_id=source_id[:12], exc_info=True)
        return []
    # ⚠️ CACHEIA SÓ O SUCESSO. Guardar `[]` de uma falha de rede faria a fonte
    # inteira parecer sem guia por 60 s — um erro transitório viraria uma tela
    # vazia persistente.
    _blob_cache[source_id] = (rows, now)
    # Um teto trivial: o Lambda serve poucas fontes por container, mas um
    # dicionário sem limite é um vazamento esperando por um caso que não
    # previmos.
    if len(_blob_cache) > 8:
        mais_velho = min(_blob_cache, key=lambda k: _blob_cache[k][1])
        _blob_cache.pop(mais_velho, None)
    return rows


async def read_epg_window(
    source_id: str, channel_id: str, start_epoch: int, end_epoch: int,
) -> list[dict[str, Any]]:
    """Programmes for one channel in [start_epoch, end_epoch) — same shape
    ``load_epg_window`` (DynamoDB) returns, so callers don't care which store
    served the read. Returns ``[]`` (not an exception) on any failure/missing
    blob — an EPG guide gap degrades gracefully, it never breaks playback."""
    rows = await _rows(source_id)
    return [
        {
            "PK": None,
            "SK": f"PROG#{r['channel_id']}#{r['start_epoch']:010d}",
            "channelId": r["channel_id"],
            "startEpoch": r["start_epoch"],
            "stopEpoch": r["stop_epoch"],
            "title": r.get("title"),
            "subTitle": r.get("sub_title"),
            "description": r.get("description"),
            "category": r.get("category"),
        }
        for r in rows
        if r["channel_id"] == channel_id and start_epoch <= r["start_epoch"] <= end_epoch
    ]


async def search_epg(
    source_id: str, query: str, start_epoch: int, end_epoch: int, limit: int = 30,
) -> list[dict[str, Any]]:
    """Programmes across ALL channels of a source whose title/sub_title match
    ``query`` (accent/case-insensitive substring) and OVERLAP
    ``[start_epoch, end_epoch)`` — the "search inside the guide" behind the
    Search screen's "Programação" results group. One GetObject (same blob
    ``read_epg_window`` already reads per-channel) scanned once, so N results
    across 1000s of channels still costs a single S3 read — cheap enough to
    run on every keystroke's debounce tick.

    Sorted by start_epoch (soonest/airing-now first) — matches how the client
    renders "AO VIVO" / "às HH:MM" badges, so the list reads top-to-bottom as
    a timeline rather than an arbitrary blob order."""
    q = fold_text(query.strip())
    if not q:
        return []
    # ⚠️ MESMO CACHE. Esta função já lia o blob UMA vez por chamada — não tinha
    # o defeito do laço. Mas a busca costuma vir logo depois de uma leitura de
    # guia (o usuário procura na tela que acabou de carregar), e aí reusa o que
    # já está em memória em vez de baixar 856 KB de novo.
    rows = await _rows(source_id)

    hits = [
        r
        for r in rows
        if r["start_epoch"] < end_epoch and r["stop_epoch"] > start_epoch
        and (q in fold_text(r.get("title") or "") or q in fold_text(r.get("sub_title") or ""))
    ]
    hits.sort(key=lambda r: r["start_epoch"])
    return [
        {
            "channelId": r["channel_id"],
            "startEpoch": r["start_epoch"],
            "stopEpoch": r["stop_epoch"],
            "title": r.get("title"),
            "subTitle": r.get("sub_title"),
            "description": r.get("description"),
            "category": r.get("category"),
        }
        for r in hits[:limit]
    ]
