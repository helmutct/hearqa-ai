"""Harvest an artist's catalogue from their own channel, ~100× cheaper."""

from __future__ import annotations

import asyncio
import re

from hearqa_ai.home.discovery import e_musica, identity, song_key, song_store
from hearqa_ai.home.discovery.search import SHORT_MAX_SECONDS, _DERIVATIVE_RX
from hearqa_ai.home.providers.lastfm import (
    canonical_artist,
    performs_track,
    remember_attribution,
)
from hearqa_ai.home.providers.youtube import (
    enrich_videos,
    is_unavailable as youtube_unavailable,
    list_channel_uploads,
    nao_tem_uploads as youtube_sem_uploads,
)
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

MIN_TRACK_SECONDS = SHORT_MAX_SECONDS

MAX_TRACK_SECONDS = 15 * 60

# YouTube's "Music" category. An artist channel still posts interviews and
# behind-the-scenes footage, and those are not tracks.
#: Reexportado de `e_musica`, a ÚNICA definição desta constante.
MUSIC_CATEGORY = e_musica.MUSIC_CATEGORY

# One page is 1 unit for 50 ids. Two calls (uploads + enrich) per page, so a
# page of 50 costs 2 units — the whole quoted ~0.04 u/track.
_PAGE = 50

_GRAVAR_POR_CANAL = 30


# A channel brands itself; the branding is not part of the artist's name.
# "acdcVEVO" → "acdc", "Queen Official" → "Queen", "AC/DC - Topic" → "AC/DC".

# An official channel titles uploads "<Artist> - <Song> (Official Video)". The
# song is what LRCLIB and Last.fm are asked about, so the artist prefix has to
# come off — otherwise every attribution lookup asks for the wrong string.
_TITLE_ARTIST_PREFIX_RX = re.compile(r"^\s*(?P<artist>.{1,60}?)\s+[-–—]\s+(?P<song>.+)$")

# Trailing provenance an official channel adds. Kept deliberately narrow: only
# strip a bracketed tail that is entirely provenance, never one that could be
# part of the song ("(I Can't Get No) Satisfaction" must survive).
_TITLE_PROVENANCE_RX = re.compile(
    r"\s*[\(\[]\s*(?:official\s+)?(?:music\s+)?(?:video|audio|lyric\s?s?(?:\s+video)?|"
    r"visualizer|hd|4k|remaster(?:ed)?(?:\s+\d{4})?)\s*[\)\]]\s*$",
    re.IGNORECASE,
)


def channel_artist(channel_title: str) -> str:
    """The artist a channel's NAME asserts, with branding removed."""
    name = identity.strip_channel_branding(channel_title)
    return name or (channel_title or "").strip()


def split_title(raw_title: str, *, artist_hint: str = "") -> tuple[str, str | None]:
    """Split "<Artist> - <Song> (Official Video)" into `(song, artist_or_None)`."""
    title = _TITLE_PROVENANCE_RX.sub("", (raw_title or "").strip()).strip()

    m = _TITLE_ARTIST_PREFIX_RX.match(title)
    if m:
        prefix, song = m.group("artist").strip(), m.group("song").strip()
        if not _unbalanced(prefix):
            # Only treat the prefix as an artist when it IS the channel's
            # artist. Otherwise "Love - Everlasting" loses half its name.
            if artist_hint and _artists_agree(prefix, artist_hint):
                return song, prefix
            return title, None

    # "<Artist>: <Song>" — Metallica's channel titles uploads this way. Without
    # it "Metallica: Fixxxer" was stored under the key `metallica fixxxer`
    # rather than `fixxxer`, so asking for the song by name missed its own row.
    c = _TITLE_COLON_PREFIX_RX.match(title)
    if c and artist_hint and _artists_agree(c.group("artist").strip(), artist_hint):
        song = c.group("song").strip()
        # Drop a trailing "(Live - ..., July 3, 2026)" style parenthetical: it
        # is provenance, and leaving it in the key means the same song stores a
        # separate permanent row per performance date.
        song = _TRAILING_PARENTHETICAL_RX.sub("", song).strip() or song
        return song, c.group("artist").strip()

    return title, None


