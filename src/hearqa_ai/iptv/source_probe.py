"""Registration-time SOURCE PROBE — learn HOW a source's streams actually deliver,
so the serializer can play EVERY channel of that source right the first time.

Why this exists: IPTV sources vary wildly (Xtream/M3U/Stalker; HLS/raw-TS/DASH; direct
vs 302-redirect-to-CDN; relative vs absolute segments; UA/token gating; H.264 vs HEVC).
A channel's URL/extension/name LIES about all of it (a channel literally named "H265"
on the founder's source serves H.264). The only authority is the BYTES + the HTTP
exchange. So this samples a handful of channels, follows redirects, reads the real
codec from the MPEG-TS PAT/PMT (NO decode), and detects the delivery shape — then
writes ONE Decimal-safe ``playbackProfile`` on the source META that the serializer
stamps on every channel's first play.

Deliberately LLM-FREE: every fact here is deterministic bytes/HTTP, answered in
milliseconds for ~nothing. An LLM cannot read bytes it isn't given, and reading raw
TS/manifests into one per-channel over thousands of channels blows the budget + the
size limit. The LLM stays where it belongs — names/genres (cached, per-group).

Cheap by construction: ~8-12 stratified samples, early-stop once they agree (delivery
is uniform per provider), 256 KB read cap per sample (enough for the manifest + the
first TS packets), concurrency-3 to respect the provider's max-connections. Best-effort:
on timeout / burst-503 / edge-block it writes confidence=low with conservative defaults
and the serializer behaves EXACTLY as today — pure enrichment, zero regression.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from hearqa_ai.iptv.egress import DEFAULT_UA, open_stream

log = logging.getLogger(__name__)

PROBE_SCHEMA_VERSION = 2  # v2: + per-sample resolution/level/orientation (SPS parse) and
# the per-source distribution (maxHeight / pctPortrait / portraitGroups / maxLevel / pctHevc)
SAMPLE_MAX = 12
EARLY_STOP_AGREE = 5          # first N samples agree on shape → declare high-confidence, stop
PER_SAMPLE_BYTES = 256 * 1024  # manifest + first TS packets is plenty; OOM guard
SEGMENT_SNIFF_BYTES = 96 * 1024
CONCURRENCY = 3               # don't trip the provider's max-connections
CONNECT_TIMEOUT = 7.0
READ_TIMEOUT = 10.0

# O MESMO UA do resto das buscas a painel: identifica-se como HearQA.
#
# Era uma impersonação de Chrome 120 no Windows, com um comentário dizendo que
# a sonda "RE-TESTA uma amostra sem ele" para aprender se o UA é necessário —
# o que nunca existiu: `ua` não é passado por nenhum chamador. E a medição está
# em `test_uma_pagina_de_erro_nao_e_uma_amostra`: sete UAs diferentes (VLC,
# TiviMate, ExoPlayer…) deram no mesmo, porque o bloqueio é por IP, não por UA.
# Fingir ser um browser não comprava nada e mentia para o outro lado.
PROBE_UA = DEFAULT_UA

# MPEG-TS PMT stream_type → codec (the ground truth; no frames decoded).
_VCODEC = {0x01: "mpeg1", 0x02: "mpeg2", 0x10: "mpeg4", 0x1b: "h264", 0x24: "hevc", 0xea: "vc1"}
_ACODEC = {0x03: "mp2", 0x04: "mp3", 0x0f: "aac", 0x11: "aac", 0x81: "ac3", 0x87: "eac3", 0x8a: "dts"}


def _parse_ts_codecs(data: bytes) -> tuple[str | None, str | None]:
    """Walk MPEG-TS packets → PAT → PMT → elementary stream_types. Returns
    (video_codec, audio_codec) or (None, None). Resilient to junk/resync."""
    n = len(data)
    i = data.find(b"\x47")
    pmt_pids: set[int] = set()
    vcodec: str | None = None
    acodec: str | None = None
    while i >= 0 and i + 188 <= n:
        if data[i] != 0x47:
            i = data.find(b"\x47", i + 1)
            continue
        b1, b2, b3 = data[i + 1], data[i + 2], data[i + 3]
        pid = ((b1 & 0x1f) << 8) | b2
        pusi = (b1 & 0x40) >> 6
        adf = (b3 & 0x30) >> 4
        off = i + 4
        if adf in (2, 3):
            off += 1 + data[off]
        try:
            if pid == 0 and pusi:  # PAT
                off += 1 + data[off]  # pointer_field
                sec_len = ((data[off + 1] & 0x0f) << 8) | data[off + 2]
                end = off + 3 + sec_len - 4
                k = off + 8
                while k + 4 <= end:
                    prog = (data[k] << 8) | data[k + 1]
                    pmt = ((data[k + 2] & 0x1f) << 8) | data[k + 3]
                    if prog != 0:
                        pmt_pids.add(pmt)
                    k += 4
            elif pid in pmt_pids and pusi:  # PMT
                off += 1 + data[off]
                sec_len = ((data[off + 1] & 0x0f) << 8) | data[off + 2]
                pil = ((data[off + 10] & 0x0f) << 8) | data[off + 11]
                k = off + 12 + pil
                end = off + 3 + sec_len - 4
                while k + 5 <= end:
                    st = data[k]
                    esil = ((data[k + 3] & 0x0f) << 8) | data[k + 4]
                    if st in _VCODEC and not vcodec:
                        vcodec = _VCODEC[st]
                    elif st in _ACODEC and not acodec:
                        acodec = _ACODEC[st]
                    k += 5 + esil
        except (IndexError, ValueError):
            pass
        if vcodec and acodec:
            break
        i += 188
    return vcodec, acodec


class _BitReader:
    """Minimal MSB-first bit reader for Exp-Golomb SPS parsing."""

    __slots__ = ("b", "pos")

    def __init__(self, b: bytes) -> None:
        self.b = b
        self.pos = 0

    def u(self, n: int) -> int:
        v = 0
        for _ in range(n):
            v = (v << 1) | ((self.b[self.pos >> 3] >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return v

    def ue(self) -> int:
        z = 0
        while self.u(1) == 0:
            z += 1
            if z > 31:
                raise ValueError("exp-golomb overflow")
        return (1 << z) - 1 + (self.u(z) if z else 0)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if (k & 1) else -(k // 2)


def _parse_h264_sps(sps: bytes) -> dict[str, Any] | None:
    """Exp-Golomb-decode an H.264 SPS NAL (incl. its 1-byte header) → coded
    {width, height, level, interlaced, orientation}. None on malformed input.
    frame_cropping is skipped ON PURPOSE: MB-aligned dims are exactly what the
    decoder's macroblock ceilings are expressed in (1080 reads as 1088 = the real
    limit), and orientation only needs height-vs-width."""
    rb = bytearray()  # de-emulate 0x000003 over the RBSP, skipping the NAL header byte
    k = 1
    while k < len(sps):
        if k + 2 < len(sps) and sps[k] == 0 and sps[k + 1] == 0 and sps[k + 2] == 3:
            rb += sps[k:k + 2]
            k += 3
        else:
            rb.append(sps[k])
            k += 1
    if len(rb) < 4:
        return None
    profile, level = rb[0], rb[2]
    try:
        br = _BitReader(bytes(rb))
        br.pos = 24  # past profile_idc(8) + constraint_flags(8) + level_idc(8)
        br.ue()      # seq_parameter_set_id
        if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
            cf = br.ue()             # chroma_format_idc
            if cf == 3:
                br.u(1)              # separate_colour_plane_flag
            br.ue()                  # bit_depth_luma_minus8
            br.ue()                  # bit_depth_chroma_minus8
            br.u(1)                  # qpprime_y_zero_transform_bypass_flag
            if br.u(1):              # seq_scaling_matrix_present_flag
                for idx in range(8 if cf != 3 else 12):
                    if br.u(1):      # seq_scaling_list_present_flag[idx]
                        size = 16 if idx < 6 else 64
                        last = next_scale = 8
                        for _ in range(size):
                            if next_scale != 0:
                                next_scale = (last + br.se() + 256) % 256
                            last = next_scale if next_scale != 0 else last
        br.ue()                      # log2_max_frame_num_minus4
        poc = br.ue()                # pic_order_cnt_type
        if poc == 0:
            br.ue()                  # log2_max_pic_order_cnt_lsb_minus4
        elif poc == 1:
            br.u(1)                  # delta_pic_order_always_zero_flag
            br.se()                  # offset_for_non_ref_pic
            br.se()                  # offset_for_top_to_bottom_field
            for _ in range(br.ue()):
                br.se()
        br.ue()                      # max_num_ref_frames
        br.u(1)                      # gaps_in_frame_num_value_allowed_flag
        w_mbs = br.ue()              # pic_width_in_mbs_minus1
        h_map = br.ue()              # pic_height_in_map_units_minus1
        frame_mbs_only = br.u(1)
    except (IndexError, ValueError):
        return None
    width = (w_mbs + 1) * 16
    height = (2 - frame_mbs_only) * (h_map + 1) * 16
    if not (0 < width <= 16384 and 0 < height <= 16384):
        return None
    return {
        "width": width,
        "height": height,
        "level": level,
        "interlaced": not frame_mbs_only,
        "orientation": "portrait" if height > width else "landscape",
    }


def _ts_video_pid(data: bytes) -> int | None:
    """PAT→PMT walk → the first H.264 (stream_type 0x1b) elementary PID, or None."""
    n = len(data)
    i = data.find(b"\x47")
    pmt_pids: set[int] = set()
    while i >= 0 and i + 188 <= n:
        if data[i] != 0x47:
            i = data.find(b"\x47", i + 1)
            continue
        b1 = data[i + 1]
        pid = ((b1 & 0x1f) << 8) | data[i + 2]
        pusi = (b1 & 0x40) >> 6
        adf = (data[i + 3] & 0x30) >> 4
        off = i + 4
        if adf in (2, 3):
            off += 1 + data[off]
        try:
            if pid == 0 and pusi:
                off += 1 + data[off]
                sec_len = ((data[off + 1] & 0x0f) << 8) | data[off + 2]
                end = off + 3 + sec_len - 4
                k = off + 8
                while k + 4 <= end:
                    if ((data[k] << 8) | data[k + 1]) != 0:
                        pmt_pids.add(((data[k + 2] & 0x1f) << 8) | data[k + 3])
                    k += 4
            elif pid in pmt_pids and pusi:
                off += 1 + data[off]
                sec_len = ((data[off + 1] & 0x0f) << 8) | data[off + 2]
                pil = ((data[off + 10] & 0x0f) << 8) | data[off + 11]
                k = off + 12 + pil
                end = off + 3 + sec_len - 4
                while k + 5 <= end:
                    if data[k] == 0x1b:
                        return ((data[k + 1] & 0x1f) << 8) | data[k + 2]
                    k += 5 + (((data[k + 3] & 0x0f) << 8) | data[k + 4])
        except (IndexError, ValueError):
            pass
        i += 188
    return None


def _parse_ts_resolution(data: bytes) -> dict[str, Any] | None:
    """Read the H.264 video's coded resolution/level/orientation from its SPS in
    MPEG-TS bytes — NO decode, reusing bytes the probe already fetched. None when
    not H.264 or no SPS lands in the sampled window. (HEVC dims aren't parsed; the
    codec name alone already drives the HEVC verdict.)"""
    vpid = _ts_video_pid(data)
    if vpid is None:
        return None
    es = bytearray()
    n = len(data)
    i = data.find(b"\x47")
    while i >= 0 and i + 188 <= n:
        if data[i] != 0x47:
            i = data.find(b"\x47", i + 1)
            continue
        if (((data[i + 1] & 0x1f) << 8) | data[i + 2]) == vpid:
            adf = (data[i + 3] & 0x30) >> 4
            off = i + 4
            if adf in (2, 3):
                off += 1 + data[off]
            es += data[off:i + 188]
        i += 188
    bs = bytes(es)
    L = len(bs)
    j = 0
    while j < L - 4:
        if bs[j] == 0 and bs[j + 1] == 0 and bs[j + 2] == 1:
            if (bs[j + 3] & 0x1f) == 7:  # SPS NAL
                e = j + 4
                while e < L - 3 and not (bs[e] == 0 and bs[e + 1] == 0 and bs[e + 2] == 1):
                    e += 1
                return _parse_h264_sps(bs[j + 3:e])
            j += 3
        else:
            j += 1
    return None


def _hls_codecs(manifest: str) -> tuple[str | None, str | None]:
    """Pull a codec hint from an HLS CODECS="..." attr if present (master playlist)."""
    m = re.search(r'CODECS="([^"]+)"', manifest)
    if not m:
        return None, None
    cs = m.group(1).lower()
    v = "hevc" if ("hvc1" in cs or "hev1" in cs) else ("h264" if ("avc1" in cs or "avc3" in cs) else None)
    a = "aac" if "mp4a" in cs else ("ac3" if "ac-3" in cs else ("eac3" if "ec-3" in cs else None))
    return v, a


def _sniff_container(body: bytes, ctype: str, url: str) -> str:
    low = url.split("?")[0].lower()
    ct = (ctype or "").lower()
    head = body[:600]
    if head[:7] == b"#EXTM3U" or low.endswith((".m3u8", ".m3u")) or "mpegurl" in ct:
        return "hls"
    if b"<MPD" in head or low.endswith(".mpd") or "dash+xml" in ct:
        return "dash"
    if head[4:8] == b"ftyp" or low.endswith(".mp4") or "mp4" in ct:
        return "mp4"
    # MPEG-TS: sync byte 0x47 at the 188-byte stride
    if (len(body) > 376 and body[0] == 0x47 and body[188] == 0x47) or low.endswith(".ts") or "mp2t" in ct:
        return "ts"
    if low.endswith(".mkv") or head[:4] == b"\x1a\x45\xdf\xa3":
        return "mkv"
    return "unknown"


_TOKEN_RE = re.compile(r"[?&](token|hash|md5|key|auth|expires|e|sig)=", re.I)
_EXPIRES_RE = re.compile(r"[?&](?:expires|e)=(\d{9,})", re.I)


async def _read_capped(resp: Any, cap: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        chunks.append(chunk)
        total += len(chunk)
        if total >= cap:
            break
    return b"".join(chunks)


async def _probe_one(real_url: str, *, country: str | None, ua: str | None = PROBE_UA) -> dict[str, Any]:
    """Probe a single channel. Returns the delivery facts (best-effort)."""
    out: dict[str, Any] = {"ok": False}
    headers = {"User-Agent": ua} if ua else {}
    resp = client = None
    orig_host = urlsplit(real_url).hostname or ""
    try:
        resp, client = await open_stream(
            real_url, headers=headers,
            timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT),
            follow_redirects=True, country=country,
        )
        out["status"] = int(resp.status_code)
        final = str(resp.url)
        out["finalHost"] = urlsplit(final).hostname or ""
        out["origHost"] = orig_host
        out["redirected"] = (urlsplit(final).hostname or "") != orig_host
        ctype = resp.headers.get("content-type", "")
        if resp.status_code >= 400:
            return out
        body = await _read_capped(resp, PER_SAMPLE_BYTES)
        container = _sniff_container(body, ctype, final)
        out["container"] = container
        # A panel says "no" with HTTP 200 far more often than with a 4xx: expired
        # subscription, simultaneous-connection limit, unauthorised IP, or a hotel/ISP
        # captive portal all return a small HTML (or JSON) page with a 200. Those are
        # NOT evidence of how the source delivers video — and `unknown` is not neutral,
        # `_derive_profile` routes it to the `else` branch (preferred="direct",
        # needs_proxy=False). Six such pages were measured producing confidence "high",
        # which is the level at which the serializer reroutes the WHOLE source.
        #
        # The rule is POSITIVE on purpose — a sample counts when it was recognised as a
        # MEDIA container. Listing the ways a panel can say no (html/json/xml/empty…)
        # would go stale the first time one answers in a format nobody predicted, and
        # the sniffer already separates all of them by BODY, so a wrong content-type
        # never demotes a real stream.
        if container == "unknown":
            return out
        out["ok"] = True
        if container == "ts":
            v, a = _parse_ts_codecs(body)
            out["vcodec"], out["acodec"] = v, a
            res = _parse_ts_resolution(body)
            if res:
                out.update(res)
        elif container == "hls":
            text = body.decode("utf-8", "ignore")
            v, a = _hls_codecs(text)
            out["vcodec"], out["acodec"] = v, a
            # First non-comment line = a segment or a sub-playlist.
            ref = next((ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")), None)
            if ref:
                out["segmentAddressing"] = "absolute" if re.match(r"https?://", ref) else "relative"
                seg_abs = urljoin(final, ref)
                out["segHost"] = urlsplit(seg_abs).hostname or ""
                # HTTPS segments only are safe to hand the client DIRECT: our proxy serves
                # the manifest over HTTPS, and an HTTPS manifest referencing HTTP segments
                # is MIXED CONTENT that AVPlay (and browsers) reject. An HTTP-only CDN must
                # use the full HTTPS relay instead.
                out["segHttps"] = urlsplit(seg_abs).scheme == "https"
                # Creds-in-PATH (Xtream /live/{user}/{pass}/x.ts) → unsafe to hand the
                # client direct. A hash path (/hls/{hash}/x.ts) is safe. Query tokens are fine.
                out["segPathCreds"] = bool(re.search(r"/live/[^/]+/[^/]+/", urlsplit(seg_abs).path, re.I))
                out["tokenized"] = bool(_TOKEN_RE.search(seg_abs))
                em = _EXPIRES_RE.search(seg_abs)
                if em:
                    out["expiresEpoch"] = int(em.group(1))
                # If it's a sub-playlist (master), fetch one level down for the real codec.
                if ref.lower().split("?")[0].endswith((".m3u8", ".m3u")) and not out.get("vcodec"):
                    out["isMaster"] = True
                # Sniff the first TS segment for the real codec (the H265-name trap killer).
                if not out.get("vcodec") and ".ts" in seg_abs.lower():
                    try:
                        sr, sc = await open_stream(
                            seg_abs, headers=headers,
                            timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT),
                            follow_redirects=True, country=country,
                        )
                        try:
                            sd = await _read_capped(sr, SEGMENT_SNIFF_BYTES)
                            out["segStatus"] = int(sr.status_code)
                            v2, a2 = _parse_ts_codecs(sd)
                            out["vcodec"] = out.get("vcodec") or v2
                            out["acodec"] = out.get("acodec") or a2
                            res = _parse_ts_resolution(sd)
                            if res:
                                out.update(res)
                        finally:
                            await sr.aclose()
                            await sc.aclose()
                    except Exception:
                        pass
    except Exception as e:
        out["error"] = type(e).__name__
    finally:
        if resp is not None:
            try:
                await resp.aclose()
            except Exception:
                pass
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass
    return out


def _stratified_sample(channels: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """Pick across distinct groups (not the first N — often one category) + a couple
    of random-ish picks, so a mixed-delivery source can't hide behind one group."""
    by_group: dict[str, list[dict[str, Any]]] = {}
    for c in channels:
        by_group.setdefault(str(c.get("group") or ""), []).append(c)
    picks: list[dict[str, Any]] = []
    groups = list(by_group.values())
    gi = 0
    # round-robin one per group until we hit n
    idx = [0] * len(groups)
    while len(picks) < n and groups:
        g = groups[gi % len(groups)]
        if idx[gi % len(groups)] < len(g):
            picks.append(g[idx[gi % len(groups)]])
            idx[gi % len(groups)] += 1
        gi += 1
        if gi > len(groups) * 4:  # all groups exhausted
            break
    return picks[:n]


