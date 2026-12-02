"""EPG-native "live now" — what's actually on the user's OWN sports channels,
read straight from the GUIDE. No external fixtures API, no broadcaster guessing:
the EPG already says which channel airs "Brasil x Sérvia" and when.

Two layers — frugal + quality, mirroring the `iptv/genre.py` philosophy:

  1. GLOBAL title classifier — the small LLM reads each DISTINCT programme title
     (mojibaked + any language) into {is_event, sport, side_a, side_b, competition}.
     Cached forever by folded-title hash, so a title classifies ONCE for all users,
     real matches are separated from studio filler, and "Esc�cia x Brasil" is read
     as Scotland x Brazil (a regex can't; that's why the founder said use an LLM).
  2. PER-SOURCE result cache — the EPG scan + classification run once per source
     per ~10 min, keyed on the source `bodyHash` + a TTL, shared across the user's
     loads and other users of the same source. Invalidates on a real refresh
     (bodyHash changes) so transient World-Cup channels appear/vanish correctly.

Team matching is multilingual + LLM-derived too (one alias-expansion call per team,
cached) — never a brittle raw-title regex.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import unicodedata
from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.iptv.cache import get_source_meta, list_user_sources, load_channels, load_epg_window
from hearqa_ai.iptv.charset import fold_text
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import (
    get_item,
    get_items,
    put_item,
    put_items,
    query_by_pk_with_sk_prefix,
    ttl_attrs,
)

log = get_logger(__name__)

CLASS_VERSION = 2                  # bump to re-classify every title
# Codec / resolution / quality tags that decorate lazy-EPG channel-name titles
# ("SporTV 6 H265", "ESPN HD FHD"). Used by the deterministic channel-name-echo
# guard — NOT a content signal, so stripped before deciding "is there any event
# text here at all". Folded (lowercase, accent-free) to match fold_text output.
_QUALITY_TOKENS = frozenset({
    "h265", "hevc", "h264", "avc", "mpeg", "mpeg2", "ts", "hls", "raw",
    "sd", "hd", "hq", "sq", "fhd", "uhd", "2k", "4k", "8k",
    "1080p", "1080", "720p", "720", "480p", "480", "576p", "540p", "360p",
    "50fps", "60fps", "fps", "alt", "alt1", "alt2", "backup", "bkp", "vip",
})
_CLASS_PK = "IPTV#LIVEEVENT"
_CLASS_TTL = 180 * 86400
_ALIAS_PK = "IPTV#TEAMALIAS"
_ALIAS_TTL = 180 * 86400
_RESULT_PK = "IPTV#LIVENOW"
#: ⚠️ ESTE NÚMERO JÁ ESTEVE ERRADO NOS DOIS SENTIDOS.
#:
#: **600 s era curto demais.** O refresh só aquece este cache quando o guia MUDA
#: — medido em produção: 4 aquecimentos em 7 dias, ~6-9 h de intervalo. Com TTL
#: de 10 min o aquecimento cobria os primeiros 10 min de uma janela de 7 h, e
#: ~97% das aberturas repagavam a varredura de EPG + a classificação por LLM.
#: `/v1/iptv/live-now` levava 22 s, medido no navegador contra produção.
#:
#: **12 h era longo demais, e ESVAZIAVA A FILEIRA.** Eu tratei o blob como "a
#: lista de eventos, só com o `state` velho". Não é: `_compute_source` FILTRA
#: pela janela `(-3h, +6h)` NO INSTANTE em que computa. Um blob das 02:00 contém
#: os jogos de 23:00 às 08:00 — servido às 12:00, quando a janela pedida é
#: 09:00-18:00, ele não tem NENHUM evento válido. Recalcular o `state` não
#: salva: os jogos que faltam nunca estiveram lá. Relatado como *"ontem abria
#: com evento na primeira linha, não mostra mais"*.
#:
#: O teto real é `_WINDOW_FWD` (6 h): passado isso, o fim do blob encontra o
#: início da janela nova e a interseção é vazia. Mas a fileira mostra o que está
#: AO VIVO, e um blob de 5 h atrás só tem o rabo — quase nada acontecendo agora.
#: 45 min mantém a fileira honesta e ainda evita ~98% das recomputações que o
#: TTL de 10 min causava.
#:
#: ⚠️ E O TTL SOZINHO NÃO BASTA: `live_now_for_source` recomputa quando a
#: releitura esvazia, porque um blob dentro do TTL ainda pode não ter nada para
#: a hora atual (uma madrugada sem jogos, uma janela que deslizou). Sem isso, o
#: TTL vira uma aposta sobre quando o conteúdo envelhece.
_RESULT_TTL = 45 * 60
#: Teto de times consultados por pergunta. A grade ao vivo de um usuário tem
#: dezenas de partidas, não centenas — e sem teto uma grade grande viraria
#: dezenas de leituras (e, para times inéditos, de chamadas de modelo) num
#: turno de conversa. O trabalho é limitado ANTES de começar, nunca por prazo.
_ALIAS_SIDES_MAX = 12

#: Sinal de "esta fonte tem muitos canais de esporte" — só para log. NÃO corta
#: mais nada: cortar canais descartava conteúdo por posição (ver `_compute_source`).
_MAX_SPORTS_CHANNELS = 80
#: ⚠️ O TETO REAL, e ele fica sobre TÍTULOS ÚNICOS porque é o título que custa
#: uma chamada de LLM — não o canal. Dimensionado da medição que o comentário de
#: `_CLASSIFY_CONCURRENCY` abaixo já registrava: 80 canais × 9 h davam 400-700
#: títulos. 900 cobre com folga a fonte real INTEIRA (130 canais, sem corte) e
#: ainda limita uma fonte patológica. Quase todos são acerto de cache
#: (`IPTV#LIVEEVENT` tem 2.034 linhas em produção, TTL de 180 dias), então o
#: custo marginal de subir o teto é pequeno; o de cortar canais era conteúdo.
_MAX_TITLES = 900
# Per-source queryable live-event ENTITY index (Wave 4). Additive to the blob
# result cache above: the blob serves "everything live now" in one read; these
# per-event rows make events queryable by start-time range / competition without
# re-scanning the EPG + re-classifying (e.g. a future "upcoming on my sports
# channels" or a kickoff reminder). Per-source (events reference that source's
# channels — never a cross-user global index). Auto-evict via the real `ttl`
# attribute once an event has ended.
_EVENTS_PK_PREFIX = "IPTV#EVENTS#"
_WINDOW_BACK = 3 * 3600
_WINDOW_FWD = 6 * 3600
_BATCH = 30
# ⚠️ TETO DE CHAMADAS SIMULTÂNEAS ao Bedrock. Não há limite no número de títulos
# que podem chegar (80 canais × 9 h ≈ 400-700), então um `gather` solto dispararia
# 24+ chamadas de uma vez e trocaria lentidão por throttling. 6 mantém o ganho
# quase inteiro (24 lotes viram 4 ondas em vez de 24) sem fazer isso.
_CLASSIFY_CONCURRENCY = 6
_SPORTS_GENRES = ("sports", "ppv_events")


def _norm(s: str | None) -> str:
    if not s:
        return ""
    stripped = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    return stripped.lower().strip()


def _hash(folded: str) -> str:
    return hashlib.sha1(folded.encode("utf-8")).hexdigest()[:16]


# --- Global title classifier (LLM, cached forever) --------------------------

_CLASS_PROMPT = """\
You read TV programme entries from a sports channel's guide and extract structured
info. Each entry combines the guide's text fields for one programme (title, and when
present sub-title / description / category, joined by " — ") because broadcasters put
the match name in different fields. Entries come in ANY language and are often
MOJIBAKED (charset-corrupted) — read through the corruption: "Su��a x Canad�" =
"Suíça x Canadá" (Switzerland x Canada); "Esc�cia x Brasil" = "Escócia x Brasil"
(Scotland x Brazil).