# "<Artist>: <Song>" — the shape Metallica's own channel uses ("Metallica:
# Fixxxer"). Split ONLY when the prefix IS the channel's artist, so a title
# whose colon is part of the work ("UNSHATTER: Coming Soon...") is untouched.
_TITLE_COLON_PREFIX_RX = re.compile(r"^\s*(?P<artist>[^:]{1,60}?)\s*:\s+(?P<song>.+)$")

_TRAILING_PARENTHETICAL_RX = re.compile(r"\s*[\(\[][^\(\)\[\]]*[\)\]]\s*$")


def _unbalanced(text: str) -> bool:
    """True when `text` leaves a bracket open — i.e. it ends mid-parenthetical."""
    for opener, closer in (("(", ")"), ("[", "]"), ("{", "}")):
        if text.count(opener) > text.count(closer):
            return True
    return False


def _artists_agree(claimed: str, canonical: str) -> bool:
    """True when two attributions name the same performer."""
    a = identity.normalise(claimed).replace(" ", "")
    b = identity.normalise(canonical).replace(" ", "")
    if not a or not b:
        return False
    return a in b or b in a


async def harvest_channel(
    channel_id: str, *, max_tracks: int = 200, verify_attribution: bool = True,
) -> list[dict]:
    """Tracks from a channel that survive the quality and attribution gates."""
    if not channel_id:
        return []
    # `kept` is passed IN so a failure on page 3 does not throw away the
    # verified tracks from pages 1-2. Those already survived both gates and
    # already cost quota; discarding them would mean re-paying for them.
    kept: list[dict] = []
    try:
        await _harvest(
            channel_id, kept,
            max_tracks=max_tracks, verify_attribution=verify_attribution,
        )
    except Exception as exc:  # the boundary: enumeration must never take a caller down
        log.warning(
            "harvest_channel_failed",
            channel=channel_id[:30], error=str(exc), salvaged=len(kept),
        )
    kept = _drop_variant_families(kept, channel_id)
    return await _drop_non_songs(kept, channel_id)


async def priorizar_os_hits(
    tracks: list[dict], artista: str, *, teto: int
) -> list[dict]:
    """Ordena a colheita pelos HITS DO PRÓPRIO ARTISTA, e corta no teto."""
    if not tracks or not artista:
        return tracks[:teto]
    from hearqa_ai.home.discovery import fame, identity

    chave = identity.artist_key(artista)
    try:
        from hearqa_ai.home.providers.lastfm import em_quantas_cenas

        proporcoes = await em_quantas_cenas()
    except Exception as exc:  # noqa: BLE001 - sem tabela, colhe como antes
        log.info("harvest_sem_tabela", artist=artista[:40], error=str(exc)[:80])
        return tracks[:teto]
    #: Os títulos DESTE intérprete que as cenas reconhecem. Não é uma medida
    #: dele — é o vocabulário contra o qual o título do vídeo é casado.
    cenas_do_titulo = {t: n for (a, t), n in proporcoes.items() if a == chave}
    nomes = set(cenas_do_titulo)

    def posto(t: dict) -> tuple[int, int]:
        titulo = identity.clean_title(str(t.get("title") or ""), artist=artista)
        casada = (
            identity.musica_do_titulo(titulo, nomes)
            or identity.hit_que_contem(titulo, nomes)
        )
        if not casada:
            return (1, 0)
        # ⚠️ MAIS CENAS PRIMEIRO — a música que mais gente reconhece encabeça a
        # colheita. Antes era a ordem do catálogo do intérprete, que dizia
        # apenas "é o topo DELE".
        return (0, -int(cenas_do_titulo.get(casada, 0)))

    ordenadas = sorted(tracks, key=posto)
    hits = sum(1 for t in ordenadas if posto(t)[0] == 0)
    log.info(
        "harvest_priorizada",
        artist=artista[:40], total=len(tracks), hits=hits, teto=teto,
    )
    return ordenadas[:teto]