def _derive_profile(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Fold the per-sample facts into ONE source playbackProfile (Decimal-safe)."""
    # `ok` AND a recognised media container. `_probe_one` already refuses to mark a
    # non-media response, so this is defence in depth at the place that DECIDES: an
    # `unknown` sample falls through to the `else` below (preferred="direct",
    # needs_proxy=False) and counts toward `confidence`, so letting one in here is
    # what turns a panel's "no" into a routing verdict for the whole source.
    ok = [s for s in samples if s.get("ok") and s.get("container") not in (None, "", "unknown")]
    containers = Counter(s.get("container") for s in ok if s.get("container"))
    vcodecs = Counter(s.get("vcodec") for s in ok if s.get("vcodec"))
    acodecs = Counter(s.get("acodec") for s in ok if s.get("acodec"))
    addr = Counter(s.get("segmentAddressing") for s in ok if s.get("segmentAddressing"))
    redirected = sum(1 for s in ok if s.get("redirected"))
    tokenized = sum(1 for s in ok if s.get("tokenized"))
    # Segments sit on an open CDN (the post-redirect host) and DON'T carry creds in their
    # path → the proxy can rewrite them to ABSOLUTE CDN URLs the native TV fetches direct.
    seg_on_cdn = sum(1 for s in ok if s.get("redirected") and s.get("segHost"))
    any_seg_path_creds = any(s.get("segPathCreds") for s in ok)
    # Every sampled segment must be HTTPS — else absolute-direct would be mixed content.
    seg_samples = [s for s in ok if s.get("segHost")]
    all_seg_https = bool(seg_samples) and all(s.get("segHttps") for s in seg_samples)

    container = containers.most_common(1)[0][0] if containers else "unknown"
    mixed = len(containers) > 1
    vcodec = vcodecs.most_common(1)[0][0] if vcodecs else None
    acodec = acodecs.most_common(1)[0][0] if acodecs else None
    addressing = addr.most_common(1)[0][0] if addr else None

    # An HLS source whose channels redirect to a CDN with RELATIVE segments is exactly
    # the case native AVPlay black-screens on → it NEEDS the redirect-normalizing proxy.
    is_hls = container == "hls"
    needs_proxy = bool(is_hls and (redirected or addressing == "relative"))
    # Manifest-only (absolute-direct) is safe ONLY when segments live on an open CDN host,
    # over HTTPS (no mixed content), with no per-segment password in the PATH. Otherwise the
    # full HTTPS relay is used (reliable, just more bandwidth) — the founder's HTTP-CDN
    # source falls here. (tokenised QUERY is fine — it's still an absolute HTTPS URL.)
    absolute_direct_ok = bool(needs_proxy and seg_on_cdn and not any_seg_path_creds and all_seg_https)

    if not is_hls and container in ("ts", "mp4", "mkv"):
        preferred = "direct"          # progressive plays natively, no proxy
        streaming_type = None
    elif is_hls and needs_proxy:
        preferred = "proxy"           # HLS-redirect → normalize through the proxy
        streaming_type = "HLS"
    elif is_hls:
        preferred = "hls"             # clean HLS plays direct
        streaming_type = "HLS"
    elif container == "dash":
        preferred = "proxy"
        streaming_type = "DASH"
    else:
        preferred = "direct"
        streaming_type = None

    # Confidence gates how aggressively the serializer reroutes a WHOLE source: only
    # high/medium are trusted. Be conservative so a clean source is never blanket-routed
    # through the proxy on thin evidence:
    #  • <2 ok samples → low (too little data),
    #  • MIXED delivery (a source serving some groups differently) → low (let the divergent
    #    channels self-discover per-channel instead of mis-stamping the whole source),
    #  • ≥EARLY_STOP_AGREE agreeing → high, ≥3 agreeing → medium, else low.
    if not ok or len(ok) < 2 or mixed:
        confidence = "low"
    elif len(ok) >= EARLY_STOP_AGREE:
        confidence = "high"
    elif len(ok) >= 3:
        confidence = "medium"
    else:
        confidence = "low"

    prof: dict[str, Any] = {
        "schemaVersion": Decimal(PROBE_SCHEMA_VERSION),
        "sampleCount": Decimal(len(samples)),
        "okCount": Decimal(len(ok)),
        "confidence": confidence,
        "container": "mixed" if mixed else container,
        "codecVideo": vcodec,
        "codecAudio": acodec,
        "preferredFeed": preferred,
        "streamingType": streaming_type,
        "segmentAddressing": addressing,
        "needsProxy": needs_proxy,
        "absoluteDirectOk": absolute_direct_ok,
        "tokenized": bool(tokenized),
    }

    # PLAYABILITY DISTRIBUTION (v2) — device-neutral FACTS the client turns into a
    # per-device verdict (a 1080p panel can't decode a >1088-tall/portrait frame; a 4K
    # panel or the phone can). We store the facts, never a "phoneOnly" boolean — the
    # verdict is the connected device's to make, so the catalog is never poisoned.
    res_ok = [s for s in ok if s.get("height") and s.get("width")]
    if res_ok:
        heights = [int(s["height"]) for s in res_ok]
        portrait_n = sum(1 for s in res_ok if s.get("orientation") == "portrait")
        prof["maxHeight"] = Decimal(max(heights))
        prof["modalHeight"] = Decimal(Counter(heights).most_common(1)[0][0])
        prof["pctPortrait"] = Decimal(round(100 * portrait_n / len(res_ok)))
        # The groups whose sampled channel was portrait — lets the serializer flag the
        # whole "vertical cam feeds" group (they share a format) without probing each one.
        pg = sorted({str(s.get("group") or "") for s in res_ok
                     if s.get("orientation") == "portrait" and s.get("group")})
        if pg:
            prof["portraitGroups"] = pg
    levels = [int(s["level"]) for s in ok if s.get("level")]
    if levels:
        prof["maxLevel"] = Decimal(max(levels))
    total_v = sum(vcodecs.values())
    if total_v and vcodecs.get("hevc"):
        prof["pctHevc"] = Decimal(round(100 * vcodecs["hevc"] / total_v))
    return prof


async def probe_source(
    channels: list[dict[str, Any]],
    *,
    unmask: Callable[[str], str] | None = None,
    country: str | None = None,
    sample_max: int = SAMPLE_MAX,
    probe_timeout: float = 45.0,
) -> dict[str, Any]:
    """Probe a source and return its Decimal-safe playbackProfile. Best-effort — never
    raises; a degraded probe returns confidence=low + conservative defaults so the
    serializer falls back to today's behavior (no regression)."""
    sample = _stratified_sample(channels, sample_max)
    sem = asyncio.Semaphore(CONCURRENCY)
    results: list[dict[str, Any]] = []

    async def run(ch: dict[str, Any]) -> None:
        url = str(ch.get("url") or "")
        if not url:
            return
        real = unmask(url) if unmask else url
        async with sem:
            r = await _probe_one(real, country=country)
        r["group"] = str(ch.get("group") or "")  # carry the group for per-group orientation
        results.append(r)

    # Run in batches so we can EARLY-STOP once the first agree.
    try:
        # ⚠️ ESTE PRAZO NÃO DESCARTA O TRABALHO QUE CRONOMETRA — e é por isso
        # que ele pode ser apertado no cadastro. `_derive_profile(results)` roda
        # FORA do `wait_for`, sobre as amostras que já terminaram (`results` é
        # preenchido por amostra, dentro de `run`). Um timeout preserva tudo que
        # concluiu; o perfil só sai com menos evidência, e `_derive_profile` já
        # rebaixa a `confidence` sozinho quando `okCount` é baixo.
        #
        # Medido contra um provedor real: ~1,6 s por amostra com concorrência 3,
        # então 5 amostras — o piso de `confidence: high` — levam ~3,4 s.
        await asyncio.wait_for(asyncio.gather(*(run(c) for c in sample)), timeout=probe_timeout)
    except (TimeoutError, Exception):
        pass

    prof = _derive_profile(results)
    prof["probedAt"] = Decimal(int(time.time()))
    log.info(
        "source_probe: %s samples, container=%s vcodec=%s preferred=%s needsProxy=%s absDirect=%s conf=%s",
        prof.get("okCount"), prof.get("container"), prof.get("codecVideo"),
        prof.get("preferredFeed"), prof.get("needsProxy"), prof.get("absoluteDirectOk"), prof.get("confidence"),
    )
    return prof