For each input entry return:
  - is_event: true ONLY for a real live sports COMPETITION (a match, game, race,
    fight, tournament session). false for studio shows, news, highlights, warm-ups,
    talk shows, previews, or generic channel/"Ao Vivo" filler with no competitors.
    ALSO false when the entry is just a CHANNEL NAME + codec/quality tag and names no
    event — e.g. "SporTV 6 H265", "ESPN HD", "Premiere Clubes 2 FHD", "Canal 4K": a
    channel label is not a programme.
  - sport: soccer | basketball | tennis | motorsport | fighting | volleyball |
    american_football | baseball | hockey | golf | other — or "" if unclear.
  - side_a / side_b: the two teams/competitors, CORRECTED from any mojibake to
    their normal names. For an event with no two sides (a race, a session), leave
    side_b "".
  - competition: the league/tournament ("Copa do Mundo", "Champions League",
    "Wimbledon", "NBA"...) or "".
Return `title` VERBATIM (the original input, corruption and all). If a title lists
MULTIPLE matches ("A x B / C x D"), use the FIRST pair."""


class _TitleClass(BaseModel):
    title: str = Field(description="the input title, verbatim")
    is_event: bool = False
    sport: str = ""
    side_a: str = ""
    side_b: str = ""
    competition: str = ""


class _ClassResult(BaseModel):
    items: list[_TitleClass]


@lru_cache(maxsize=1)
def _class_agent() -> Agent:
    # Nova LITE (not Micro): mojibake correction + team extraction is harder than
    # plain group classification, and it's cached forever so the cost is negligible.
    settings = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_fallback_model_id),
        system_prompt=_CLASS_PROMPT,
        output_type=_ClassResult,
        model_settings={"temperature": 0.0},
    )


def _empty_class() -> dict:
    return {"is_event": False, "sport": "", "side_a": "", "side_b": "", "competition": ""}


def _programme_text(p: dict) -> str:
    """The full text a broadcaster might hide the match name in, combined + deduped:
    title, sub-title, description, category. Feeding ALL of it to the classifier means
    the event is read from whichever field the provider used — the guide format
    (XMLTV) is standard, but WHICH field carries the match is not. Still ONE
    classification per distinct combined text ever (content-hash cache), so no extra
    per-refresh LLM cost. Each field is length-capped so a long synopsis can't bloat
    the LLM input or fragment the cache key."""
    parts: list[str] = []
    seen: set[str] = set()
    for key, cap in (("title", 120), ("subTitle", 120), ("description", 240), ("category", 60)):
        v = str(p.get(key) or "").strip()[:cap]
        if not v:
            continue
        folded = fold_text(v)
        if folded in seen:                       # skip a field that just repeats another
            continue
        seen.add(folded)
        parts.append(v)
    return " — ".join(parts)


def _is_channel_name_echo(text: str, channel_name: str) -> bool:
    """True when a programme's whole text reduces to the channel name plus codec/quality
    tags — lazy-EPG filler (guide sets every programme's title = the channel name), never
    a real event. Deterministic token comparison (no regex, no LLM): remove the channel's
    own tokens and the quality tags; if NOTHING is left, there is no event content to read,
    so we drop it BEFORE it can be mis-classified as one. Conservative — any real word
    (a team, a competition, "x"/"vs") survives and the entry is kept."""
    chan_tokens = set(fold_text(channel_name).split())
    if not chan_tokens:
        return False
    content = set(fold_text(text).split()) - chan_tokens - _QUALITY_TOKENS
    return not content


async def _classify_llm(titles: list[str]) -> dict[str, dict]:
    """⚠️ OS LOTES CORREM EM PARALELO — e este era o último `await` em série do
    arquivo, num arquivo que já usa `asyncio.gather` em cinco outros lugares.

    MEDIDO no navegador, contra produção: `/v1/iptv/live-now` levou **22.297 ms**
    numa carga da tela inicial, com todos os outros endpoints da Home abaixo de
    1 s. A conta bate: 80 canais de esporte × uma janela de 9 h dão 400-700
    títulos distintos, que em lotes de 30 são 14-24 chamadas de LLM — em série.

    ⚠️ E O COMENTÁRIO DE `live_now_for_user` JÁ DESCREVE ESTE MESMO BUG, no laço
    de `team_aliases`, medido em 4289 ms → 332 ms ao paralelizar. Era o mesmo
    defeito, no mesmo arquivo, corrigido num laço e deixado no outro.

    ⚠️ COM SEMÁFORO, não `gather` solto: não há teto no número de títulos, então
    uma fonte grande dispararia 24+ chamadas simultâneas ao Bedrock e trocaria
    lentidão por throttling. O limite segue o idioma que o serviço já usa
    (`home/providers/internet_archive.py`, `youtube_oembed.py`).
    """
    out: dict[str, dict] = {}
    chunks = [titles[i:i + _BATCH] for i in range(0, len(titles), _BATCH)]
    sem = asyncio.Semaphore(_CLASSIFY_CONCURRENCY)

    async def _one(chunk: list[str]) -> dict[str, object]:
        async with sem:
            try:
                result = await _class_agent().run("TITLES:\n" + "\n".join(chunk))
                return {o.title: o for o in result.output.items}
            except Exception:
                log.warning("livenow_classify_llm_failed", exc_info=True)
                return {}

    # ⚠️ Um lote que falhe NÃO pode derrubar os outros: `_one` já devolve `{}` no
    # except, e os títulos daquele lote caem em `_empty_class()` abaixo — o mesmo
    # comportamento da versão em série.
    per_chunk = await asyncio.gather(*[_one(c) for c in chunks])
    for chunk, by_title in zip(chunks, per_chunk, strict=True):
        for t in chunk:
            o = by_title.get(t)
            out[t] = {
                "is_event": bool(o.is_event), "sport": o.sport or "",
                "side_a": o.side_a or "", "side_b": o.side_b or "",
                "competition": o.competition or "",
            } if o else _empty_class()
    return out


async def classify_titles(titles: list[str]) -> dict[str, dict]:
    """``{raw_title: {is_event, sport, side_a, side_b, competition}}``. Global-cache
    first (folded-title hash), LLM only the uncached residual, persist forever."""
    distinct = [t for t in dict.fromkeys(titles) if t and t.strip()]
    if not distinct:
        return {}
    hash_of = {t: _hash(fold_text(t)) for t in distinct}
    try:
        cached = await get_items([(_CLASS_PK, f"{CLASS_VERSION}#{h}") for h in set(hash_of.values())])
    except Exception:
        cached = {}
    result: dict[str, dict] = {}
    todo: list[str] = []
    for t in distinct:
        row = cached.get((_CLASS_PK, f"{CLASS_VERSION}#{hash_of[t]}"))
        if row and row.get("data"):
            try:
                result[t] = json.loads(str(row["data"]))
                continue
            except (ValueError, TypeError):
                pass
        todo.append(t)
    if todo:
        fresh = await _classify_llm(todo)
        result.update(fresh)
        items, seen = [], set()
        for t, cls in fresh.items():
            h = hash_of[t]
            if h in seen:
                continue
            seen.add(h)
            items.append({"PK": _CLASS_PK, "SK": f"{CLASS_VERSION}#{h}",
                          "data": json.dumps(cls, ensure_ascii=False),
                          # The ONLY attribute DynamoDB evicts on.
                          **ttl_attrs(int(time.time()) + _CLASS_TTL)})
        try:
            await put_items(items)
        except Exception:
            log.warning("livenow_classify_cache_write_failed", exc_info=True)
    return result


# --- Per-source live schedule (cached by bodyHash + TTL) --------------------

def _state(start: int, stop: int, now: int) -> str:
    if start <= now < stop:
        return "live"
    return "upcoming" if start > now else "final"


_STATE_RANK = {"live": 0, "upcoming": 1, "final": 2}


async def _compute_source(source_id: str, now: int) -> list[dict]:
    try:
        channels = await load_channels(source_id)
    except Exception:
        log.warning("livenow_load_channels_failed", source_id=source_id, exc_info=True)
        return []
    # ⚠️ DUAS PERGUNTAS DIFERENTES, e juntá-las era um bug medido em produção.
    # `tvgId` é o que permite CASAR o guia — legítimo exigir para ler EPG. Não é
    # o que define um canal como esportivo. Medido nas fontes reais: a fonte A
    # tem 99% dos canais com `tvgId` (o requisito nunca doeu), mas a fonte B tem
    # 22% — e de seus 89 canais de esporte, 66 sumiam da trilha de eventos sem
    # que nada errasse. Contar quantos ficaram de fora é o sinal que faltava
    # para distinguir "esta fonte não tem esportes" de "esta fonte não tem guia".
    todos_esportes = [c for c in channels if str(c.get("genre") or "") in _SPORTS_GENRES]
    sports = [c for c in todos_esportes if c.get("tvgId")]
    if len(sports) < len(todos_esportes):
        log.info(
            "livenow_sports_sem_epg", source_id=source_id,
            com_epg=len(sports), total=len(todos_esportes),
        )
    if not sports:
        return []
    # ⚠️ NÃO CORTAR AQUI, E ISSO É UMA CORREÇÃO DE UMA CORREÇÃO.
    #
    # O corte `sports[:80]` descartava na ordem de inserção do DynamoDB: dos 130
    # elegíveis da fonte real, os 50 perdidos incluíam `NFL: 07-09` e `NHL: 01,
    # 10-15` — a NHL inteira, por acidente de posição.
    #
    # Minha primeira tentativa foi ordenar por catch-up antes de cortar. Medido
    # em produção: **`tvArchive` é nulo em 130 de 130 canais** desta fonte, então
    # aquela ordenação era ALFABÉTICA disfarçada — trocava os PREMIERE (futebol
    # brasileiro, o que o usuário de fato assiste) por NFL/NHL sem nenhum
    # critério de qualidade. Trocar um viés de posição por um viés alfabético não
    # é consertar; é escolher outro arbitrário e chamá-lo de ranking.
    #
    # A saída é não precisar de ranking: o teto existia para "bound the EPG scan
    # + LLM input", mas os dois custos são MUITO diferentes. Ler a janela de EPG
    # é uma fatia de um blob S3 que `_rows()` já mantém em cache de processo —
    # barato e proporcional. O caro é a classificação por LLM, e ela já tem o seu
    # próprio teto (`_BATCH`/`_CLASSIFY_CONCURRENCY`) aplicado sobre os TÍTULOS,
    # que é onde o custo realmente mora.
    #
    # Então varremos o guia de todos os canais de esporte e deixamos o limite de
    # LLM agir onde ele é dono: no volume de títulos. Nenhum canal some por
    # posição, e o custo continua limitado.
    if len(sports) > _MAX_SPORTS_CHANNELS:
        log.info(
            "livenow_sports_muitos", source_id=source_id,
            elegiveis=len(sports), teto_antigo=_MAX_SPORTS_CHANNELS,
        )
    start_w, end_w = now - _WINDOW_BACK, now + _WINDOW_FWD

    async def _win(c: dict):
        try:
            return c, await load_epg_window(source_id, str(c["tvgId"]), start_w, end_w)
        except Exception:
            return c, []
    pairs = await asyncio.gather(*[_win(c) for c in sports])

    raw: list[tuple[dict, str, dict]] = []       # (channel, combined_text, programme)
    texts: list[str] = []
    for c, progs in pairs:
        has_archive = bool(c.get("tvArchive"))
        chan_name = str(c.get("name") or "")
        for p in progs:
            stop = int(p.get("stopEpoch") or 0)
            # Keep live + upcoming, AND recently-ended matches the channel can
            # REPLAY via catch-up (else an ended match is a dead card).
            if stop <= now and not has_archive:
                continue
            if stop <= now - _WINDOW_BACK:
                continue
            title = str(p.get("title") or "").strip()
            if not title:
                continue
            text = _programme_text(p)
            # DETERMINISTIC guard (no LLM, runs before classification so it also saves
            # the call): a programme whose whole text is just the channel name + codec
            # tags is lazy-EPG filler, not an event — drop it.
            if _is_channel_name_echo(text, chan_name):
                continue
            raw.append((c, text, p))
            texts.append(text)
    if not raw:
        return []

    # ⚠️ O TETO VIVE AQUI AGORA, e é aqui que ele sempre deveria ter vivido.
    #
    # Antes o custo era limitado cortando CANAIS (`sports[:80]`), o que descarta
    # conteúdo por posição — a NHL inteira sumia da fonte real. Mas o canal não é
    # a unidade cara: a chamada de LLM é por TÍTULO, e títulos repetem muito
    # entre canais (o mesmo jogo em PREMIERE 2, 3 e 4; `_BATCH` e
    # `_CLASSIFY_CONCURRENCY` limitam paralelismo, não volume).
    #
    # Então varremos TODOS os canais de esporte e limitamos os títulos ÚNICOS.
    # Um teto alcançado descarta títulos repetidos primeiro (a deduplicação vem
    # de graça em `classify_titles`, que já é chaveado por texto), e nenhum canal
    # é excluído por acidente de ordem.
    unicos = list(dict.fromkeys(texts))
    if len(unicos) > _MAX_TITLES:
        log.info(
            "livenow_titulos_truncados", source_id=source_id,
            unicos=len(unicos), usados=_MAX_TITLES, canais=len(sports),
        )
        unicos = unicos[:_MAX_TITLES]
    classes = await classify_titles(unicos)
    events: list[dict] = []
    for c, text, p in raw:
        title = str(p.get("title") or "").strip()
        cls = classes.get(text) or _empty_class()
        if not cls.get("is_event"):              # drop studio shows / filler
            continue
        # HIGH-CONFIDENCE ONLY: a real fixture (two named sides) OR a clearly-named
        # competition (covers sport-agnostic single events — an Olympic final, a surf
        # heat, a Grand Prix — that have no two sides but DO name the competition).
        # Drops bare is_event-with-nothing so we never render an ambiguous/wrong row:
        # for sports, a missing row is far better than a wrong one. ~zero added cost
        # (a filter on already-cached classifier output).
        two_sides = bool(cls.get("side_a") and cls.get("side_b"))
        if not (two_sides or str(cls.get("competition") or "").strip()):
            continue
        start, stop = int(p.get("startEpoch") or 0), int(p.get("stopEpoch") or 0)
        events.append({
            "channel_id": str(c.get("tvgId") or ""),
            "channel_name": str(c.get("name") or ""),
            "logo": str(c.get("logo") or "") or None,
            "title": title,
            "sport": cls.get("sport") or "",
            "side_a": cls.get("side_a") or "",
            "side_b": cls.get("side_b") or "",
            "competition": cls.get("competition") or "",
            "start": start, "stop": stop, "state": _state(start, stop, now),
            "stream_id": str(c.get("streamId") or "") or None,
            "tv_archive": bool(c.get("tvArchive")),
        })
    # Live first, then upcoming (soonest first), then replayable finals (newest first).
    events.sort(key=lambda e: (_STATE_RANK.get(e["state"], 3),
                               e["start"] if e["state"] != "final" else -e["start"]))
    return events


def _refresh_states(events: list[dict], now: int) -> list[dict]:
    """Recalcula `state` e reordena um resultado vindo do cache — e descarta o
    que já saiu da janela.

    ⚠️ ISTO É O QUE PERMITE O CACHE VIVER MAIS QUE 10 MINUTOS. `_state` é uma
    função PURA de `(start, stop, now)`: a única coisa que envelhecia num
    resultado cacheado era esse campo derivado, não os eventos. Recalculá-lo na
    leitura custa microssegundos e vale por horas.

    O corte é o mesmo de `_compute_source`: nada que terminou há mais de
    `_WINDOW_BACK` (a janela desliza), nada que começa depois de `_WINDOW_FWD`.
    """
    out: list[dict] = []
    for e in events:
        start, stop = int(e.get("start") or 0), int(e.get("stop") or 0)
        if stop <= now - _WINDOW_BACK or start > now + _WINDOW_FWD:
            continue
        # ⚠️ A MESMA REGRA DE `_compute_source`, e não uma parecida: um jogo que
        # terminou só continua na lista se o canal puder RETRANSMITI-LO por
        # catch-up. Sem isto, um resultado cacheado envelhecendo acumularia
        # cartões mortos — partidas encerradas que não dá para assistir.
        # `tv_archive` é gravado no próprio evento, então a informação está aqui.
        if stop <= now and not bool(e.get("tv_archive")):
            continue
        out.append({**e, "state": _state(start, stop, now)})
    out.sort(key=lambda e: (_STATE_RANK.get(e["state"], 3),
                            e["start"] if e["state"] != "final" else -e["start"]))
    return out


async def live_now_for_source(source_id: str, now: int) -> list[dict]:
    body_hash = ""
    try:
        meta = await get_source_meta(source_id)
        body_hash = str((meta or {}).get("bodyHash") or "")
    except Exception:
        pass
    try:
        row = await get_item(_RESULT_PK, source_id)
        if row and float(row.get("expiresAt") or 0) > now and str(row.get("bodyHash") or "") == body_hash:
            fresco = _refresh_states(json.loads(str(row.get("eventsJson") or "[]")), now)
            # ⚠️ UM BLOB DENTRO DO TTL AINDA PODE NÃO SERVIR PARA A HORA ATUAL.
            # O blob foi filtrado pela janela `(-3h, +6h)` do instante em que
            # nasceu; se o relógio andou o bastante, a releitura devolve VAZIO —
            # e servir vazio deixa a fileira de esportes sumir da tela, que foi
            # exatamente o defeito relatado. Vazio aqui não é "não há jogos": é
            # "este blob não responde mais a esta pergunta". Recomputar é a
            # única resposta honesta.
            #
            # ⚠️ E ISSO NÃO REINTRODUZ O CUSTO DE 22 s NO CAMINHO COMUM: só cai
            # aqui quem já esgotou o conteúdo do blob, e a recomputação regrava
            # um blob novo logo abaixo.
            if fresco:
                return fresco
    except Exception:
        pass
    events = await _compute_source(source_id, now)
    try:
        await put_item(_RESULT_PK, source_id, {
            "eventsJson": json.dumps(events, ensure_ascii=False),
            "bodyHash": body_hash,
            "expiresAt": now + _RESULT_TTL,
            "ttl": now + _RESULT_TTL,  # native DynamoDB TTL attribute
        })
    except Exception:
        log.warning("livenow_result_cache_write_failed", source_id=source_id, exc_info=True)
    await _persist_events(source_id, events, now)
    return events


def _events_pk(source_id: str) -> str:
    return f"{_EVENTS_PK_PREFIX}{source_id}"


async def _persist_events(source_id: str, events: list[dict], now: int) -> None:
    """Write each computed event as a queryable entity row (Wave 4). Best-effort
    — purely an additive index, never affects the live-now read path."""
    if not events:
        return
    rows: list[dict] = []
    for e in events:
        start = int(e.get("start") or 0)
        stop = int(e.get("stop") or 0)
        ch = str(e.get("channel_id") or "")
        ttl = max(stop, now) + 3600  # drop an event ~1h after it ends
        rows.append({
            "PK": _events_pk(source_id),
            "SK": f"EVT#{start:013d}#{ch}",
            "eventJson": json.dumps(e, ensure_ascii=False),
            "competition": str(e.get("competition") or ""),
            "sport": str(e.get("sport") or ""),
            "start": start,
            "stop": stop,
            "ttl": ttl,           # the attribute DDB TTL actually evicts on
        })
    try:
        await put_items(rows)
    except Exception:
        log.warning("livenow_event_persist_failed", source_id=source_id, exc_info=True)


async def events_for_source(source_id: str, *, after: int | None = None) -> list[dict]:
    """Queryable live-event entities for a source (Wave 4), start-ordered.
    ``after`` (epoch s) keeps only events still running/upcoming past it.
    Best-effort: [] on any error."""
    try:
        rows = await query_by_pk_with_sk_prefix(_events_pk(source_id), "EVT#")
    except Exception:
        return []
    out: list[dict] = []
    for r in rows:
        raw = r.get("eventJson")
        if not raw:
            continue
        try:
            ev = json.loads(str(raw))
        except (json.JSONDecodeError, TypeError):
            continue
        if after is not None and int(ev.get("stop") or 0) <= after:
            continue
        out.append(ev)
    out.sort(key=lambda e: int(e.get("start") or 0))
    return out


# --- Team alias expansion (LLM, cached forever) -----------------------------

class _Aliases(BaseModel):
    aliases: list[str] = Field(default_factory=list)


@lru_cache(maxsize=1)
def _alias_agent() -> Agent:
    settings = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_tier1_model_id),
        system_prompt=(
            "Given a sports team or competitor name, return its common names ACROSS "
            "LANGUAGES plus standard abbreviations — e.g. 'Brazil' -> Brazil, Brasil, "
            "Brésil, Brasilien; 'Manchester United' -> Manchester United, Man United, "
            "Man Utd, MUFC. Include the input itself. Only real, widely-used forms."
        ),
        output_type=_Aliases,
        model_settings={"temperature": 0.0},
    )


async def team_aliases(team: str) -> list[str]:
    """Normalized multilingual alias set for a team, global-cached (one LLM call per
    team ever). Always includes the team itself."""
    base = _norm(team)
    if not base:
        return []
    folded = fold_text(team)
    try:
        row = await get_item(_ALIAS_PK, folded)
        if row and isinstance(row.get("aliases"), list):
            return [_norm(a) for a in row["aliases"] if _norm(a)] or [base]
    except Exception:
        pass
    aliases = [base]
    try:
        res = await _alias_agent().run(team)
        aliases = sorted({_norm(a) for a in [team, *res.output.aliases] if _norm(a)})
    except Exception:
        log.warning("livenow_alias_llm_failed", team=team[:40], exc_info=True)
    try:
        await put_item(_ALIAS_PK, folded, {
            "aliases": aliases,
            "ttl": int(time.time()) + _ALIAS_TTL,  # native DynamoDB TTL attribute
        })
    except Exception:
        pass
    return aliases


# --- User orchestration ------------------------------------------------------

async def live_now_for_user(user_sub: str, teams: list[str]) -> list[dict]:
    """Merged live/upcoming events across the user's sources, team matches first."""
    now = int(time.time())
    try:
        sources = await list_user_sources(user_sub)
    except Exception:
        return []
    source_ids = [str(s.get("sourceId") or "") for s in sources if s.get("sourceId")]
    if not source_ids:
        return []
    per = await asyncio.gather(*[live_now_for_source(sid, now) for sid in source_ids])
    events: list[dict] = [e for lst in per for e in lst]
    if not events:
        return []

    # ⚠️ EM PARALELO, e a linha acima já mostrava como. Isto era um `await`
    # DENTRO de uma list comprehension — a única ocorrência desse padrão no
    # serviço inteiro; todo o resto usa `gather` ou um `get_items` em lote.
    #
    # `team_aliases` custa uma leitura do DynamoDB e, quando o time ainda não
    # foi visto, UMA CHAMADA DE LLM. Medido contra produção:
    #
    #     6 times, sequencial (como estava)   4289 ms
    #     6 times, em paralelo                 332 ms
    #     um time NÃO cacheado, sozinho    763-1110 ms
    #
    # Serializado, o teto de 24 times permitia ~20 s só neste laço, e ele fica
    # no caminho do trilho de esportes da tela inicial. O aviso é que o custo
    # aparece exatamente para quem MAIS usa o recurso: seguir mais times
    # deixava a página mais lenta, e o primeiro carregamento (cache frio de
    # apelidos) é o pior de todos.
    alias_sets = [set(a) for a in await asyncio.gather(*[
        team_aliases(t) for t in (teams or [])[:24]
    ])]
    alias_sets = [a for a in alias_sets if a]

    def _is_team(e: dict) -> bool:
        if not alias_sets:
            return False
        sides = [_norm(e.get("side_a")), _norm(e.get("side_b"))]
        for al in alias_sets:
            for a in al:
                for s in sides:
                    if a and s and (a in s or s in a):
                        return True
        return False

    for e in events:
        e["is_team_match"] = _is_team(e)

    seen: set[tuple] = set()
    out: list[dict] = []
    for e in sorted(events, key=lambda e: (0 if e.get("is_team_match") else 1,
                                           _STATE_RANK.get(e["state"], 3), e["start"])):
        key = (e["channel_id"], _norm(e["title"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out[:40]


async def find_live_game(user_sub: str, team_query: str) -> dict | None:
    """Best CURRENTLY-LIVE (else soonest-upcoming) event in the user's OWN channels
    matching a team/competition query — the imperative "put on the [team] game". Reuses
    the cached per-source event scan + the multilingual team-alias matcher (no external
    sports API, ~$0 idle). Returns the event dict (channel_name/side_a/side_b/state/…) or
    None when the user follows no channel airing it right now."""
    q = (team_query or "").strip()
    if not q:
        return None
    now = int(time.time())
    try:
        sources = await list_user_sources(user_sub)
    except Exception:
        return None
    source_ids = [str(s.get("sourceId") or "") for s in sources if s.get("sourceId")]
    if not source_ids:
        return None
    per = await asyncio.gather(*[live_now_for_source(sid, now) for sid in source_ids])
    events = [e for lst in per for e in lst]
    if not events:
        return None
    # ⚠️ OS APELIDOS VÊM DOS TIMES QUE ESTÃO JOGANDO, NÃO DA FRASE DO USUÁRIO.
    #
    # Antes isto era `await team_aliases(q)` — expandia a PERGUNTA. Duas coisas
    # ruins saíam daí:
    #
    #   1. A entrada é ILIMITADA. "o jogo do Flamengo", "flamengo", "passa o
    #      jogo do mengão" são três chaves de cache (`fold_text` da frase) para
    #      um único time. Toda frase nova era uma chamada de modelo BLOQUEANTE
    #      num turno de conversa — 763-1110 ms medidos por time não cacheado.
    #   2. Não escala com nada: o cache cresce com as maneiras de perguntar, e
    #      nunca converge.
    #
    # E a resposta já estava em mãos: `events` traz `side_a`/`side_b` JÁ
    # classificados e em cache (`IPTV#LIVEEVENT`, 1.886 linhas globais). Os
    # times que podem casar são exatamente os que estão no ar — um conjunto
    # pequeno, conhecido e quente. Perguntar por eles troca uma chamada de LLM
    # ilimitada por leituras de cache limitadas pela grade.
    #
    # A comparação continua sendo a mesma de antes (substring nos dois
    # sentidos), então "flamengo" casa "Clube de Regatas do Flamengo" e
    # vice-versa; o que mudou é DE ONDE vêm os apelidos.
    alvo = _norm(q)
    lados: list[str] = []
    for e in events:
        for k in ("side_a", "side_b"):
            v = _norm(str(e.get(k) or ""))
            if v and v not in lados:
                lados.append(v)
    # ⚠️ SÓ EXPANDE SE NENHUM CASAMENTO DIRETO EXISTIR. Uma primeira versão
    # perguntava os apelidos de todo lado que não casasse na hora — então
    # "flamengo" contra "Flamengo x Vasco" ainda gastava uma consulta pelo
    # VASCO, que a pergunta nunca nomeou. O caso mais comum (o usuário diz o
    # nome do time) tem de ser grátis.
    direto = [s for s in lados if alvo and (alvo in s or s in alvo)]
    apelidos_por_lado: dict[str, set[str]] = {}
    if alvo and not direto:
        vistos = lados[:_ALIAS_SIDES_MAX]
        for lado, apelidos in zip(
            vistos, await asyncio.gather(*[team_aliases(s) for s in vistos]),
        ):
            apelidos_por_lado[lado] = {a for a in apelidos if a}

    def _casa_time(valor: str) -> bool:
        v = _norm(valor)
        if not v or not alvo:
            return False
        if alvo in v or v in alvo:
            return True
        return any(alvo in a or a in alvo for a in apelidos_por_lado.get(v, ()))

    def _matches(e: dict) -> bool:
        if _casa_time(str(e.get("side_a") or "")) or _casa_time(str(e.get("side_b") or "")):
            return True
        # Competição e título continuam casando pela frase crua — "champions",
        # "nba", "wimbledon" não são times e não têm tabela de apelidos.
        hay = " ".join(_norm(str(e.get(k) or "")) for k in ("competition", "title"))
        return bool(alvo) and alvo in hay

    matched = [e for e in events if _matches(e)]
    if not matched:
        return None
    # LIVE first, then soonest upcoming; a just-finished game (final) is the last resort
    # (replay). Mirrors the rail's ordering.
    matched.sort(key=lambda e: (_STATE_RANK.get(e["state"], 3),
                                e["start"] if e["state"] != "final" else -e["start"]))
    return matched[0]


__all__ = ["classify_titles", "find_live_game", "live_now_for_user", "team_aliases"]