async def _drop_non_songs(kept: list[dict], channel_id: str = "") -> list[dict]:
    """Remove uploads that are not song recordings."""
    if not kept:
        return kept
    try:
        from hearqa_ai.home.discovery.classify import non_song_indexes

        drop = await non_song_indexes([r.get("title") or "" for r in kept])
    except Exception as exc:  # classification is an improvement, not a gate
        log.info("harvest_classify_failed", channel=channel_id[:30], error=str(exc))
        return kept
    if not drop:
        return kept
    out = [r for i, r in enumerate(kept) if i not in drop]
    log.info(
        "harvest_dropped_non_songs",
        channel=channel_id[:30], dropped=len(kept) - len(out), kept=len(out),
    )
    return out


# How many "<stem> - <something>" siblings before the family is machine-made.
# 3 is deliberately loose: an artist legitimately has "Song - Live" and
# "Song - Acoustic", and those two should survive.
_VARIANT_FAMILY_MIN = 3


def _drop_variant_families(kept: list[dict], channel_id: str = "") -> list[dict]:
    """Remove algorithmically-generated variant sets from a harvest."""
    if len(kept) < _VARIANT_FAMILY_MIN:
        return kept

    families: dict[str, list[dict]] = {}
    for row in kept:
        title = (row.get("title") or "")
        # Only titles that HAVE a separator can form a family — a bare title
        # ("Numb") is never a variant of anything.
        stem = title.split(" - ")[0].strip().casefold() if " - " in title else ""
        families.setdefault(stem, []).append(row)

    dropped = 0
    out: list[dict] = []
    for stem, rows in families.items():
        if stem and len(rows) >= _VARIANT_FAMILY_MIN:
            dropped += len(rows)
            log.info(
                "harvest_dropped_variant_family",
                channel=channel_id[:30], stem=stem[:40], count=len(rows),
            )
            continue
        out.extend(rows)
    if dropped:
        log.info(
            "harvest_variant_families_filtered",
            channel=channel_id[:30], dropped=dropped, kept=len(out),
        )
    return out


