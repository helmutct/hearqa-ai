"""LRCLIB provider — free, keyless synced-lyrics lookup (Phase 16.1).

LRCLIB (https://lrclib.net) is a free, open, community-sourced lyrics
database with NO API key/auth required (unlike Musixmatch/Genius, which need
paid developer keys) and returns line-by-line synced `.lrc`-format timing
alongside plain-text lyrics. Chosen specifically so the lyrics panel works
out of the box with zero new secrets to provision.

Degrades cleanly: any error, unknown track, or instrumental returns `None` —
the caller shows a friendly "lyrics not available" state, never a broken
panel. Cached in DynamoDB (same table/helpers as `lastfm.py`) since a given
artist+title's lyrics never change.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import unicodedata
from difflib import SequenceMatcher

import httpx

from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

API_BASE = "https://lrclib.net/api/get"
SEARCH_BASE = "https://lrclib.net/api/search"

# Quantas vezes reenviar uma chamada que levou 429, e o teto de espera.
#
# ⚠️ ISTO NÃO É UM NÚMERO ESCOLHIDO: o lrclib.net MANDA quanto esperar, no
# cabeçalho `Retry-After`, e medido ele pede **1 segundo**. O teto existe só
# para o caso de o servidor pedir um valor absurdo — nunca para substituir o
# que ele pediu.
_RETRY_429 = 2
_ESPERA_MAXIMA_S = 3.0
_CACHE_PK = "HOME#LRCLIB"
CACHE_TTL_SECONDS = 30 * 86400  # 30 days — lyrics for a released track never change

# Bumped whenever the LOOKUP changes (new fallback rung, better title
# cleaning). A negative row means "this lookup found nothing", which stops
# being true the moment the lookup improves — without this stamp, a miss
# recorded by weaker code would keep the stage blank for the full 30-day TTL
# and no amount of fixing would show through. Positive rows are unversioned:
# a song's words do not change with our code.
#
# v2 — title-only search fallback + karaoke-noise stripping, so a track whose
#      "artist" is a YouTube channel resolves. Every v1 miss is now suspect.
# v4 — the ladder no longer stops on a plain-only hit, so every miss recorded
#      by v3 was potentially recorded by a lookup that never asked for synced
#      timing. Disown them; positive rows stay valid (a song's words do not
#      change with our code).
# v5 — onset consensus changes WHICH timing wins, so positive SYNCED rows are
#      no longer exempt: a v4 row holds the pick the old ranking made. This is
#      the first version bump that invalidates hits as well as misses.
# v10 — a medley title ("CUIDA BEM DELA/AQUELA MÚSICA") now falls back to its
#       first half. Misses cached by v9 were recorded by a lookup that only
#       ever asked for the combined string, which LRCLIB does not index.
# v9 — a self-describing title ("Radiohead - Creep") now lets the artist gate
#      relax when the channel disagrees with it. Every miss cached by v8 was
#      recorded while the gate refused those rows: measured, this shape cost
#      20% of banked songs their lyrics, and fixing it took that to 7% (the
#      remainder being instrumentals, which correctly have none).
# v8 — record-label channels ("HYBE LABELS") are now recognised as uploaders,
#      so the artist gate relaxes instead of refusing. Every BTS miss cached
#      by v7 was recorded while the gate rejected all rows.
# v7 — a quoted span is now taken as the song name, and MV/subtitle markers
#      are stripped. That changes the QUERY we send, so every miss recorded by
#      v6 was recorded by a lookup that asked the wrong question — measured,
#      `BTS (방탄소년단) 'Dynamite' Official MV` cached a miss while a search for
#      plain "Dynamite" returns 57 synced versions. Any change to how a title
#      is CLEANED needs a bump for the same reason a change to parsing does.
# v6 — empty padding cues (`[00:00.30]` with no words) are no longer parsed as
#      lyrics. A v5 row still carries them, and the stage renders the cue at
#      the current position — so Stairway to Heaven showed a BLANK line for its
#      first 53 seconds. Any change to how cues are PARSED needs a bump for the
#      same reason a change to which row is PICKED does: the stored payload is
#      the output of that code, not raw provider data.
# v12 — a cue set that runs PAST the audio is now demoted, not discarded. It
#       was `continue`, so a short upload of a song whose lyrics we plainly have
#       cached a MISS: measured, "O Dia em que a Terra Parou" has six Raul
#       Seixas cue sets all ending at 259.0s, and a 221s upload rejected every
#       one. Those misses were banked by v11 and must be re-asked.
# v13 — o portão de artista passou a comparar SEM OS ESPAÇOS, e isso muda QUAL
#       linha é escolhida. Medido: `TheOutfieldVEVO` casava com a credit
#       "Outfield" (contida na palavra colada) e NÃO com "The Outfield", então
#       o passo estrito devolvia a versão de 1,84s e as de 36,79s — as deste
#       master — nunca eram consideradas. Cada linha POSITIVA gravada por v12
#       guarda a escolha errada, e sem este bump ela seria servida por 30 dias:
#       o conserto existiria no código e não chegaria a ninguém.
#
#       ⚠️ É O SEGUNDO BUMP QUE INVALIDA ACERTOS, não só misses — pela mesma
#       razão do v5: quando muda QUEM GANHA, uma linha "encontrada" é o
#       resultado do ranking antigo (`decisoes-medidas §4.81`).
_LOOKUP_VERSION = 17

# How far a candidate's length may sit from the audio we will actually play.
# Wide ON PURPOSE — this is a plausibility net, not a threshold. The NEAREST
# candidate always wins; this only decides what counts as a candidate at all.
# Measured for Queen / Bohemian Rhapsody: seven synced entries spanning 218s to
# 357s, so a tight window would reject the right one whenever the source
# duration is slightly off, while a wide one still excludes the 218s edit.
_DURATION_TOLERANCE_SECONDS = 25.0

# Past THIS much overrun a cue set is not a mismatched master, it is a different
# song — and it is refused outright rather than demoted.
#
# A RATIO, NOT SECONDS, because seconds do not scale: 83s of overrun is routine
# on a four-minute song and absurd on a 60s clip. Measured across the cases that
# forced this distinction —
#
#   KEEP     221s upload / 259s cues (Terra Parou)      1.17x
#            239s upload / 322s cues (Like A Prayer)    1.35x
#            263s upload / 346s cues (Bohemian Rhapsody) 1.32x
#   REFUSE   218s edit   / 349s cues (Bohemian Rhapsody) 1.60x
#            60s clip    / 349s cues                     5.82x
#
# — the two groups separate at 1.35x vs 1.60x. 1.5 sits between them rather than
# on either edge, so neither group is pinned to its own boundary.
_DURATION_OVERRUN_LIMIT = 1.5

# How similar a candidate row's TITLE must be to the one we asked for.
#
# NOT tuned to the examples that exposed the bug. Containment already answers
# every real case at 1.00 ("Creep" is inside "radiohead  creep"), so this
# fraction only ever judges rows that share NO substring with the request —
# which is the population that should be refused. It sits in an empty band:
# real titles score 1.00, and the junk that matched at all peaked at 0.42.
#
# Placed nearer the junk than the real cases on purpose. The cost of being too
# strict is a missing lyric for a song we could have shown; the cost of being
# too loose is a room singing along to a DIFFERENT song's words. Only the
# second looks like a broken product, but the first is a real loss, so this
# does not creep upward without measurement.
_TITLE_MATCH_FLOOR = 0.55

# Sorts a candidate with an unknown duration BEHIND every candidate we could
# actually measure, without rejecting it — a plausible row still beats nothing.
_NO_DURATION_GAP = 10_000.0

# Bracketed asides on a music upload are almost never part of the song name:
# "(Karaoke Version)", "[Official Video]", "(Remastered 2011)". LRCLIB indexes
# the SONG, so any of these in the query turns an exact-ish match into zero
# results. Structural, not a list of channels — bracket shape is stable across
# uploaders and languages, whereas "Sing King"/"KaraFun"/the next one to appear
# is a list that decays with every new karaoke channel.
_BRACKETED_RX = re.compile(r"[\(\[\{][^\)\]\}]*[\)\]\}]")

# Karaoke uploads pile the provenance on after a pipe: "Song - Artist | Karaoke
# Version | KaraFun". Everything from the first pipe on is channel branding.
_PIPE_TAIL_RX = re.compile(r"\s*\|.*$")

# A QUOTED span in an upload title is the song name itself. This is the K-pop
# and J-pop house style and it is not rare: measured across 2,787 banked
# karaoke titles, 13% carry quotes.
#
#     BTS (방탄소년단) 'Dynamite' Official MV      -> Dynamite
#     FIFTY FIFTY (피프티피프티) - 'Cupid' M/V     -> Cupid
#
# Taking the quoted span is strictly better than stripping around it: it
# discards the artist, the hangul, and the trailing provenance in one step,
# and LRCLIB indexes the SONG. Only used when the span looks like a title —
# a couple of words, not a sentence — so a lyric fragment in quotes cannot
# hijack the query.
# ⚠️ UM APÓSTROFO NÃO ABRE ASPAS, e distinguir os dois é o ponto desta regex.
#
# O DEFEITO MEDIDO, relatado pelo fundador: *"Guns N' Roses - Sweet Child O'
# Mine"* tem DOIS apóstrofos — um em `N'` e outro em `O'` — e o texto entre
# eles parecia um trecho citado. O título limpo saía **`"Roses - Sweet Child
# O"`**, que é outra consulta: o LRCLIB devolvia a folha de uma gravação de
# 298s cujos cues acabam aos 224s, e a letra aparecia dessincronizada do
# princípio ao fim.
#
# A REGRA: uma aspa de verdade encosta a espaço ou ao fim da linha; um
# apóstrofo de posse ou contração fica COLADO a letras dos dois lados
# (`N'Roses`, `Wasn't`, `Searchin'`). Então o delimitador de abertura não pode
# ter letra ANTES, e o de fecho não pode ter letra DEPOIS.
#
# Medido no banco local (1.593 títulos): 11 disparavam a regra antiga e 3 eram
# mutilações de verdade — `Anything That's Rock 'N' Roll` -> `'s Rock'`,
# `Shaggy - 'It Wasn't Me` -> `'It Wasn'`, `(I've Been) Searchin' So Long` ->
# `'ve Been) Searchin'`. Os outros 8 eram nomes legitimamente entre aspas
# (`'Dengo'`, `'Canoas Do Tejo'`) e continuam a funcionar.
_QUOTED_TITLE_RX = re.compile(
    r"(?<![^\W\d_])[\'\u2018\u2019\"\u201c\u201d]"
    r"([^\'\u2018\u2019\"\u201c\u201d]{2,40})"
    r"[\'\u2018\u2019\"\u201c\u201d](?![^\W\d_])"
)

# Trailing provenance with no brackets at all: "... KARAOKE", "... karaoke
# version", "... instrumental". Anchored to the END so a song genuinely called
# "Karaoke" (Drake) is untouched — a bare-word match would delete it.
_TRAILING_NOISE_RX = re.compile(
    r"\s*[-–—]?\s*\b(?:karaoke(?:\s+version)?|instrumental|lyrics?|"
    # `MV` / `M/V` is the K-pop equivalent of "Official Video" and appears on
    # 2% of banked titles. `sub`/`eng sub` are subtitle-edition markers.
    r"official\s+(?:music\s+)?video|official\s+m/?v|m/?v|"
    r"(?:eng\s+)?sub(?:title)?s?|hd|hq|4k)\s*$",
    re.IGNORECASE,
)


# A slash separating two songs in one upload. Requires a space on at least one
# side OR a word boundary either side, so "AC/DC" and "24/7" are untouched —
# an acronym has no spaces and short segments, a medley has words.
_MEDLEY_RX = re.compile(r"\s*/\s*(?=[A-Za-zÀ-ÿ]{3})|(?<=[a-zà-ÿ])\s*/\s*(?=[A-ZÀ-Þ])")


def _clean_title(title: str) -> str:
    """Strip upload-provenance noise from a video title, leaving the song name.

    Returns the ORIGINAL title when cleaning would empty it — a title that is
    nothing but noise is better sent as-is than as an empty query."""
    # A quoted span IS the song name — take it and discard everything else,
    # which removes the artist and the provenance in one step.
    quoted = _QUOTED_TITLE_RX.search(title)
    if quoted:
        inner = quoted.group(1).strip()
        # Guard against a quoted LYRIC rather than a title: a real song name
        # is a handful of words, and anything longer is prose we should not
        # be searching on.
        if inner and len(inner.split()) <= 6:
            return inner

    out = _PIPE_TAIL_RX.sub("", title)
    out = _BRACKETED_RX.sub(" ", out)
    # Applied repeatedly: real titles stack markers ("... Karaoke HD").
    for _ in range(3):
        stripped = _TRAILING_NOISE_RX.sub("", out)
        if stripped == out:
            break
        out = stripped
    out = re.sub(r"\s{2,}", " ", out).strip(" -–—·|")
    return out or title


class LyricsResult:
    """A resolved lyrics lookup. `synced` is a parsed `[{time, text}]` list
    (empty when only plain text is available); `plain` is the raw unsynced
    text (empty when only synced timing is available — rare, LRCLIB usually
    returns both together)."""

    __slots__ = ("plain", "synced")

    def __init__(self, synced: list[dict[str, object]], plain: str) -> None:
        self.synced = synced
        self.plain = plain

    def to_dict(self) -> dict[str, object]:
        return {"synced": self.synced, "plain": self.plain}


class _TransporteQueEspera(httpx.AsyncHTTPTransport):
    """Reenvia uma chamada que levou 429, esperando o que o servidor PEDIU.

    O DEFEITO QUE ISTO CONSERTA, medido numa fila real de 20 faixas ("MPB anos
    70"): as 11 primeiras respondem e **da 12ª em diante TODAS falham**. Não é
    cobertura do LRCLIB — "Avôhai" tem 51 linhas sincronizadas e "Revelação"
    tem 22, e as duas voltaram marcadas como indisponíveis. Medido direto no
    lrclib.net, o corte cai na ~29ª chamada e vem com `Retry-After: 1`.

    ⚠️ A ESCADA MULTIPLICA. Uma faixa não custa uma chamada: um título com cara
    de YouTube ("Zé Ramalho   Avôhai") erra o degrau 1 e desce a escada, então
    20 faixas custam 40-80 requisições. Por isso a fila inteira estoura um
    limite que uma faixa sozinha nunca encosta.

    ⚠️ POR QUE AQUI, E NÃO NA ROTA NEM NO CLIENTE. Esta é a IRMÃ do portão 3:
    o 429 pode nascer em DOIS lugares — o `client.get` do degrau 1 e o
    `_search_lyrics` dos degraus 2 a 5 — e os dois chamam `raise_for_status()`.
    Tratar num só deixaria o outro falhando igual. O transporte é o único ponto
    por onde as duas passam, então o conserto não tem irmã por construção.

    ⚠️ E NÃO É RÉGUA. Não há número de qualidade aqui: quem decide a espera é o
    cabeçalho do servidor. `_ESPERA_MAXIMA_S` só apara um pedido absurdo.

    Uma falha que SOBREVIVE ao reenvio continua virando `LyricsUnavailable` —
    "não deu para perguntar" nunca passa a valer como "esta música não tem
    letra", que é a confusão que `LyricsUnavailable` existe para impedir.
    """

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        for tentativa in range(_RETRY_429):
            resp = await super().handle_async_request(request)
            if resp.status_code != 429:
                return resp
            # `Retry-After` é o que o servidor pediu; sem ele, um segundo, que
            # é o valor que ele manda de fato. O corpo tem de ser drenado antes
            # de reusar a conexão.
            await resp.aread()
            await resp.aclose()
            pedido = resp.headers.get("retry-after", "1")
            try:
                espera = min(float(pedido), _ESPERA_MAXIMA_S)
            except ValueError:  # um `Retry-After` em data HTTP, não em segundos
                espera = 1.0
            log.info("lrclib_429_esperando", segundos=espera, tentativa=tentativa + 1)
            await asyncio.sleep(espera)
        # A última tentativa vale pelo que vier: um 429 aqui sobe como
        # `LyricsUnavailable`, nunca como "esta música não tem letra".
        return await super().handle_async_request(request)


class LyricsUnavailable(Exception):
    """LRCLIB could not be reached — NOT evidence the song has no lyrics.

    THE BUG THIS EXISTS FOR. `fetch_lyrics` returned `None` for two unrelated
    outcomes: "this song genuinely has no lyrics" and "the request failed".
    This module's own comment already stated the rule — "A transport failure is
    NOT evidence the song has no lyrics — caching it would blank the stage for
    30 days over one bad request" — and then threw away the distinction in the
    return value, so no caller could act on it.

    `scripts/probe_song_lyrics.py` is where that became damage: it writes
    `hasSyncedLyrics=False` whenever the result is falsy, and `song_store`
    protects that verdict for 90 days. Measured while probing 60 songs at
    concurrency 8, LRCLIB answered with a wall of HTTP 429s — every one of
    which would have been banked as a confident "this song has no words".

    Raised rather than returned so an UNHANDLED case fails loudly instead of
    silently degrading to "no lyrics", which is the failure this replaces.
    Callers on a user-facing path catch it and behave exactly as before.
    """


def _cache_key(artist: str, title: str, duration: float = 0.0) -> str:
    """Cache key for one lookup.

    DURATION IS PART OF THE KEY, bucketed. The same (artist, title) resolves to
    genuinely DIFFERENT timing depending on which recording is playing — Queen /
    Bohemian Rhapsody has synced entries from 218s to 357s. Keying without it
    would cache the first version anyone played and then serve that timing to
    every other cut of the song, which is the drift this whole change exists to
    remove.

    Bucketed to `_DURATION_TOLERANCE_SECONDS` rather than keyed on the exact
    number, so two sources that report 354s and 355s for the same master share
    one cache row instead of re-querying LRCLIB per stray second.
    """
    bucket = (
        int(duration / _DURATION_TOLERANCE_SECONDS) if duration else 0
    )
    blob = "|".join(p.lower().strip() for p in (artist, title)) + f"|{bucket}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


async def _read_cache(key: str) -> dict[str, object] | None:
    """Returns the row wrapper `{"found": bool, "synced": [...], "plain": str}`
    when a (possibly-negative) cache entry exists and hasn't expired, else
    `None` to mean "no cache row — do a live lookup"."""
    try:
        row = await get_item(_CACHE_PK, key)
    except Exception as exc:  # storage hiccup → miss, do a live call
        log.warning("lrclib_cache_read_failed", error=str(exc))
        return None
    if not row or float(row.get("expiresAt") or 0) < time.time():
        return None
    try:
        payload = json.loads(row.get("payloadJson") or "null")
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or "found" not in payload:
        return None
    # A miss recorded by an older, weaker lookup is not evidence of anything —
    # re-run it rather than serve a blank stage the current code could fill.
    if not payload.get("found") and int(payload.get("v") or 1) < _LOOKUP_VERSION:
        return None
    # A PLAIN-ONLY hit from an older lookup is the same kind of stale.
    #
    # Positive rows are unversioned because a song's words do not change with
    # our code — true of the WORDS, false of the TIMING. The plain-only ladder
    # bug cached rows that have text but no cues, and since they are `found`
    # they survived the version bump that retired its misses: the stage would
    # show an unsynced wall of text for 30 days on a song we can now sync.
    #
    # Found live after deploying the fix: one such row was still being served.
    #
    # v5 EXTENDS this to SYNCED rows too, and the distinction that used to make
    # them safe is exactly what broke. "A song's words do not change with our
    # code" is true; "the timing we picked does not change with our code" is
    # not. The onset-consensus gate changes WHICH of LRCLIB's several timings
    # wins — measured, it moves Thunderstruck by 23.6s and Adele by 12.4s — so
    # every row cached by the old ranking holds a pick this code would not make.
    # 63 such rows were live when the gate shipped; without this they would
    # each serve the old timing for the rest of a 30-day TTL.
    #
    # A re-query costs one keyless LRCLIB call and no YouTube quota.
    if payload.get("found") and int(payload.get("v") or 1) < _LOOKUP_VERSION:
        return None
    return payload


async def _write_cache(key: str, payload: dict[str, object] | None) -> None:
    """Caches EITHER a hit (`payload={"synced": ..., "plain": ...}`) or an
    explicit miss (`payload=None`) — the `"found"` flag lets `_read_cache`
    tell "cached: no lyrics" apart from "never looked up", so a track with
    genuinely no lyrics on LRCLIB doesn't re-query every play. Still expires
    after CACHE_TTL_SECONDS in case the community adds it later."""
    now = int(time.time())
    wrapper: dict[str, object] = (
        # Hits are stamped too. A row WITH cues is never re-queried on version
        # (its timing is as good as the data gets), but a PLAIN-ONLY hit is
        # only as good as the ladder that produced it — without the stamp,
        # `_read_cache` cannot tell a plain row written by today's ladder from
        # one written by a ladder that stopped before asking for timing, and
        # would re-query the former forever.
        {"found": True, "v": _LOOKUP_VERSION, **payload}
        if payload is not None
        # Stamped so a future lookup improvement invalidates this miss.
        else {"found": False, "v": _LOOKUP_VERSION}
    )
    try:
        await put_item(
            _CACHE_PK, key,
            {
                "payloadJson": json.dumps(wrapper, ensure_ascii=False),
                "expiresAt": now + CACHE_TTL_SECONDS,
                "ttl": now + CACHE_TTL_SECONDS,
            },
        )
    except Exception as exc:  # non-fatal
        log.warning("lrclib_cache_write_failed", error=str(exc))


def _parse_lrc(raw: str) -> list[dict[str, object]]:
    """Parse a `.lrc` blob (`[mm:ss.xx] text` per line) into
    `[{"time": seconds: float, "text": str}]`, sorted by time. Skips
    metadata tags (`[ar:]`, `[ti:]`, etc.) and blank lines."""
    lines: list[dict[str, object]] = []
    for raw_line in raw.splitlines():
        raw_line = raw_line.strip()
        if not raw_line.startswith("["):
            continue
        end = raw_line.find("]")
        if end < 0:
            continue
        tag, text = raw_line[1:end], raw_line[end + 1:].strip()
        # A cue with a timestamp and NO words is padding, not a lyric.
        #
        # LRCLIB sets are routinely front-padded with `[00:00.30]` and nothing
        # after it. Keeping it made `synced[0].time` report 0.3s for a song
        # whose first line is at 53.61s (Led Zeppelin / Stairway to Heaven),
        # and the TV stage — which renders the cue at the current position —
        # then showed a BLANK line for the first 53 seconds instead of the
        # opening line waiting to be sung.
        #
        # The docstring above always claimed blank lines were skipped; only
        # blank RAW lines were. Empty cues are also what `_first_worded_cue`
        # skips when measuring onset, so parsing them out keeps the two
        # agreeing on where a song starts.
        if not text:
            continue
        parts = tag.split(":")
        if len(parts) != 2:
            continue
        try:
            minutes = int(parts[0])
            seconds = float(parts[1])
        except ValueError:
            continue
        lines.append({"time": minutes * 60 + seconds, "text": text})
    lines.sort(key=lambda l: l["time"])  # type: ignore[arg-type,return-value]
    return lines


def _result_from_payload(data: dict[str, object]) -> LyricsResult | None:
    """Shape one LRCLIB record into a result, or `None` if it carries no words
    (instrumental, or an index entry with both lyric fields empty)."""
    if data.get("instrumental"):
        return None
    synced_raw = str(data.get("syncedLyrics") or "").strip()
    plain = str(data.get("plainLyrics") or "").strip()
    synced = _parse_lrc(synced_raw) if synced_raw else []
    if not synced and not plain:
        return None
    return LyricsResult(synced, plain)


def _norm(text: str) -> str:
    """Fold for comparison: accents, case, punctuation, and the "and" word.

    "&" and "e"/"y"/"and" are the SAME conjunction written differently, and
    duos are where this bites: "Chitãozinho & Xororó" and
    "Chitaozinho e Xororo" are one act. Dropping the conjunction entirely is
    safer than mapping between languages — it leaves the two NAMES, which are
    what actually identify the act.
    """
    s = unicodedata.normalize("NFKD", (text or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\b(?:and|e|y|und|et)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _artist_matches(wanted: str, row_artist: str) -> bool:
    """Is this row by the artist we asked for?

    Containment either way, so "Queen" matches "Queen & David Bowie" and a
    credit carrying more detail than we sent still counts.

    ⚠️ E COMPARA TAMBÉM SEM OS ESPAÇOS. O defeito relatado: "The Outfield
    - Your Love" num vídeo de 253s abria a letra 35 SEGUNDOS adiantada, porque
    o LRCLIB tem 20 versões desta música e as deste master começam a cantar aos
    36,79s enquanto outras começam a 1,84s.
    `TheOutfieldVEVO` casava com a credit "Outfield" (contida na palavra
    colada) e NÃO com "The Outfield" — então o passo estrito achava a versão
    errada, devolvia-a, e o passo relaxado (que escolhia a certa) nunca corria.
    Medido: estrito → 1,84s; relaxado → 36,73s (`decisoes-medidas §4.81`).
    """
    a, b = _norm(wanted), _norm(row_artist)
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    # Segunda chance SEM OS ESPAÇOS, porque o YouTube cola o nome inteiro.
    #
    # ⚠️ É SÓ O ESPAÇO, e conferi em vez de presumir. A minha primeira versão
    # também tirava o selo do canal (`…VEVO`, `… Official`) e o comentário
    # afirmava que as duas coisas eram necessárias. MEDIDO em sete pares reais,
    # tirar o selo não muda UMA resposta: a continência já tolera o sufixo
    # (`theoutfield` está contido em `theoutfieldvevo`). O que faltava era só
    # colapsar o espaço de `the outfield`.
    colado = a.replace(" ", "")
    outro = b.replace(" ", "")
    # ⚠️ TRÊS CARACTERES NÃO SÃO UMA ATRIBUIÇÃO. Sem um piso, um canal curto
    # casaria com meio catálogo por continência — e este ramo existe para
    # recuperar um nome, não para afrouxar o portão.
    if min(len(colado), len(outro), 99) < 4:
        return False
    return colado in outro or outro in colado


def _best_row(
    rows: list, *, artist: str = "", duration: float = 0.0, title: str = ""
) -> dict | None:
    """Pick the best LRCLIB row for a track, or None.

    TWO THINGS THIS FIXES, both measured against the live API.

    1. WRONG SONG. The old code took the first synced row for the title and
       ignored the artist completely. Measured in production:

           artist=Adele  title=Thunderstruck  -> a Portuguese song's lyrics
           artist=Queen  title=Despacito      -> Spanish lyrics

       A search for "thunderstruck" genuinely returns rows whose ARTIST is
       "Thunderstruck" and whose track is "TNT". A room singing along to the
       wrong words is worse than a room with no words at all, so when we know
       the artist, a row that disagrees is refused.

    2. WRONG VERSION — the timing problem. One song has many synced entries
       with different lengths, because a single-edit, an album cut and a live
       take are different recordings. Measured for Queen / Bohemian Rhapsody:
       seven synced entries spanning **218s to 357s**. Picking the wrong one
       drifts the words by up to two minutes; the lyrics are "right" and the
       karaoke is unusable.

       So when the caller knows how long the audio is, prefer the entry whose
       duration is closest. `_DURATION_TOLERANCE_SECONDS` is a wide net rather
       than a threshold: a nearer match always wins, and the tolerance only
       decides whether a candidate is plausible at all.

    Synced always beats plain — words that move with the music is the product;
    an unsynced wall of text is the degraded path.
    """
    # TWO PASSES. First insist the artist agrees; if NOTHING agrees, try again
    # without that constraint.
    #
    # This is what keeps both cases working. When the caller knows the real
    # performer, a disagreeing row is a wrong-song bug and must be refused.
    # When the "artist" is a karaoke channel ("Sing King"), it agrees with
    # nothing — and refusing on that basis would break the majority of party
    # queue items, which is the case the title-only search exists for.
    #
    # Insisting first and relaxing second gets the precision where it is
    # available without losing the recall where it is not.
    if artist:
        strict = _pick_row(rows, artist=artist, duration=duration, gate_artist=True, title=title)
        if strict is not None:
            return strict
        # Nothing agreed. EITHER the artist is a karaoke channel that matches
        # nothing (relax — that is the whole point of the title search), OR the
        # caller asked for a real pairing that does not exist, like
        # "Adele / Thunderstruck" (refuse — relaxing there is precisely the
        # wrong-song bug, and it returned a Portuguese song's words).
        #
        # Told apart by whether the artist looks like an UPLOADER. That is a
        # property of the string itself, not a list of channel names, so it
        # does not decay as new karaoke channels appear.
        # The keyword list catches branded channels ("- Topic", "VEVO",
        # "HYBE LABELS"). It cannot catch a personal handle — `kikoandrade01`,
        # `Pinkpop Archive`, `sarangghaeeyo` — and those are not rare:
        # measured, they cost 20% of banked songs their lyrics, every one of
        # which LRCLIB actually has.
        #
        # The structural signal is who the TITLE credits. An upload titled
        # "Radiohead - Creep" is self-describing: whatever the channel is
        # called, the artist claim lives in the title, and a channel that
        # DISAGREES with it is provenance, not attribution. Whereas a bare
        # title ("Thunderstruck") makes the channel the only claim there is —
        # which is exactly the "Adele / Thunderstruck" case this gate exists
        # to refuse.
        #
        # So: relax when the title names an artist the channel does not
        # corroborate. Validated on 2,755 real entries — it keeps the gate for
        # 2CELLOS, Adele and Alceu Valença (channel and title agree, so the
        # claim is real) and relaxes for the handles.
        if not _looks_like_uploader(artist) and not _title_credits_someone_else(
            artist, title
        ):
            return None
    return _pick_row(rows, artist=artist, duration=duration, gate_artist=False, title=title)


# Words that mark a name as a CHANNEL rather than a performer. Deliberately
# about upload provenance, not identity — "Sing King", "KaraFun Karaoke",
# "... - Topic", "SomethingVEVO", "Xyz Official" are all uploaders.
_UPLOADER_RX = re.compile(
    # VEVO is glued to the artist name with no separator ("acdcVEVO",
    # "QueenVEVO"), so it needs a suffix match rather than a word boundary.
    r"vevo\b|"
    # `labels`/`productions` are the same class of provenance word as
    # `records` and `entertainment` already here: a record label's channel,
    # not a performer. Measured on 910 distinct artist strings the product
    # actually holds, adding them flags exactly ONE — "HYBE LABELS", which is
    # BTS's label — and no real artist. Without it, every BTS upload was
    # gated to zero lyrics while a search for the bare title returns 57.
    r"\b(?:karaoke|sing\s*king|karafun|topic|official|records?|labels?|"
    r"productions?|music|channel|tv|entertainment|lyrics?)\b",
    re.IGNORECASE,
)


def _title_credits_someone_else(artist: str, title: str) -> bool:
    """Does the TITLE credit an artist the channel does not corroborate?

    A self-describing upload ("Radiohead - Creep [HD]") carries its own
    attribution, so a channel name that shares nothing with it is provenance —
    an archive, a fan re-upload, a subtitle group — not a claim about who
    performed the song. Refusing on that basis discards lyrics LRCLIB has.

    Deliberately narrow, because widening it re-opens the wrong-song bug:
      * a BARE title makes the channel the only attribution there is, so this
        returns False and the gate stands ("Adele" / "Thunderstruck");
      * a title whose artist AGREES with the channel is a real claim, so the
        gate stands there too ("2CELLOS" / "2CELLOS - Thunderstruck").
    """
    if not artist or not title:
        return False
    parts = re.split(r"\s[-–—]\s", title, maxsplit=1)
    if len(parts) < 2:
        return False  # bare title: the channel IS the attribution
    # ⚠️ OS DOIS LADOS DO HÍFEN, não só o primeiro. Medido numa fila real:
    # "O Milionário - Os Incríveis" põe a MÚSICA na frente e o artista atrás, e
    # lendo só `parts[0]` o canal "Alexandre Souza - Vet" passava por performer
    # — as 7 candidatas certas de "Os Incríveis" eram todas recusadas e a
    # música ficava sem letra, tendo letra.
    #
    # Isto NÃO afrouxa a guarda que o docstring protege: o caso
    # "Adele / Thunderstruck" é um título SEM hífen, que sai no `return` acima
    # e nunca chega aqui; e "2CELLOS / 2CELLOS - Thunderstruck" continua
    # retido, porque o canal aparece num dos lados e a interseção não é vazia.
    # O que muda é só de que lado o nome pode estar.
    #
    # ⚠️ O QUE FICA DE FORA, E POR QUE NÃO SE CONSERTA AQUI: um título que põe
    # o artista no fim SEM separador ("As Dores Do Mundo  Hyldon", canal
    # "Cirlene Dasilvia") sai no `return` acima e continua sem letra, tendo 5
    # candidatas certas no LRCLIB. Alcançá-lo exigiria tratar o título inteiro
    # como crédito — e medido, isso relaxa igualmente "Adele"/"Thunderstruck",
    # que é o wrong-song bug que esta guarda existe para impedir: pelas
    # palavras, os dois casos são indistinguíveis. Quem sabe diferenciar é o
    # modelo (a FRONTEIRA do `CLAUDE.md`: significado é dele, identidade é do
    # código), não uma regra de texto.
    creditado = {t for t in _norm(parts[0]).split() if t}
    creditado |= {t for t in _norm(parts[1]).split() if t}
    channel = {t for t in _norm(artist).split() if t}
    if not creditado or not channel:
        return False
    return not (creditado & channel)


def _looks_like_uploader(artist: str) -> bool:
    """Is this 'artist' actually a YouTube channel name?

    Decides whether an artist that matched NOTHING should be ignored (a
    karaoke channel, so fall back to the title) or trusted as a refusal (a real
    performer, so the pairing does not exist and we must not serve someone
    else's words).
    """
    return bool(_UPLOADER_RX.search(artist or ""))


def _effective_length(synced_raw: str) -> float:
    """Seconds at the LAST cue, or 0.0 when the blob carries no timing.

    This is the honest, self-describing measure of which recording a lyric set
    belongs to. LRCLIB's `duration` field is community-entered and frequently
    wrong — measured on Bohemian Rhapsody, entries labelled 218s and 333s carry
    cues running to 5:49 — whereas a cue at 5:49 is direct evidence that the
    recording is at least that long.

    A lower bound, not the length: a track can play on after its last word.
    Used for RANKING and for rejecting only the impossible case (lyrics running
    past the audio).
    """
    last = 0.0
    for line in (synced_raw or "").splitlines():
        line = line.strip()
        if not line.startswith("["):
            continue
        end = line.find("]")
        if end < 0:
            continue
        stamp = line[1:end]
        try:
            mm, _, ss = stamp.partition(":")
            last = max(last, int(mm) * 60 + float(ss))
        except (ValueError, TypeError):
            continue
    return last


# How far two first-cue times may sit apart and still describe the same
# recording. CALIBRATED, not chosen: measured across the corpus, ±0.5s and
# ±1.0s split Djavan / Flor de Lis into 71% agreement when every one of its
# variants (12.2s and 10.3s) describes one recording, while ±3.0s bought
# nothing over ±2.0s. The knee is here.
_ONSET_CLUSTER_SECONDS = 2.0


# Quanto da gravação uma folha precisa cobrir para que a sua DURAÇÃO possa
# anular o desacordo de início (ver o uso em `_pick_row`).
#
# ⚠️ NÃO É UM PISO DE QUALIDADE e não corta nada sozinho: só decide se uma
# linha ganha o direito de contradizer o consenso da maioria. Uma folha com
# pouca cobertura continua a ser servida quando é o que existe — o que ela não
# pode é VENCER uma folha completa por acaso de duração.
#
# 0.5 porque o que se quer excluir é a folha que mal começa: a linha-piada de
# "Never Gonna Give You Up" tem um cue em 0.0s (cobertura 0%), enquanto as 47
# reais acabam em ~211s num vídeo de 213 (99%). Entre 0% e 99% não há nada a
# calibrar, e metade fica longe das duas pontas.
_COBERTURA_MINIMA = 0.5


# A que distância do fim do vídeo uma folha deixa de ser um bom encaixe, e a
# escada vale a pena continuar a descer.
#
# ⚠️ NÃO É UM FILTRO e não esconde nada: só decide se se procura MAIS. A folha
# que já se tem continua a ser servida se nada melhor aparecer.
#
# 30s porque é o mesmo número que `autoAlign.WRONG_SHEET_SECONDS` usa no
# cliente para dizer "isto é de outra gravação" — a escada e o jogador passam a
# concordar sobre o que é um desencaixe, em vez de cada um ter o seu.
_ENCAIXE_TOLERAVEL_SEGUNDOS = 30.0


def _first_worded_cue(synced_raw: str) -> float | None:
    """Seconds at the first cue that actually carries WORDS.

    Blank leading cues (`[00:00.00]` with nothing after it) are common padding
    and say nothing about when singing starts, so they are skipped — counting
    them would make every padded set look like it begins at zero.
    """
    for line in (synced_raw or "").splitlines():
        line = line.strip()
        if not line.startswith("["):
            continue
        end = line.find("]")
        if end < 0:
            continue
        if not line[end + 1 :].strip():
            continue
        stamp = line[1:end]
        try:
            mm, _, ss = stamp.partition(":")
            return int(mm) * 60 + float(ss)
        except (ValueError, TypeError):
            continue
    return None


def _onset_consensus(rows: list) -> float | None:
    """The first-cue time most uploaders agree on, or None.

    WHY THIS EXISTS
    ===============
    A lyric set whose words start 12 seconds off is unusable for karaoke — the
    founder's bar is that even ONE second is intolerable — and LRCLIB carries
    several timings per song with no field that says which is right. Measured
    on the live API:

        AC/DC / Thunderstruck   13 of 14 versions agree on 29.0s; one says 5.5s
        Adele / Hello           17 of 20 say 18.2s; three say 5.8s (12.4s out)
        Radiohead / Creep       every variant within 1.4s
        Queen / Bohemian Rh.    unanimous

    So the crowd already knows. Nobody had asked it: `_pick_row` ranked on the
    LAST cue (a length signal, for identifying the recording) and never looked
    at where the singing starts.

    This needs NO audio, no model and no licence — it is the cheap first gate
    the plan called for, and it is what stops a single bad upload being served
    as if it were the song.

    Returns None when there is nothing to agree on (fewer than three timed
    versions), in which case ranking is left exactly as it was — a consensus of
    two is not a consensus.
    """
    onsets = []
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        onset = _first_worded_cue(str(row.get("syncedLyrics") or ""))
        if onset is not None:
            onsets.append(onset)
    if len(onsets) < 3:
        return None
    # The centre of the largest cluster, not the mode: near-identical times
    # (12.2s and 10.3s for the same recording) must count as agreement rather
    # than as two rival answers.
    best_members: list[float] = []
    for candidate in onsets:
        members = [o for o in onsets if abs(o - candidate) <= _ONSET_CLUSTER_SECONDS]
        if len(members) > len(best_members):
            best_members = members
    # A plurality is not agreement. Below half, the versions genuinely disagree
    # and forcing a winner would be inventing one.
    if len(best_members) * 2 <= len(onsets):
        return None
    return sum(best_members) / len(best_members)


def _norm_title(s: str) -> str:
    """Title reduced to comparable words.

    NOT `_norm`, which also deletes conjunctions — correct for ARTIST names
    ("Chitãozinho & Xororó" is one act however it is spelled) and wrong for
    titles, where "Me and My Broken Heart" would lose a word that is part of
    the song's name.

    Shares `_BRACKETED_RX` with the query cleaner so the two cannot drift into
    disagreeing about what counts as a title.
    """
    s = _BRACKETED_RX.sub(" ", s or "")
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _title_plausible(asked: str, row_title: str) -> bool:
    """Could this row plausibly BE the song that was asked for?

    THE GAP THIS CLOSES. Every existing guard checks the ARTIST — `_best_row`
    refuses "Adele / Thunderstruck" because the pairing is wrong. Nothing
    checked whether the row's TITLE resembled the request at all, so LRCLIB's
    fuzzy search could answer a query with an unrelated song and we rendered
    its words full-screen, with nothing to say it was a guess:

        asked "Ana-1"  ->  "Ana Baashaak 1 Live" by Mayada El Henawy (Arabic)
        asked "Bea-1"  ->  "Move Slowly (feat. Bea Anubis)"
        asked "zzz 9"  ->  "Nocturne No. 1 in B-Flat Minor"

    A room singing along to a completely different song's lyrics is worse than
    a room with no lyrics: the second is an honest empty stage, the first looks
    like the product is broken.

    CALIBRATED, NOT GUESSED. Scored against real titles and junk ones:

        real titles (12, incl. messy YouTube ones)   min 1.00
        junk titles (those that matched at all)      max 0.42

    A containment match scores 1.00, which is what carries the real cases —
    "Creep" is inside "radiohead  creep", "Africa" inside "Map of Africa". The
    threshold sits in the empty middle of that gap, so it is not sensitive to
    where exactly it is placed.

    Deliberately generous about the LOOSE direction: this must never refuse a
    real song. A wrong-but-similar title (`Map of Africa` for `Africa`) still
    passes, because the artist gate and the duration/cue scoring below are the
    tools for choosing BETWEEN plausible rows. This one only excludes rows that
    are not about the same song at all.
    """
    a, b = _norm_title(asked), _norm_title(row_title)
    if not a or not b:
        # Nothing to compare — do not invent a refusal. The artist gate and the
        # ladder above are still in force.
        return True
    if a in b or b in a:
        return True
    return SequenceMatcher(None, a, b).ratio() >= _TITLE_MATCH_FLOOR


def _pick_row(
    rows: list, *, artist: str, duration: float, gate_artist: bool, title: str = ""
) -> dict | None:
    """One scoring pass. See `_best_row` for why it runs twice."""
    # What most uploaders say about when the singing starts. None when there is
    # no real agreement, in which case this term drops out entirely.
    consensus = _onset_consensus(rows)
    best: tuple[int, int, int, float, float, dict] | None = None
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        if _result_from_payload(row) is None:
            continue
        # The artist gate fires only when the artist DISAGREES with every row.
        # A karaoke upload's "artist" is the YouTube channel ("Sing King"), so
        # it matches nothing — and refusing on that basis would break the exact
        # case that makes karaoke work. Handled by `_trustworthy_artist` below:
        # this loop is run twice, once gated and once not.
        if gate_artist and not _artist_matches(artist, str(row.get("artistName") or "")):
            continue
        # Is this row even about the song that was asked for? See
        # `_title_plausible` — the artist guards above cannot catch a row whose
        # TITLE is unrelated, which is how an Arabic song answered "Ana-1".
        if title and not _title_plausible(title, str(row.get("trackName") or "")):
            continue
        synced_raw = str(row.get("syncedLyrics") or "").strip()
        has_synced = bool(synced_raw)
        # TRUST THE CUES, NOT THE `duration` FIELD.
        #
        # Measured on the live API, Queen / Bohemian Rhapsody: seven entries
        # labelled 218, 333, 347, 354, 355 and 357 seconds — but EVERY one of
        # their timing sets ends around 5:46-5:49. They all describe the same
        # ~355s master, and most of the duration labels are simply wrong. Sorting
        # on that field picks a version by its metadata typo.
        #
        # The last cue is a hard LOWER BOUND on the recording's real length: a
        # 218s recording cannot contain a lyric at 5:46. So the cues identify
        # the recording where the metadata does not.
        effective = _effective_length(synced_raw)
        try:
            row_dur = float(row.get("duration") or 0.0)
        except (TypeError, ValueError):
            row_dur = 0.0
        # Prefer the measured length; fall back to the claimed one.
        length = effective or row_dur
        gap = abs(length - duration) if (duration and length) else _NO_DURATION_GAP
        # THE LAST CUE VETOES; THE DURATION RANKS.
        #
        # `effective` is a hard LOWER bound (a 218s recording cannot hold a cue
        # at 5:46) and that is exactly what the rejection above uses it for. But
        # it cannot RANK, because versions of one song share their lyrics: for
        # Raul Seixas / "Sociedade Alternativa" all eight candidates end their
        # last cue at 171s, so every gap was an identical 16.1 and the winner
        # was whichever row happened to sort first — a ~172s cut, against a 187s
        # video, 21s out of step by the final verse.
        #
        # LRCLIB offered an EXACT 187s row. The duration field is noisy, which
        # is why it must not be the primary signal, but as a tiebreaker among
        # rows the cues cannot separate it is the only thing that knows an outro
        # from an edit. Bohemian Rhapsody still behaves: its last cue (349s)
        # rejects the 263s and 317s rows before this line is reached, and the
        # survivors are then ordered by how close their length really is.
        dur_gap = abs(row_dur - duration) if (duration and row_dur) else _NO_DURATION_GAP
        # LYRICS RUNNING PAST THE AUDIO ARE IMPOSSIBLE — so this pairing is
        # provably wrong, and it sorts last. But it is DEMOTED, not dropped.
        #
        # THE REPORTED MISS: "o dia em que a terra parou - without lyrics".
        # LRCLIB has six Raul Seixas cue sets for it and every one ends its last
        # cue at 259.0s — six independent uploaders agreeing on the timing. The
        # song's uploads run 221s to 266s (measured: 221, 260, 263, 263, 266),
        # and against a 221s cut every one of those six is 38s long. `continue`
        # discarded all of them and the user got a blank panel, on a song whose
        # words we plainly have.
        #
        # A recording longer than its lyrics stays ordinary (outro, instrumental
        # tail) and is not penalised at all — the asymmetry is the point.
        #
        # Ranking rather than filtering is this function's own stated rule, and
        # it holds here for the same reason: a 221s edit with 259s of cues will
        # drift by the final verse, which is worse than a match and better than
        # nothing. Whenever a properly-fitting set exists it still wins outright,
        # because this term leads the tuple.
        overrun = 0
        if duration and effective and effective - duration > _DURATION_TOLERANCE_SECONDS:
            # Far enough past the audio and it is not this song at all — still
            # refused, because drifting by minutes is worse than a blank panel.
            # A 60s clip cannot be a 349s recording no matter how few candidates
            # remain, and Creep's 231s studio cues against a 200s live cut would
            # exceed the 30s the player's own offset clamp treats as "wrong
            # recording" anyway.
            if effective > duration * _DURATION_OVERRUN_LIMIT:
                continue
            overrun = 1
        # Rank, never filter. A set whose words start where nobody else's do
        # is DEPRIORITISED, not discarded — if it is the only thing we have,
        # late words still beat a blank stage.
        off_consensus = 0
        if consensus is not None and has_synced:
            onset = _first_worded_cue(synced_raw)
            if onset is not None and abs(onset - consensus) > _ONSET_CLUSTER_SECONDS:
                off_consensus = 1
            # ⚠️ MAS O CONSENSO DESCREVE A VERSÃO MAIS COMUM, NÃO A QUE TOCA —
            # e quando as duas são diferentes, punir o desacordo é escolher a
            # errada de propósito.
            #
            # MEDIDO, relatado pelo fundador: "Noel - Silent Morning" num vídeo
            # de **331s**. O LRCLIB tem uma linha de 331s (a mix estendida) e
            # várias do single de ~265s. O consenso de início é **34,76s** — o
            # do single, porque o single é maioria — e a linha de 331s começa
            # em **42,6s**. Ela levava `off_consensus = 1` e perdia para uma
            # folha 66 segundos mais curta, apesar de encaixar ao segundo.
            #
            # A REGRA: quando a duração do vídeo é conhecida e esta linha a
            # encaixa dentro da tolerância, ela não é "um upload com o tempo
            # errado" — é a gravação certa, que legitimamente começa noutro
            # instante. O voto da maioria não vale contra uma medida directa.
            #
            # ⚠️ E ISTO NÃO DESLIGA A GUARDA: ela continua a correr em tudo o
            # que não encaixa pela duração, que é exactamente a população para
            # a qual foi construída (um upload solitário com o tempo trocado,
            # contra 13 que concordam).
            #
            # ⚠️ E A FOLHA TEM DE COBRIR A GRAVAÇÃO, não só encaixar na
            # duração. Sem esta metade a regra tem uma regressão REAL, medida:
            # "Never Gonna Give You Up" tem no LRCLIB uma linha-piada de **1
            # cue** — `*Rickrolling*` aos 0.0s — com `duration` 213,5s, que
            # encaixa ao segundo num vídeo de 213s. O desacordo de início dela
            # é justamente o que a guarda do consenso existe para apanhar, e a
            # minha primeira versão desta regra limpava-o: a piada ganhava das
            # 47 linhas verdadeiras.
            #
            # `effective` (o último cue) responde a isto sem contar linhas nem
            # olhar o texto: uma folha que cobre a gravação acaba perto do fim
            # dela; a piada acaba aos 0.0s. É o mesmo sinal que o `overrun`
            # acima já usa, lido do outro lado.
            cobre = bool(effective and effective >= duration * _COBERTURA_MINIMA)
            if (
                off_consensus
                and cobre
                and row_dur
                and abs(row_dur - duration) <= _DURATION_TOLERANCE_SECONDS
            ):
                off_consensus = 0
        # `overrun` leads: a set that cannot belong to this recording loses to
        # ANY set that can, including an unsynced one. Only when every candidate
        # overruns does the best-fitting overrunning set get used.
        rank = (overrun, 0 if has_synced else 1, off_consensus, gap, dur_gap)
        if best is None or rank < best[:5]:
            best = (*rank, row)
    return best[5] if best else None


async def _search_lyrics(
    client: httpx.AsyncClient, query: str, *, artist: str = "", duration: float = 0.0
) -> LyricsResult | None:
    """Title-first lookup via LRCLIB's search index.

    This is what makes karaoke work. `/api/get` demands an exact artist AND
    title, but a karaoke track's "artist" is the YouTube channel ("Sing King"),
    not the performer — so `/api/get` returns nothing for the majority of real
    party queue items. `/api/search` matches on the song itself.

    `artist` and `duration` are advisory: they narrow the candidates when the
    caller knows them (see `_best_row`) and are simply absent otherwise, which
    is the pre-existing karaoke case.

    Lets transport errors PROPAGATE. Returning `None` here would be
    indistinguishable from "this song has no lyrics", and the caller caches
    that verdict for 30 days — one dropped connection would blank the stage
    for a month."""
    resp = await client.get(SEARCH_BASE, params={"q": query})
    resp.raise_for_status()
    rows = resp.json()
    if not isinstance(rows, list):
        return None
    # `query` is the title text this rung searched on — the only place the
    # self-describing check can see it.
    row = _best_row(rows, artist=artist, duration=duration, title=query)
    return _result_from_payload(row) if row else None


def _encaixe_ruim(found: LyricsResult | None, duration: float) -> bool:
    """A folha que já temos falha o vídeo por muito?

    ⚠️ ISTO EXISTE POR UMA MEDIÇÃO, e por uma afirmação minha que estava
    errada. Eu disse ao fundador que "There Must Be an Angel" não tinha
    conserto — que o LRCLIB não tinha folha para aquela gravação. Tinha: uma
    cujos cues acabam em **291,0s** contra um vídeo de **287s**, erro de 4
    segundos. A servida acabava em 240,8s, erro de 46.

    A razão de ela nunca ser vista: a escada parava no degrau 3. Ele procura
    pelo título limpo (`"Eurythmics, Annie Lennox, Dave Stewart - There Must Be
    An Angel"`), acha uma folha SINCRONIZADA, e `_wants_better` respondia
    `False` — porque só perguntava "tem timing?". O degrau que tira o artista,
    que procuraria `"There Must Be An Angel"` e acharia a de 291s, nunca corria.

    Então a pergunta certa não é "tem timing?" mas "o timing SERVE?".

    ⚠️ E O LIMIAR NÃO CORTA NADA: ele só decide se vale a pena CONTINUAR a
    procurar. O que já se tem é mantido a não ser que apareça coisa melhor —
    ver `_prefer`. Uma faixa com outro instrumental longo (Springsteen, 98s de
    sobra) faz a escada descer mais um degrau e fica com a mesma folha.
    """
    if not duration or found is None or not found.synced:
        return False
    ultimo = max((float(c["time"]) for c in found.synced), default=0.0)
    return abs(duration - ultimo) > _ENCAIXE_TOLERAVEL_SEGUNDOS


def _wants_better(found: LyricsResult | None) -> bool:
    """Should the ladder keep descending?

    THE BUG THIS FIXES. Every rung below rung 1 used to be gated on
    `found is None`, so a rung-1 result carrying PLAIN lyrics but no timing
    stopped the search — and the synced version sitting one rung down was never
    requested. Measured on the project's own quality corpus, this alone
    accounted for 5 of the 6 apparent "no lyrics" songs:

        Tim Maia / Vale Tudo         rung1 plain-only -> 17 synced lines below
        Djavan / Flor de Lis         rung1 plain-only -> 63
        Kenshi Yonezu / Lemon        rung1 plain-only -> 40
        Led Zeppelin / Stairway…     rung1 plain-only -> 59
        Jimi Hendrix / Hey Joe       rung1 plain-only -> 52

    Corpus coverage was 66/72 (92%) and the data supports 71/72 (99%). Only one
    corpus song is genuinely absent from LRCLIB.

    Plain text is the FLOOR, not a stopping condition: karaoke is words that
    move with the music, so a plain-only hit is a degraded answer we keep only
    if nothing better turns up.
    """
    return found is None or not found.synced


def _prefer(
    current: LyricsResult | None,
    candidate: LyricsResult | None,
    duration: float = 0.0,
):
    """Keep the better of two results — synced always beats plain.

    Same rule `_pick_row` already applies WITHIN one response
    (`rank = (0 if has_synced else 1, gap)`); this applies it ACROSS rungs so a
    later rung cannot discard an earlier plain-only result, and an earlier
    plain-only result cannot block a later synced one.
    """
    if candidate is None:
        return current
    if current is None or (candidate.synced and not current.synced):
        return candidate
    # ⚠️ ENTRE DUAS FOLHAS SINCRONIZADAS, GANHA A QUE ENCAIXA NO VÍDEO.
    #
    # Antes a primeira a chegar ficava, e isso custou "There Must Be an Angel":
    # o degrau 3 trazia uma folha que acaba aos 240,8s (vídeo de 287s) e nenhum
    # degrau abaixo podia substituí-la, mesmo trazendo uma que acaba aos 291,0s
    # — 4 segundos de erro contra 46.
    #
    # ⚠️ E SÓ QUANDO A DIFERENÇA É GRANDE, porque o último cue NÃO identifica
    # a gravação sozinho — foi assim que esta regra, na primeira versão,
    # PIOROU a "Silent Morning": trocou uma folha que começa aos 42,7s (as duas
    # linhas que declaram 331s começam exactamente aí) por outra que acaba mais
    # perto do fim mas **começa aos 67,3s** — 25 segundos atrasada no primeiro
    # verso, que é onde alguém repara.
    #
    # `_pick_row` já resolve a escolha DENTRO de uma resposta, com a duração
    # declarada e o consenso de início a pesarem. Esta função só arbitra ENTRE
    # degraus, e deve mudar de ideias apenas quando o degrau de baixo traz algo
    # claramente melhor — não por um punhado de segundos no fim.
    #
    # Sem `duration` nada muda: a regra antiga (a primeira fica) continua.
    if duration and candidate.synced and current.synced:
        def _erro(r: LyricsResult) -> float:
            ultimo = max((float(c["time"]) for c in r.synced), default=0.0)
            return abs(duration - ultimo)

        if _erro(current) - _erro(candidate) > _ENCAIXE_TOLERAVEL_SEGUNDOS:
            return candidate
    return current


async def fetch_lyrics(
    artist: str, title: str, duration: float = 0.0
) -> LyricsResult | None:
    """Look up synced/plain lyrics for a track.

    `None` means LRCLIB ANSWERED and has nothing for this track. A provider
    that could not be reached raises `LyricsUnavailable` instead — the two are
    different facts, and conflating them let a rate-limit be banked as a
    permanent "this song has no words" (see that class).
    """
    artist = (artist or "").strip()
    title = (title or "").strip()
    # An artist is optional — karaoke tracks rarely have a real one. A title is
    # the minimum, since it is what identifies the song.
    if not title:
        return None

    # Duration is part of the cache key: the same (artist, title) legitimately
    # resolves to DIFFERENT lyrics timing depending on which recording is
    # playing, so caching one version's timing under a duration-blind key
    # would serve a 218s single's timing over a 355s album cut.
    ck = _cache_key(artist, title, duration)
    cached = await _read_cache(ck)
    if cached is not None:
        if not cached.get("found"):
            log.info("lrclib_cache_hit_miss", artist=artist[:40], title=title[:40])
            return None
        log.info("lrclib_cache_hit", artist=artist[:40], title=title[:40])
        return LyricsResult(cached.get("synced") or [], cached.get("plain") or "")
    # `cached is None` → no cache row at all (never looked up, or expired) —
    # fall through to a live lookup.

    # A ladder, cheapest and most precise first. Each rung is tried only when
    # the one above found nothing, so the common music-player case (real
    # artist, clean title) still costs exactly one request.
    cleaned = _clean_title(title)
    found: LyricsResult | None = None
    via = ""
    try:
        async with httpx.AsyncClient(timeout=8.0, transport=_TransporteQueEspera()) as client:
            # 1. Exact artist+title. Only meaningful with a real artist.
            #
            # `duration` is forwarded because LRCLIB honours it HERE, and this
            # rung answers first for any real artist — so without it the whole
            # version-matching effort below is unreachable for exactly the
            # common case. Verified against the live API:
            #
            #     /api/get?...Bohemian Rhapsody              -> 355s
            #     /api/get?...Bohemian Rhapsody&duration=218 -> 216s
            #
            # Measured in production before this: asking for the 218s, 354s and
            # 357s cuts all returned the SAME timing, because rung 1 answered
            # from a single stored version every time.
            get_params = {"artist_name": artist, "track_name": title}
            if duration:
                get_params["duration"] = str(int(duration))
            # ⚠️ E SÓ QUANDO O ARTISTA PODE SER O PERFORMER. `/api/get` casa
            # artista E título EXATOS, então pedir `artist_name=ZecaZines` para
            # "Ednardo - Pavão Mysteriozo" é uma chamada que não pode acertar.
            # Medido numa fila real de 36 faixas: 30 trazem o artista no título
            # com um canal pessoal no `channelTitle`, e `_looks_like_uploader`
            # não pega NENHUM deles — o nome não tem palavra de proveniência.
            # Quem responde essa pergunta é `_title_credits_someone_else`, que
            # já existia para o portão de artista (10 das 14 primeiras faixas).
            #
            # Isto não derruba qualidade: o degrau 2 faz a mesma pergunta com a
            # busca, que casa pela MÚSICA. O que cai é só a requisição que já
            # nascia condenada — e era ela que empurrava a fila para o 429.
            if artist and not _title_credits_someone_else(artist, title):
                resp = await client.get(API_BASE, params=get_params)
                if resp.status_code != 404:
                    resp.raise_for_status()
                    data = resp.json()
                    if isinstance(data, dict):
                        found = _result_from_payload(data)
                        via = "get"

            # 2. Search on "<artist> <title>" when we have a real artist.
            #    A bare common title drowns: "Infiel" returns 20 rows across
            #    Spanish and Portuguese acts and Marília Mendonça — whose
            #    version this is — appears in none of the top rows, so the
            #    artist gate correctly refuses them all and the song ends up
            #    with no words at all. Naming her in the QUERY surfaces five
            #    synced entries immediately. Skipped for uploader-shaped
            #    "artists", where the channel name would only pollute the query.
            if _wants_better(found) and artist and not _looks_like_uploader(artist):
                found = _prefer(found, await _search_lyrics(
                    client, f"{artist} {cleaned}", artist=artist, duration=duration
                ), duration)
                via = "search_artist"

            # 3. Search on the cleaned title. This is the karaoke path: the
            #    channel is not the artist, and "(Karaoke Version)" is not part
            #    of the song name.
            if _wants_better(found) or _encaixe_ruim(found, duration):
                found = _prefer(found, await _search_lyrics(
                    client, cleaned, artist=artist, duration=duration
                ), duration)
                via = "search_clean"

            # 3. Search on the raw title, in case cleaning removed something
            #    that mattered (a song whose real name is bracketed).
            if (_wants_better(found) or _encaixe_ruim(found, duration)) and cleaned != title:
                found = _prefer(found, await _search_lyrics(
                    client, title, artist=artist, duration=duration
                ), duration)
                via = "search_raw"

            # 4. A MEDLEY: one upload carrying two songs, "CUIDA BEM
            #    DELA/AQUELA MÚSICA" or "Halo / Walking On Sunshine". LRCLIB
            #    indexes each song separately, so the combined string matches
            #    nothing while the first half matches 46 and 70 cues
            #    respectively.
            #
            #    LAST rung on purpose. It is the least precise thing we do —
            #    it deliberately discards half the title — so it only runs
            #    once every more faithful reading has failed, and only when a
            #    slash actually splits the cleaned title. Measured: 1.4% of
            #    banked titles are medley-shaped, and the bracket-stripping
            #    above already removes the false ones ("Lyrics / Letra",
            #    "Frozen / Single Version") before this sees them.
            #
            #    The FIRST part is used because that is the song the upload is
            #    named for; a room asking for "cuida bem dela" gets the song
            #    they asked for, not the one appended to it.
            if _wants_better(found) or _encaixe_ruim(found, duration):
                head = _MEDLEY_RX.split(cleaned, maxsplit=1)[0].strip()
                # One word is enough: measured, 10% of real party queries are
                # single-word songs ("africa", "creep", "believer"), so a
                # two-word floor here would refuse exactly the titles most
                # likely to be a whole song name. The `head != cleaned` check
                # is what stops this from re-searching the same string.
                if head and head != cleaned:
                    # EXACT-match first, for the same reason rung 1 exists: a
                    # free-text search for a short song name drowns. Measured,
                    # `q=Halo` returns "Halo Halo" by three other artists and
                    # the artist gate correctly refuses all of them, while
                    # /api/get?artist=Beyoncé&track=Halo has it. Splitting a
                    # medley is only useful if the split half is then looked
                    # up the precise way.
                    if artist:
                        try:
                            resp = await client.get(
                                API_BASE,
                                params={"artist_name": artist, "track_name": head},
                            )
                            if resp.status_code != 404:
                                resp.raise_for_status()
                                data = resp.json()
                                if isinstance(data, dict):
                                    found = _prefer(found, _result_from_payload(data), duration)
                                    via = "get_medley"
                        except (httpx.HTTPError, ValueError):
                            pass  # fall through to the search below
                    if _wants_better(found) or _encaixe_ruim(found, duration):
                        found = _prefer(found, await _search_lyrics(
                            client, head, artist=artist, duration=duration
                        ), duration)
                        via = "search_medley"

            # 5. O LADO DIREITO DO SEPARADOR DE ARTISTA: "Fulano - Música".
            #
            #    ⚠️ ESTE DEGRAU FECHA 12 DE 12 FALHAS MEDIDAS. Construído um
            #    corpus de 175 títulos reais do banco cuja música EXISTE no
            #    LRCLIB (`tests/corpus/titulos.json`), a limpeza sozinha acha a
            #    letra em 163 — 93%. As 12 que falham têm todas a mesma forma:
            #    o artista fica na consulta e o LRCLIB não o reconhece porque o
            #    upload o escreve de um jeito que a tabela não tem:
            #
            #        "Lobão e Os Eremitas da Montanha - Inútil"   -> "Inútil"
            #        "Caetano Veloso Canta Amalia Rodrigues - …"  -> "Estranha Forma de Vida"
            #        "【公式和訳】クイーン – … / Queen - We Are the Champions"
            #
            #    Com este degrau: **175 de 175, 100%**.
            #
            #    ⚠️ E É UM DEGRAU, NÃO UMA REGRA NOVA — a mesma forma do
            #    `search_medley` logo acima: corre por ÚLTIMO, só quando toda
            #    leitura mais fiel já falhou, e só quando o separador existe
            #    mesmo. Um título sem " - " não é tocado.
            #
            #    O lado DIREITO (e não o esquerdo, como no medley) porque a
            #    convenção do YouTube é "Artista - Música": o que interessa
            #    está depois. Quando há mais de um separador, o primeiro é o
            #    que divide artista de música.
            if (_wants_better(found) or _encaixe_ruim(found, duration)) and " - " in cleaned:
                cauda = cleaned.split(" - ", 1)[1].strip()
                # `cauda != cleaned` é o que impede re-procurar a mesma string;
                # o piso de 3 caracteres evita consultar um resto vazio ou "a".
                if len(cauda) >= 3 and cauda != cleaned:
                    found = _prefer(found, await _search_lyrics(
                        client, cauda, artist=artist, duration=duration
                    ), duration)
                    via = "search_sem_artista"
    except (httpx.HTTPError, ValueError) as exc:
        # A transport failure is NOT evidence the song has no lyrics — caching
        # it would blank the stage for 30 days over one bad request. NOTHING is
        # written here, and the caller is told the difference.
        log.warning("lrclib_call_failed", artist=artist[:40], title=title[:40], error=str(exc))
        raise LyricsUnavailable(str(exc)) from exc

    if found is None:
        await _write_cache(ck, None)
        log.info("lrclib_not_found", artist=artist[:40], title=title[:40], cleaned=cleaned[:40])
        return None

    await _write_cache(ck, {"synced": found.synced, "plain": found.plain})
    log.info(
        "lrclib_ok",
        artist=artist[:40],
        title=title[:40],
        via=via,
        synced_lines=len(found.synced),
        has_plain=bool(found.plain),
    )
    return found


__all__ = ["LyricsResult", "LyricsUnavailable", "fetch_lyrics"]