async def _harvest(
    channel_id: str, kept: list[dict], *, max_tracks: int, verify_attribution: bool,
) -> None:
    """The harvest itself, appending into `kept`. May raise; `harvest_channel`
    is the safety net and keeps whatever was collected before the failure."""

    seen: set[str] = set()
    page_token: str | None = None
    pages = max(1, -(-int(max_tracks or _PAGE) // _PAGE))  # ceil

    for _ in range(pages):
        candidatas: list[dict] = []
        ids, page_token = await list_channel_uploads(
            channel_id, limit=_PAGE, page_token=page_token
        )
        if not ids:
            break

        details = await enrich_videos(ids)
        for vid in ids:
            if len(kept) + len(candidatas) >= max_tracks:
                break
            meta = details.get(vid)
            if not meta:
                continue  # unenriched: no duration, so no way to judge it

            duration = meta.get("durationSeconds") or 0
            if meta.get("categoryId") != MUSIC_CATEGORY:
                continue
            if not (MIN_TRACK_SECONDS <= duration <= MAX_TRACK_SECONDS):
                continue

            channel_name = channel_artist(meta.get("channelTitle") or "")
            claimed = (meta.get("claimedArtist") or "").strip() or channel_name
            if not claimed:
                continue

            # An official channel titles uploads "<Artist> - <Song>"; a Topic
            # channel titles them "<Song>". Attribution lookups need the song.
            title, _prefix = split_title(meta.get("title") or "", artist_hint=claimed)
            if not title:
                continue

            if _DERIVATIVE_RX.search(title):
                continue

            # One track per title per channel. An artist re-uploads remasters
            # and radio edits, and the index stores one answer per track.
            dedupe = title.casefold()
            if dedupe in seen:
                continue

            # O PORTÃO NÃO RODA AQUI — ver `_julgadas`. Os filtros acima são
            # locais e baratos; este laço só monta a lista de candidatas.
            seen.add(dedupe)
            candidatas.append(
                {
                    "videoId": vid,
                    "title": title,
                    "artist": claimed,
                    "durationSeconds": int(duration),
                    # ⚠️ A ÚNICA MEDIDA QUE COMPARA DUAS GRAVAÇÕES DA MESMA
                    # MÚSICA. Ela não julga fama (o vídeo obscuro de um hit
                    # tem poucas views); ela escolhe QUAL upload tocar.
                    "viewCount": meta.get("viewCount"),
                    "channelId": channel_id,
                }
            )

        kept.extend(await _julgadas(candidatas, verify_attribution))

        if not page_token or len(kept) >= max_tracks:
            break

    log.info("harvest_channel_done", channel=channel_id[:30], kept=len(kept))


_PORTOES_SIMULTANEOS = 8


async def _julgadas(
    candidatas: list[dict], verify_attribution: bool
) -> list[dict]:
    """As candidatas que o portão de atribuição aprova, julgadas EM PARALELO."""
    if not candidatas:
        return []
    if not verify_attribution:
        return candidatas

    primeira = candidatas[0]
    canal = primeira["artist"]
    if canal not in _ARTISTA_DO_CANAL:
        try:
            from hearqa_ai.shared.artist_of_upload import artists_of

            nomes = await artists_of([(primeira["title"], canal)])
            _ARTISTA_DO_CANAL[canal] = (nomes or [None])[0]
        except Exception as exc:  # noqa: BLE001 - cada faixa ainda é julgada
            log.info("harvest_gate_warmup_failed", error=type(exc).__name__)

    limite = asyncio.Semaphore(_PORTOES_SIMULTANEOS)

    async def _julga(row: dict) -> dict | None:
        claimed, title = row["artist"], row["title"]
        async with limite:
            try:
                artist = await _artista_do_canal(claimed, title)
                if artist is None:
                    artist = await _artista_pelo_modelo(claimed, title)
                if artist is None:
                    log.info(
                        "harvest_rejected_attribution",
                        title=title[:40], claimed=claimed[:40],
                    )
                    return None
                truth = await canonical_artist(title)
            except Exception as exc:  # noqa: BLE001 - ver o docstring
                log.info("harvest_gate_failed", error=type(exc).__name__)
                return None
        if truth and _artists_agree(claimed, truth):
            artist = truth
        return {**row, "artist": artist}

    julgadas = await asyncio.gather(
        *(_julga(r) for r in candidatas), return_exceptions=True
    )
    return [r for r in julgadas if isinstance(r, dict)]


_ARTISTA_DO_CANAL: dict[str, str | None] = {}


async def _artista_pelo_modelo(canal: str, titulo: str) -> str | None:
    """O artista, lido do upload pelo modelo, e CONFIRMADO pela fonte."""
    from hearqa_ai.shared.nome_real import nomes_reais

    try:
        lidos = await nomes_reais([(canal, titulo)])
    except Exception:  # noqa: BLE001 - sem modelo, o portão decide como antes
        return None
    lido = (lidos or [None])[0]
    if lido is None or not lido.is_song or not lido.artist or not lido.title:
        return None
    if not _artists_agree(canal, lido.artist):
        return None
    try:
        if await performs_track(lido.artist, lido.title):
            return lido.artist
    except Exception:  # noqa: BLE001 - sem confirmação, não se aceita
        return None
    return None


async def _artista_do_canal(canal: str, titulo: str) -> str | None:
    """O artista deste canal, ou `None` se ele não canta esta faixa."""
    if canal not in _ARTISTA_DO_CANAL:
        resolvido: str | None = None
        try:
            from hearqa_ai.shared.artist_of_upload import artists_of

            nomes = await artists_of([(titulo, canal)])
            resolvido = (nomes or [None])[0]
        except Exception as exc:  # noqa: BLE001 - abstenção, nunca uma parada
            log.warning("harvest_artist_resolve_failed", error=str(exc)[:120])
        _ARTISTA_DO_CANAL[canal] = resolvido

    nome = _ARTISTA_DO_CANAL[canal] or canal
    if await performs_track(nome, titulo):
        return nome
    # O nome resolvido não confirmou; o do canal ainda pode confirmar (o
    # resolvedor pode ter errado, e o portão é quem tem a palavra final).
    if nome != canal and await performs_track(canal, titulo):
        return canal
    return None


async def harvest_and_bank(
    channel_id: str, *, channel_title: str = "", max_tracks: int = 50
) -> int:
    """Colhe um canal e grava o que ele rende. Devolve quantas faixas entraram."""
    if youtube_unavailable():
        return 0
    # A RECLAMAÇÃO É ANTES DA COLHEITA, para que dois contêineres não paguem
    # pelo mesmo canal — eles são efêmeros e paralelos, então um conjunto em
    # memória só deduplica dentro de um.
    if not await song_store.claim_harvest(channel_id):
        return 0
    try:
        tracks = await harvest_channel(channel_id, max_tracks=max_tracks)
    except Exception as exc:  # noqa: BLE001
        log.warning("harvest_failed", channel=channel_id[:30], error=str(exc)[:120])
        await song_store.release_harvest_claim(channel_id)
        return 0

    # OS HITS PRIMEIRO, e só então o teto. Sem isto a colheita despejava a
    # discografia: 91 faixas de Falamansa das quais 2 eram famosas.
    tracks = await priorizar_os_hits(
        tracks, channel_title, teto=_GRAVAR_POR_CANAL
    )

    if not tracks:
        # ⚠️ SÓ DEVOLVE A RECLAMAÇÃO SE O CANAL PUDER RENDER DEPOIS. Um canal
        # que respondeu 404 não tem playlist de uploads e nunca terá — devolver
        # a reclamação o põe de volta no topo da fila da varredura, que tenta
        # os mesmos três toda execução. Medido: 3 execuções seguidas colheram
        # ZERO, presas em dois canais `- Topic`.
        #
        # O docstring de `release_harvest_claim` explica por que ela existe —
        # *"sem isto um canal que não rendeu NADA desta vez é aposentado para
        # sempre"* — e isso é certo para um canal vazio, errado para um que não
        # tem como ser enumerado.
        if not youtube_sem_uploads(channel_id):
            await song_store.release_harvest_claim(channel_id)
        return 0

    sem = asyncio.Semaphore(12)

    async def _bank_one(t: dict) -> None:
        key = song_key.parts(t["artist"], t["title"])
        if not key:
            return
        if key.title_key == key.artist_key:
            try:
                if not await performs_track(t["artist"], t["title"]):
                    log.info(
                        "harvest_chave_degenerada_recusada",
                        artist=str(t["artist"])[:40], title=str(t["title"])[:40],
                    )
                    return
            except Exception as exc:  # noqa: BLE001 - sem fonte, não inventa
                # ABSTENÇÃO NÃO É APROVAÇÃO: sem confirmação, a linha degenerada
                # não é escrita. Uma chave `x|x` errada polui para sempre (índice
                # sem TTL); uma faixa não gravada volta na próxima colheita.
                log.info(
                    "harvest_chave_degenerada_sem_fonte",
                    error=type(exc).__name__,
                )
                return
        async with sem:
            try:
                await song_store.upsert(
                    key,
                    [{
                        "videoId": t["videoId"],
                        "title": t["title"],
                        "artist": t["artist"],
                        "durationSeconds": t["durationSeconds"],
                        "viewCount": t.get("viewCount"),
                        "srcKind": "youtube",
                        # O canal de onde veio — conhecido com certeza aqui, e
                        # é o que permite reencontrar este artista depois sem
                        # pagar uma busca para redescobrir o canal.
                        "channelId": t.get("channelId") or channel_id,
                    }],
                    artist_raw=t["artist"],
                    title_raw=t["title"],
                )
            except Exception as exc:  # noqa: BLE001 - uma linha não para o resto
                log.info("harvest_upsert_failed", error=str(exc)[:120])

    await asyncio.gather(*[_bank_one(t) for t in tracks], return_exceptions=True)

    # SEM ISTO AS LINHAS ACIMA SÃO INALCANÇÁVEIS. Ver o docstring.
    await asyncio.gather(
        *[remember_attribution(t["artist"], t["title"]) for t in tracks],
        return_exceptions=True,
    )
    log.info(
        "harvest_banked",
        channel=(channel_title or channel_id)[:40], tracks=len(tracks),
    )
    return len(tracks)
