"""One store for songs. Both apps write it; both apps read it.

WHAT IT REPLACES
================
Two stores holding the same kind of fact, that could not read each other:

    HOME#RESOLVE   music    ONE winner per key
    HOME#KARAOKE   karaoke  a RANKED LIST per key

Measured on production: 514 keys existed in both and **97 (19%) resolved to a
different videoId**. Neither store was reliably better — music's pick looked
wrong on 4, karaoke's on 13, and **76 were genuine variants** where both were
defensible. So the merge cannot pick a winning store; it has to keep the
candidates and let each app's ranker decide.

CANDIDATES, NOT A WINNER
========================
A row holds up to 8 candidate videos. Music ranks them and plays the top one;
karaoke ranks them by singability and shows the list. That single change is what
lets karaoke read this store at all — `search.py` used to skip the index
entirely whenever `want_choices=True`, because a one-winner hit *"reads as
broken"* for a party, and that bypass is the reason the second store had to
exist.

WHY THERE IS NO REVERIFICATION LADDER
=====================================
The old index stored ONE winner, written from the best pool available at that
moment. On a thin day — quota tripped, a provider timing out, an official
upload not yet indexed — the best available was a cover, and the row then
served it FOREVER: the only eviction path was a playback failure, and a cover
plays perfectly. Measured 2026-08-02: "AC/DC Thunderstruck" and "thunderstruck"
both froze to a guzheng cover, while the ranker scored the official upload
1.914 against its 1.114. The ranker was never wrong; nothing ever asked it
again.

That needed a whole background re-check ladder (`_schedule_reverification`,
`_reverify`, `_stored_artist_is_wrong`), all now deleted. Keeping candidates
and ranking them ON EVERY READ makes the failure impossible by construction: a
better pick cannot be frozen out, and improving `_score_envelope` improves
every banked song retroactively without re-searching anything.

**The array order is insertion recency, never rank.** A ranking frozen into
storage is exactly the 97-disagreement bug: it makes one app's judgement the
other's data. `docs/decisoes-medidas.md` §2 reverses the stored order and
requires every user-visible assertion to still pass.

FACTS ARE STORED, VERDICTS ARE NOT
==================================
`categoryId`, `durationSeconds`, `hasSyncedLyrics` and `lyricLengthSeconds` are
kept because the rankers need them and re-fetching costs YouTube quota. They are
properties OF THE VIDEO. Nothing here records which candidate won.

`lyricsProbedAt` is null when LRCLIB has never been asked — a third state the
old boolean could not express. `singable` was written defaulting to False and
read defaulting to True in two places and as `is not False` in a third, so the
same absent field meant three different things.

NO TTL, EVER
============
A resolved song is a fact. It goes stale when the upload dies, which is a
real-world event reported by `forget_candidate`, not a clock. Rows here write no
`ttl` and no `ttlSeconds` — see `shared/dynamodb.TTL_ATTRIBUTE` for what the
wrong name costs (314,227 stranded rows).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from hearqa_ai.home.discovery import identity
from hearqa_ai.home.discovery.song_key import (
    SCHEMA_PREFIX,
    SONG_PK,
    AliasKey,
    SongKey,
    artist_prefix,
    harvest_claim,
)
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import recording_judge
from hearqa_ai.shared.dynamodb import (
    get_item,
    get_items,
    query_by_pk_with_sk_prefix,
    update_item,
)

log = get_logger(__name__)

# Candidates kept per song. Inherited from `menu_store._MAX_ENTRIES`, where it
# was calibrated: a party needs a real menu to choose from, and 8 covers the
# version ladder (official video, - Topic audio, remaster, live) without letting
# one song's row grow without bound.
MAX_CANDIDATES = 8

# Batch ceiling for `get_many`, matching the old index's batch ceiling so one
# request cannot fan out unboundedly.
_MAX_BATCH = 100

#: Quantos intérpretes uma consulta de famosas lê, e com que concorrência.
#: Medido: 100 nomes em série levavam 10,2s contra os 2,5s da rota; em
#: paralelo com teto, 0,43s.
_ARTISTAS_POR_LEITURA = 40
_LEITURAS_EM_PARALELO = 10


def _clean(candidate: dict[str, Any], *, now: int) -> dict[str, Any] | None:
    """Normalise one candidate for storage. None when it is not playable."""
    video_id = str(candidate.get("videoId") or "").strip()
    if not video_id:
        return None

    duration = candidate.get("durationSeconds")
    out: dict[str, Any] = {
        "videoId": video_id[:512],
        "title": str(candidate.get("title") or "")[:200],
        "artist": str(candidate.get("artist") or "")[:120],
        # DynamoDB rejects Python floats.
        "durationSeconds": int(duration) if duration else 0,
        "srcKind": str(candidate.get("srcKind") or "youtube")[:16],
        "firstSeenAt": int(candidate.get("firstSeenAt") or now),
        "lastConfirmedAt": int(candidate.get("lastConfirmedAt") or now),
    }
    # Optional facts: absent means UNKNOWN, which is not the same as false or
    # zero. Only write them when we actually know.
    if candidate.get("categoryId"):
        out["categoryId"] = str(candidate["categoryId"])[:8]
    # THE ARTIST'S OWN CHANNEL, and it was being fetched and thrown away on
    # every single write.
    #
    # `enrich_videos` already returns it — `channelId` rides in the `snippet`
    # part the call pays for either way — and this allowlist simply did not
    # copy it through. So the one fact that makes the CHEAP path reachable was
    # discarded 5,278 times.
    #
    # WHY IT MATTERS, measured on production: harvesting a channel costs ~0.04
    # units per track from the 10,000/day pool, against ~4.00 per track from
    # the 100/day search bucket — 100x cheaper. But `harvest_channel` needs a
    # channelId, and `youtube.py:396` records the ceiling that follows:
    # "the harvester only enumerates channels that radio already served, so a
    # channel filtered out of SEARCH can never enter the catalogue at all."
    #
    # Concretely: 78% of banked artists (1,446 of 1,845) have exactly ONE
    # track. Asking for "2pac" returns a queue of one. His channel holds 30,
    # for 2 units, from the pool that is 99% idle.
    #
    # ⚠️ IT IS API RESPONSE DATA, so it falls under the same 30-day refresh
    # rule as `videoId` and `categoryId` (YouTube Developer Policies III.E.4).
    # Storing it is compliant BECAUSE `refresh_sweep` re-stamps it; do not
    # store it anywhere that sweep cannot reach.
    if candidate.get("channelId"):
        out["channelId"] = str(candidate["channelId"])[:64]

    # QUE TIPO DE UPLOAD É ESTE, e por que é CALCULADO aqui em vez de copiado.
    #
    # `version` decide se o app mostra o VÍDEO ou a capa quadrada, e este
    # allowlist não o copiava — exatamente o mesmo buraco do `channelId`, no
    # mesmo lugar, pela mesma razão. Medido na tabela de produção: das 6.102
    # faixas do índice, `version` estava ausente em **6.102**. Cem por cento.
    #
    # Então `isOfficialVideo` devolvia `false` para o catálogo INTEIRO e todo
    # clipe 16:9 era servido dentro de uma moldura quadrada, com tarjas pretas
    # em cima e embaixo — foi o que o fundador viu em "Evidências".
    #
    # ⚠️ CALCULADO, NÃO COPIADO, e a diferença é o que conserta as 6.102 linhas
    # já gravadas. `_classify_version` lê o TÍTULO, que o índice guarda desde
    # sempre: não custa quota, não custa rede, não precisa de varredura. Copiar
    # só arrumaria as escritas futuras e deixaria o catálogo existente quebrado
    # até cada linha ser reescrita por acaso.
    #
    # O valor que chega ganha do calculado quando existe: quem enriqueceu de
    # verdade sabe mais que um classificador de título.
    from hearqa_ai.home.discovery.version_kind import _classify_version

    versao = str(candidate.get("version") or "").strip() or _classify_version(
        out["title"]
    )
    if versao:
        out["version"] = versao[:24]
    if candidate.get("lyricsProbedAt"):
        out["lyricsProbedAt"] = int(candidate["lyricsProbedAt"])
        out["hasSyncedLyrics"] = bool(candidate.get("hasSyncedLyrics"))
        if candidate.get("lyricLengthSeconds"):
            out["lyricLengthSeconds"] = int(candidate["lyricLengthSeconds"])
    # QUAL GRAVAÇÃO DESTA MÚSICA TOCAR, e era descartado em toda escrita.
    #
    # ⚠️ MESMO BURACO DO `channelId`, NA MESMA LISTA, PELA SEGUNDA VEZ. A
    # colheita manda o campo nos dois sítios (`harvest.py:554` e `:901`) com o
    # comentário dizendo que é "a única medida que compara duas gravações da
    # mesma música" — e este allowlist não o copiava. MEDIDO no índice inteiro:
    # **0 de 27.220 candidatos** tinham `viewCount`.
    #
    # O efeito: `_o_canonico_primeiro` ordena por este campo, seu `_views()`
    # devolve -1 quando ele falta, e `sorted` é estável — então a função ficou
    # INERTE desde que foi escrita. Medido na banda do topo de `new wave`, com
    # as views buscadas ao vivo, o que a fila servia:
    #
    #     The Police — Roxanne     1.276 views   (o clipe oficial está na MESMA
    #     The B-52's — Love Shack    377          linha, já guardado)
    #     Gary Numan — Cars            0
    #
    # ⚠️ `is not None`, NUNCA VERDADE-FALSIDADE. Zero medido significa "ninguém
    # assistiu" e é evidência; ausente significa "o YouTube esconde a contagem"
    # e é silêncio. Colapsar os dois é o defeito que este projeto já registra
    # em `one-return-value-two-facts`, e aqui faria uma linha antiga perder
    # para qualquer upload novo.
    if candidate.get("viewCount") is not None:
        try:
            out["viewCount"] = int(candidate["viewCount"])
        except (TypeError, ValueError):
            pass
    if candidate.get("policyVersion"):
        out["policyVersion"] = str(candidate["policyVersion"])[:8]
    return out


def o_tocavel(candidatos: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Qual destas gravações a fila deve TOCAR. Nunca `candidates[0]` cru.

    ⚠️ UM SHORT DO YOUTUBE PRENDE O OUVINTE, e foi assim que apareceu: a
    estação de `sertanejo` abriu "Telefone Mudo" num Short de 61s, ele tocou,
    REPETIU SOZINHO e a fila nunca avançou. Um Short é um formato próprio —
    vertical, até 3 minutos — e o player do YouTube o faz dar loop em vez de
    emitir `ended`. O app espera um evento que nunca chega.

    A linha tinha OITO candidatos e sete eram a gravação de verdade:

        61s   Telefone Mudo | Trio Parada Dura - Verão Maior   <- tocou este
        197s  Telefone Mudo
        202s  Trio Parada Dura - Telefone Mudo | 40 Anos
        269s  Trio Parada Dura - Telefone Mudo | Verão Maior

    ⚠️ E A DURAÇÃO NÃO É UM PISO ABSOLUTO — seria a régua de volta. Um Short
    pode ter 3 minutos e "Her Majesty" dos Beatles tem 23 segundos legítimos.
    O que se faz aqui é COMPARAR IRMÃOS da mesma linha: se sete gravações da
    mesma música duram ~200s e uma dura 61s, a de 61s é a destoante. Quando a
    linha só tem a curta, ela fica — nada é apagado, porque não há com o que
    comparar.

    MEDIDO no índice: 208 linhas têm `[0]` com ≤90s; dessas, apenas **16**
    guardam um irmão de duração normal. São as 16 que isto resgata — as outras
    192 não têm alternativa e continuam servindo o que têm.

    ⚠️ DURAÇÃO 0 É DESCONHECIDA, NUNCA CURTA. `_clean` grava `0` quando o
    provedor não enriqueceu a faixa, e só 7 linhas de 14.678 estão nesse
    estado — tratá-las como curtas rebaixaria gravação boa por falta de dado.

    ⚠️ E A ORDEM GRAVADA CONTINUA SENDO RECÊNCIA. `test_the_order_is_recency_and_nothing_else`
    e `test_reversing_the_stored_order_changes_nothing_that_matters` prendem
    isso de propósito — *"a caller must never be able to read `candidates[0]`
    as the best"*. Esta função é o leitor que ESCOLHE, e é por isso que ela
    mora aqui e não no `merge`.
    """
    vivos = [c for c in (candidatos or []) if c and c.get("videoId")]
    if not vivos:
        return None

    def _dur(c: dict[str, Any]) -> int:
        try:
            return int(c.get("durationSeconds") or 0)
        except (TypeError, ValueError):
            return 0

    normais = [c for c in vivos if _dur(c) >= _DURACAO_DE_MUSICA]
    if not normais or _dur(vivos[0]) >= _DURACAO_DE_MUSICA or _dur(vivos[0]) == 0:
        return vivos[0]
    return normais[0]


#: Abaixo disto uma gravação é CURTA — e curta só importa quando a mesma linha
#: guarda uma alternativa longa. Não é um piso de admissão: é o limiar da
#: COMPARAÇÃO entre irmãos, e nada é descartado por causa dele.
#:
#: 120s porque um Short vai até 180 e uma música vai de 23s (Her Majesty) a
#: horas. Nenhum número separa os dois no absoluto — por isso este só decide
#: entre gravações que já afirmam ser a MESMA música.
_DURACAO_DE_MUSICA = 120


def merge_candidates(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    *,
    now: int,
) -> list[dict[str, Any]]:
    """Union two candidate lists by videoId, newest-confirmed first.

    Pure, so the merge rule is testable without DynamoDB — and it is the rule
    that decides what survives, so it is worth testing directly.

    Three properties, each load-bearing:

    * **Union, never replace.** Both apps write this row. A blind overwrite —
      which is what `menu_store.remember` did, and was safe only because it had
      exactly one writer — would silently discard the other app's candidates.
    * **Re-confirming refreshes rather than duplicates.** The same videoId seen
      again updates `lastConfirmedAt` and keeps the earlier `firstSeenAt`.
    * **The cap trims the STALEST.** With two writers the cap is contended, so
      it must evict by age rather than by arrival order — otherwise whichever
      app wrote last would push out the other's work.
    """
    by_id: dict[str, dict[str, Any]] = {}

    for candidate in existing:
        cleaned = _clean(candidate, now=now)
        if cleaned:
            by_id[cleaned["videoId"]] = cleaned

    for candidate in incoming:
        cleaned = _clean(candidate, now=now)
        if not cleaned:
            continue
        prior = by_id.get(cleaned["videoId"])
        if prior:
            # Keep the earliest sighting; take the newest of everything else.
            cleaned["firstSeenAt"] = min(
                prior.get("firstSeenAt", now), cleaned["firstSeenAt"]
            )
            # A known fact must not be erased by a writer that did not know it.
            #
            # `channelId` belongs here for the same reason and with sharper
            # stakes: only an ENRICHED write knows it, and most writes are not
            # enriched. Leaving it out would mean one ordinary upsert silently
            # un-harvests an artist — the fact would arrive once and then be
            # wiped by the next play that touched the same row.
            # `version` NÃO entra nesta lista de propósito: `_clean` sempre o
            # produz (calcula do título quando não vem), então nunca está
            # ausente para ser resgatado, e o recém-calculado é tão bom quanto
            # o antigo. Protegê-lo seria fossilizar a classificação de um
            # título que pode ter sido corrigido desde então.
            for field in ("categoryId", "channelId", "lyricsProbedAt",
                          "hasSyncedLyrics", "lyricLengthSeconds"):
                if field not in cleaned and field in prior:
                    cleaned[field] = prior[field]
        by_id[cleaned["videoId"]] = cleaned

    # A TIE MUST NOT SILENTLY FAVOUR THE INCUMBENT.
    #
    # Sorting on `lastConfirmedAt` alone looks right and is not: both apps
    # resolve within the same second constantly, so the whole batch ties, and a
    # stable sort then keeps insertion order — which is the EXISTING list.
    # Measured in the test: karaoke's 8 and music's 1, all stamped `now`, and
    # music's candidate was dropped every time. That is the lost-update bug in
    # a different costume.
    #
    # Tie-break on whether the candidate arrived in THIS write: an incoming
    # candidate is the one we have just seen playing, so it earns its slot over
    # an equally-timestamped incumbent.
    incoming_ids = {
        str(c.get("videoId") or "").strip() for c in incoming
    }
    ordered = sorted(
        by_id.values(),
        key=lambda c: (
            c.get("lastConfirmedAt", 0),
            c["videoId"] in incoming_ids,
        ),
        reverse=True,
    )
    return ordered[:MAX_CANDIDATES]


def lyrics_verdict(candidate: dict[str, Any]) -> bool | None:
    """Has LRCLIB got synced words for this? True / False / None = NEVER ASKED.

    TRI-STATE, and the third state is the point. The old single boolean was
    written defaulting to False and read defaulting to True in two places and
    as `is not False` in a third, so one absent field meant three things.

    The distinction is load-bearing because **1,165 of 3,245 songs are still
    unprobed**. "We asked and there are no words" (an instrumental) and "nobody
    has asked yet" are different facts, and the right response differs by
    surface — which is why this returns the verdict and refuses to apply a
    policy:

      * the JUKEBOX auto-plays to a room that chose nothing, so a wordless
        song is a silent stage. It requires PROVEN words (`is True`).
      * a guest SEARCH shows a labelled choice somebody makes deliberately, so
        an unprobed song is shown and labelled (`is not False`). Hiding it
        would empty a query like `raga jog`, which is the not-found spreading
        this product exists to avoid.

    Merging those two policies regresses one of them in either direction:
    merging down starves the jukebox by 1,165 songs; merging up puts silent
    stages in front of rooms. Pinned in
    `docs/decisoes-medidas.md` §9.
    """
    if not candidate.get("lyricsProbedAt"):
        return None
    return bool(candidate.get("hasSyncedLyrics"))


# WHICH CANDIDATES ARE NOT THE ARTIST'S OWN RECORDING, and which have a
# verdict at ALL. Same two-field shape, same names, as `station_pool` — the
# rule ("keep the artist's own release, reject someone else's cover") lives in
# `shared/recording_judge` and is shared, so the STORAGE should not diverge
# either. Storing only the rejects would make every accepted candidate look
# unjudged and re-judge the row on every write, which is the exact bug
# `station_pool` documents next to `_EXAMINED_FIELD`.
_JUDGED_FIELD = "notTheRecord"
_EXAMINED_FIELD = "judgedIds"


#: O que sabemos SOBRE A MÚSICA, ao lado do que sabemos sobre os vídeos dela.
#:
#: ⚠️ MORA NA MESMA LINHA DE PROPÓSITO. Isto viveu numa partição separada
#: (`HOME#FAME`) com a MESMA chave `s1|artista|título`, e o custo foi
#: estrutural, não de desempenho: nove funções existiam só para reconciliar as
#: duas metades, e servir uma fila fazia quatro leituras onde uma bastava —
#: duas delas na mesma partição.
#:
#: MEDIDO na tabela viva quando a separação foi desfeita: 2.130 vereditos
#: julgavam música que o índice não tem (trabalho jogado fora), e 9.299
#: músicas tocáveis não tinham veredito nenhum. Uma linha só torna as duas
#: coisas impossíveis: não existe veredito órfão, e uma música nova nasce com
#: o lugar do veredito à espera.
CAMPOS_DA_MUSICA = (
    "verdict", "cenas", "listeners", "playcount", "julgadaEm", "regua",
    # ⚠️ ONDE A MÚSICA FICA NO CATÁLOGO DO PRÓPRIO ARTISTA, e ele responde a
    # pergunta que a audiência não responde: "Hold the Line" e "Hey Jude" são
    # ambas a 2ª do artista, mas 1,49M e 1,42M de ouvintes não as separam.
    # Dentro do artista, a distância entre o 1º e o 20º hit é o sinal.
    #
    # ⚠️ GRAVADO NA ESCRITA, LIDO DE GRAÇA NA FILA. Montar a tabela custa
    # 1,25s mesmo cacheada (medido em 153 faixas), contra os 2,5s que o
    # `/play` tem para a fila INTEIRA. Aqui ele viaja na mesma linha que o
    # veredito e a audiência, e `fatos_de` já o traz sem leitura nova.
    "rankNoArtista",
    # ⚠️ O NOME QUE O OUVINTE LÊ. O título do YouTube é técnico —
    # "Jackson do Pandeiro canta 'Sebastiana' TVE 1979", "PINK FLOYD - Topic",
    # "ATRÁS DA VERDE-E-ROSA SÓ NÃO VAI QUEM JÁ MORREU  -  ". Estes dois campos
    # guardam como um catálogo de música escreve a mesma faixa, e são
    # preenchidos pelo mesmo passo que julga a fama.
    "nomeArtista", "nomeMusica",
)


def sobre_a_musica(row: dict[str, Any] | None) -> dict[str, Any]:
    """O que a linha sabe sobre a MÚSICA — nada sobre os vídeos dela.

    Um número ausente fica FORA: zero e "não perguntei" são fatos diferentes,
    e colapsá-los enterraria uma música famosa em qualquer ordenação por
    audiência.

    ⚠️ MAS `verdict` É A EXCEÇÃO, e ela é o que impede um bug conhecido. Uma
    ABSTENÇÃO é gravada como `verdict: None` e significa "já perguntei, a
    fonte não sabe" — um fato, não a ausência de um. Filtrá-la junto com os
    números faria toda música que a fonte não julga ser re-perguntada para
    sempre; é "a cache that drops negatives", que este projeto já pagou uma
    vez. Quem separa os dois estados é `julgadaEm`: sem ele, ninguém
    perguntou.
    """
    linha = row or {}
    fora = {c: linha[c] for c in CAMPOS_DA_MUSICA if linha.get(c) is not None}
    if "julgadaEm" in fora:
        fora["verdict"] = linha.get("verdict")
    return fora


def _playable(
    row: dict[str, Any] | None, *, alone: bool = True
) -> list[dict[str, Any]]:
    """One stored row -> the candidates a caller may actually play.

    `alone=False` says the CALLER HAS OTHER ROWS. That single fact decides
    whether a fully-rejected row may be resurrected — see the fallback below.

    THE ONLY DECODER, deliberately. `get`, `get_many` and `by_artist` all need
    this same view, and three copies of a filter is how a rejected cover comes
    back through whichever path was not updated. This codebase has already paid
    for duplicated decoders twice (`station_pool._decode` says so in its own
    docstring).

    FILTERS, NEVER DELETES. The index is CROSS-USER — one `SONG#` row serves
    everybody — so acting on a model verdict by erasing the row would be
    irreversible for every user at once, and a wrong verdict could only be
    undone by re-paying YouTube quota. `station_pool` reached the same
    conclusion and wrote it down: *callers DEMOTE rather than delete*.

    Costs nothing per read: the verdict is persisted at write time, so this is
    a set membership test, not a model call.
    """
    linha = row or {}
    # ⚠️ O NOME DO CATÁLOGO DESCE PARA O CANDIDATO. Ele é da MÚSICA (mora na
    # linha) e quem monta o envelope recebe o candidato — sem isto o ouvinte
    # continua lendo o título técnico do upload.
    nomes = {
        k: linha[k] for k in ("nomeMusica", "nomeArtista") if linha.get(k)
    }
    candidates = [
        ({**c, **nomes} if nomes else c)
        for c in (linha.get("candidates") or []) if c.get("videoId")
    ]
    rejected = {str(v) for v in (linha.get(_JUDGED_FIELD) or [])}
    if not rejected:
        return _o_canonico_primeiro(candidates)
    kept = [c for c in candidates if str(c.get("videoId")) not in rejected]
    #: O CATÁLOGO CONHECE ESTA MÚSICA? É o que separa um erro do juiz de um
    #: upload que nunca foi gravação nenhuma — e não é piso de fama: qualquer
    #: audiência serve, e `famosa` também. Ver `_ressuscitar` abaixo.
    do_catalogo = bool(
        int(linha.get("listeners") or 0) > 1 or linha.get("verdict") == "famosa"
    )
    # NEVER EMPTY THE *ANSWER* — which is not the same as never emptying the
    # ROW, and getting that distinction wrong served rejected covers for weeks.
    #
    # A row whose every candidate was rejected is plausibly a judge failure
    # rather than a song that stopped existing, so when it is ALL the caller
    # has, serving it beats serving nothing: the caller cannot tell an empty
    # answer from "never resolved" and would re-pay a YouTube search.
    #
    # BUT WHEN THE CALLER HAS OTHER ROWS, that reasoning inverts. "Serving
    # something" is already guaranteed, so resurrecting a rejected row only
    # puts junk back into the competition. Measured on production: the alias
    # "enter sandman" holds six rows, four of them fully rejected (Motörhead,
    # Broken Peach, a guitar backing track, a fan recording) — and Motörhead
    # WON, over Metallica's own official upload sitting in a clean row. Across
    # a 300-row sample, 95 rows (32%) were being served despite being wholly
    # rejected.
    #
    # Removing the four leaves three candidates, all Metallica. The fix is to
    # drop them, not to re-rank them.
    if not kept:
        # ⚠️ RESSUSCITAR SÓ QUEM O CATÁLOGO RECONHECE — medido, e as duas metades
        # doem em direções opostas.
        #
        # Quando o chamador tem OUTRAS LINHAS, ressuscitar uma linha toda
        # rejeitada só devolve lixo à competição. Mas derrubar todas elas
        # apagava 352 ARTISTAS REAIS do índice vivo — Incubus (1,0M ouvintes),
        # Lorde (694k), Cake, Apocalyptica, Demi Lovato, Seal, Motörhead —
        # cada um com UMA linha, rejeitada por engano do juiz. A amostra cega
        # mostrou o canal do próprio Jorge Ben Jor, um `- Topic` do Elvis e um
        # disco dos Melvins entre os rejeitados.
        #
        # A pergunta que separa os dois casos já está gravada na linha: o
        # CATÁLOGO conhece esta música? "Lorde" tem 694.203 ouvintes; o upload
        # "Best Classic Rock Songs 70s 80s 90s…" tem 1. Não é um piso de fama
        # — é a diferença entre uma gravação que existe no mundo e um vídeo que
        # o Last.fm nunca viu.
        #
        # MEDIDO no índice inteiro: derruba 477 linhas (canais de karaoke,
        # aula, 8D, tributo) e ZERO artistas reais.
        if not alone and not do_catalogo:
            log.info("song_store_rejected_row_skipped", candidates=len(candidates))
            return []
        log.warning(
            "song_store_all_rejected",
            candidates=len(candidates),
        )
        return _o_canonico_primeiro(candidates)
    return _o_canonico_primeiro(kept)


def _o_canonico_primeiro(
    candidatos: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Os candidatos com a gravação mais assistida na frente.

    ⚠️ AQUI AS VIEWS SÃO A MEDIDA CERTA, e é o único lugar onde são. Elas
    comparam DUAS GRAVAÇÕES DA MESMA MÚSICA — a mesma canção, o mesmo público
    possível — então a diferença é sobre o upload, não sobre a canção. É assim
    que o clipe oficial ganha do DVD ao vivo e do vídeo de fã.

    ⚠️ E JAMAIS PARA JULGAR FAMA. Medido no índice, o upload que bancamos de
    "Dancing Queen" tem 4.303 views e o de "Wish You Were Here" 41.275: entre
    músicas DIFERENTES a contagem mede a sorte do upload, nunca a canção. Quem
    julga fama é `discovery.fame`, contando cenas.

    ⚠️ SEM CONTAGEM VAI PARA O FIM, MAS NÃO SAI. `viewCount` é `None` nas
    linhas gravadas antes deste campo existir e nos vídeos com contagem
    escondida — tratar ausência como zero é o que faria uma linha antiga
    perder para qualquer upload novo, e tratá-la como culpa esvaziaria o
    índice. Ordenar é estável, então sem contagem nenhuma nada se move.
    """
    def _views(c: dict[str, Any]) -> int:
        v = c.get("viewCount")
        try:
            return int(str(v))
        except (TypeError, ValueError):
            return -1

    return sorted(candidatos, key=_views, reverse=True)


async def get(
    key: SongKey, *, alone: bool = True
) -> list[dict[str, Any]] | None:
    """Every candidate for one song, or None when we have never resolved it.

    Never raises: a storage failure degrades to a miss, which costs quota but
    keeps both products working.
    """
    if not key:
        return None
    try:
        row = await get_item(key.pk, key.sk)
    except Exception as exc:
        log.warning("song_store_read_failed", error=str(exc))
        return None
    if not row:
        log.info("song_store_miss", key=key.sk[:70])
        return None
    # `alone` is the CALLER'S knowledge, not this row's: only whoever resolved
    # the alias knows whether other rows are on the table. A caller reading one
    # key in isolation keeps the protective fallback; one merging several rows
    # passes `alone=False` and lets a fully-rejected row drop out.
    candidates = _playable(row, alone=alone)
    log.info("song_store_hit", key=key.sk[:70], candidates=len(candidates))
    return candidates or None


async def get_many(keys: list[SongKey]) -> dict[str, list[dict[str, Any]]]:
    """Batch lookup for the search path — one BatchGet for every reading of an
    utterance. Widening the ask is free, which is why `find_all` resolves all
    of "toca pink floyd" / "pink floyd" in a single call."""
    wanted = [k for k in keys if k][:_MAX_BATCH]
    if not wanted:
        return {}
    try:
        rows = await get_items([(k.pk, k.sk) for k in wanted])
    except Exception as exc:
        log.warning("song_store_batch_read_failed", error=str(exc))
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for key in wanted:
        row = rows.get((key.pk, key.sk))
        if not row:
            continue
        # Várias chaves numa leitura só: quem chama tem outras linhas, então
        # uma linha toda rejeitada sai em vez de ser ressuscitada. Ver o
        # comentário em `by_artist`.
        candidates = _playable(row, alone=False)
        if candidates:
            out[key.sk] = candidates
    log.info("song_store_batch", asked=len(wanted), hit=len(out))
    return out


async def famosas_de(
    artist_keys: list[str],
    *,
    ainda_vale=None,
    por_artista: int = 60,
    em_paralelo: int = _LEITURAS_EM_PARALELO,
) -> list[dict[str, Any]]:
    """As músicas FAMOSAS e TOCÁVEIS destes artistas. Uma Query por artista.

    ⚠️ ESTA É A CONSULTA QUE O PRODUTO PEDE, e a fusão é o que a tornou
    possível numa leitura. Antes o veredito vivia noutra partição, então
    "quais famosas eu tenho?" era: uma Query por artista no índice, mais um
    BatchGet na flag, mais o cruzamento em memória — e a flag podia conhecer
    música que o índice não tem (2.130 linhas, medidas).

    Agora a linha que tem o vídeo é a mesma que tem o veredito: se voltou
    daqui, toca.
    """
    # ⚠️ TETO DE INTÉRPRETES, e ele existe por medida: sem ele 100 nomes
    # viram 100 Queries dentro de uma rota que tem 2,5s. Em série custava
    # 10,2s; em paralelo com teto, 0,43s.
    # ⚠️ DOBRA AQUI, e a ausência disto devolvia ZERO com 1.057 famosas no
    # banco. O chamador passa o nome como a fonte o escreve ("Fleetwood Mac")
    # e a chave guardada é dobrada ("fleetwood mac") — um prefixo cru não casa
    # com nada, silenciosamente. É "fold on one side only", que este projeto
    # já registrou: dobre uma vez, na fronteira da loja.
    chaves = [
        k for k in dict.fromkeys(
            identity.artist_key(n) for n in artist_keys if n
        ) if k
    ][:_ARTISTAS_POR_LEITURA]
    if not chaves:
        return []
    porta = asyncio.Semaphore(em_paralelo)

    async def _de_um(ak: str) -> list[dict[str, Any]]:
        async with porta:
            try:
                rows = await query_by_pk_with_sk_prefix(
                    SONG_PK, artist_prefix(ak)
                )
            except Exception:  # noqa: BLE001 - um artista mudo não afunda a fila
                return []
        fora = []
        for r in rows:
            if r.get("verdict") != "famosa":
                continue
            # ⚠️ E A RÉGUA TEM DE SER A ATUAL. Sem esta linha um veredito de
            # régua anterior seria servido por sete dias, e uma régua nova não
            # chegaria a ninguém. Medido ao ligar a v3: 2.019 linhas em v2.
            if ainda_vale is not None and not ainda_vale(sobre_a_musica(r)):
                continue
            candidatos = _playable(r, alone=False)
            if candidatos:
                fora.append({"songKey": r["SK"], "candidates": candidatos})
        return fora[:por_artista]

    lotes = await asyncio.gather(*(_de_um(k) for k in chaves))
    fora = [linha for lote in lotes for linha in lote]
    log.info("song_store_famosas", artistas=len(chaves), musicas=len(fora))
    return fora


def _versao_da_regua() -> int:
    """A versão da régua que julga fama, lida de `fame` (L1).

    Importada DENTRO da função de propósito: a loja é L0 e não pode depender
    da régua no topo do módulo — `test_module_layering` reprova. O que sobe
    aqui é um inteiro, não uma decisão.
    """
    from hearqa_ai.home.discovery import fame

    return int(fame.VERSAO_DA_REGUA)


async def julga(
    key: SongKey,
    verdict: str | None,
    *,
    regua: int | None = None,
    nome_artista: str = "",
    nome_musica: str = "",
    cenas: int | None = None,
    listeners: int | None = None,
    playcount: int | None = None,
    rank_no_artista: int | None = None,
    carimba: bool = True,
) -> None:
    """Grava o que sabemos sobre a MÚSICA, na linha dela.

    ⚠️ `carimba=False` GRAVA OS NÚMEROS SEM DIZER QUE ALGUÉM RESPONDEU.
    `julgadaEm` e `regua` são o carimbo que `fame.ainda_vale` lê para decidir
    se a linha já foi perguntada; `cenas`/`listeners`/`playcount` são fatos
    MEDIDOS sobre a música e valem por si. Quando o juiz CAI, os fatos seguem
    verdadeiros e a pergunta continua em aberto — gravar o carimbo aí é o que
    transforma uma falha de rede em "não sei" permanente por sete dias.

    MEDIDO no índice vivo antes desta separação: **4.108 linhas (28%) em
    abstenção carimbada**, 305 delas com mais de 250 mil ouvintes — "Here Comes
    The Sun", "Born to Run", "I Will Survive". Como `_so_as_famosas` põe
    abstenção atrás de `famosa`, o cânone perdia a vaga para faixa menor que
    teve a sorte de receber veredito.

    ⚠️ NÃO CRIA LINHA. Um veredito sobre música que não temos é exatamente o
    trabalho jogado fora que a fusão eliminou — 2.130 linhas, medidas. Se a
    música não está no índice, não há o que julgar: a colheita a traz primeiro.

    Best-effort: perder esta escrita custa uma re-pergunta, nunca um pedido.
    """
    if not key:
        return
    nomes = {"#v": "verdict"}
    sets = ["#v = :v"]
    vals: dict[str, Any] = {":v": verdict}
    if carimba:
        nomes |= {"#j": "julgadaEm", "#r": "regua"}
        sets += ["#j = :j", "#r = :r"]
        # A régua é uma só; quem julga não precisa repeti-la a cada escrita.
        vals |= {
            ":j": int(time.time()),
            ":r": int(_versao_da_regua() if regua is None else regua),
        }
    # ⚠️ SÓ O QUE FOI MEDIDO. Ver `sobre_a_musica`: ausente nunca vira zero.
    #
    # ⚠️ `rank_no_artista` PODE SER 0, E ZERO É O HIT Nº1. O guard tem de ser
    # `is None` — `if not valor` descartaria justamente a música mais famosa de
    # cada artista. Pode ser -1 (`track_quality.MISSING_FROM_TABLE`), que
    # significa "o artista TEM tabela e esta faixa não está nela", um fato
    # diferente de "não sei" (ausente).
    for apelido, campo, valor in (
        ("#c", "cenas", cenas),
        ("#li", "listeners", listeners),
        ("#pc", "playcount", playcount),
        ("#ra", "rankNoArtista", rank_no_artista),
    ):
        if valor is None:
            continue
        nomes[apelido] = campo
        sets.append(f"{apelido} = :{apelido[1:]}")
        vals[f":{apelido[1:]}"] = int(valor)
    for apelido, campo, texto in (
        ("#na", "nomeArtista", nome_artista),
        ("#nm", "nomeMusica", nome_musica),
    ):
        if not texto:
            continue
        nomes[apelido] = campo
        sets.append(f"{apelido} = :{apelido[1:]}")
        vals[f":{apelido[1:]}"] = str(texto)[:200]
    try:
        await update_item(
            key.pk, key.sk,
            update_expression="SET " + ", ".join(sets),
            expression_attribute_names=nomes,
            expression_attribute_values=vals,
            # ⚠️ SÓ ATUALIZA O QUE EXISTE. Sem isto o `update_item` CRIA a
            # linha, e o índice passaria a ter músicas sem vídeo nenhum.
            condition_expression="attribute_exists(PK)",
        )
    except Exception as exc:  # noqa: BLE001 - julgar nunca quebra a leitura
        log.info("song_store_julga_falhou", key=key.sk[:70],
                 error=type(exc).__name__)


async def fatos_de(keys: list[SongKey]) -> dict[str, dict[str, Any]]:
    """`{sk: o que sabemos da música}` — UMA leitura, veredito e números.

    ⚠️ ESTA É A LEITURA QUE A SEPARAÇÃO IMPEDIA. Antes, saber "esta fila é
    famosa?" custava um BatchGet numa partição e "quanta gente ouve?" outro na
    mesma partição, além do BatchGet dos vídeos. Agora é um só.
    """
    wanted = [k for k in keys if k]
    if not wanted:
        return {}
    # ⚠️ PAGINA, NUNCA TRUNCA. `get_items` aceita 100 chaves por vez, e cortar
    # o resto faz as sobras parecerem "nunca julgadas" — indistinguível de um
    # banco frio. MEDIDO antes: um pool de 189 faixas devolvia 100 vereditos e
    # as outras 89 sumiam em silêncio.
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(wanted), _MAX_BATCH):
        pagina = wanted[i:i + _MAX_BATCH]
        try:
            rows = await get_items([(k.pk, k.sk) for k in pagina])
        except Exception as exc:  # noqa: BLE001 - uma página muda não afunda a fila
            log.warning("song_store_fatos_failed", error=str(exc))
            continue
        for k in pagina:
            linha = rows.get((k.pk, k.sk))
            if linha:
                out[k.sk] = sobre_a_musica(linha)
    log.info("song_store_fatos", asked=len(wanted), hit=len(out))
    return out


async def rejeitados_de(keys: list[SongKey]) -> set[str]:
    """Os videoIds que o juiz REPROVOU, para um lote de músicas.

    ⚠️ EXISTEM DOIS LIVROS DE VEREDITO E ELES NÃO SE FALAVAM. `station_pool`
    filtra o `notTheRecord` DA PRÓPRIA LINHA do pool; o índice guarda o dele em
    `HOME#SONG`. Uma faixa reprovada no índice continuava sendo servida pelas
    estações, porque o pool congela o envelope e nunca pergunta ao banco.

    MEDIDO nos 74 pools vivos: **430 de 3.241 envelopes (13,3%) já estavam
    reprovados no índice** — compilações de "100 MÚSICAS ROMÂNTICAS" em
    `anos 80 internacional`, Madonna duplicada em `anos 80`, e o
    "Martin Garrix - Animals" que abriu uma estação de `classic rock`.

    `sobre_a_musica` não serve aqui: ela projeta o que se sabe da MÚSICA
    (veredito de fama, audiência, nomes) e `notTheRecord` é sobre os VÍDEOS.
    """
    wanted = [k for k in keys if k]
    if not wanted:
        return set()
    # ⚠️ PAGINA, NUNCA TRUNCA — a mesma regra de `fatos_de`, pela mesma razão:
    # `get_items` aceita 100 por vez e os pools chegam a 115+, então cortar
    # faria as sobras parecerem "nunca reprovadas".
    fora: set[str] = set()
    for i in range(0, len(wanted), _MAX_BATCH):
        pagina = wanted[i:i + _MAX_BATCH]
        try:
            rows = await get_items([(k.pk, k.sk) for k in pagina])
        except Exception as exc:  # noqa: BLE001 - uma página muda não afunda a fila
            log.warning("song_store_rejeitados_failed", error=str(exc))
            continue
        for linha in rows.values():
            fora |= {str(v) for v in (linha.get(_JUDGED_FIELD) or [])}
    log.info("song_store_rejeitados", asked=len(wanted), rejeitados=len(fora))
    return fora


async def by_artist(artist_key: str, *, limit: int = 60) -> list[dict[str, Any]]:
    """Every banked song by one artist. ONE query, ZERO YouTube units.

    This is what makes catalogue-first radio possible: an artist station reads
    what is already resolved instead of paying 404 units to rebuild a pool.
    Returns `[{songKey, candidates}]` — the CALLER ranks, because music wants
    the original recording and karaoke wants one with words.
    """
    if not artist_key:
        return []
    try:
        rows = await query_by_pk_with_sk_prefix(SONG_PK, artist_prefix(artist_key))
    except Exception as exc:
        log.warning("song_store_by_artist_failed", artist=artist_key[:40], error=str(exc))
        return []
    # ⚠️ `alone=False`: ESTE CHAMADOR TEM OUTRAS LINHAS, por construção.
    #
    # `_playable` ressuscita uma linha inteiramente rejeitada quando ela é tudo
    # o que o chamador tem — certo para quem lê UMA chave, veneno aqui. Medido
    # ao vivo: `by_artist("classic rock")` devolvia UMA linha, cujo único
    # candidato o `recording_judge` já havia rejeitado
    # (`notTheRecord: ['2AJyPWwty2A']`), e `_artist_pick` a serviu como
    # VENCEDORA de quem clicou na estação — um anúncio de coletânea de 54s
    # tocando no lugar da primeira música.
    #
    # O próprio `_playable` já escrevia a regra: *"when the caller HAS OTHER
    # ROWS, that reasoning inverts — resurrecting a rejected row only puts junk
    # back into the competition"*. Faltava passar o argumento.
    out = [
        {"songKey": r["SK"], "candidates": c}
        for r in rows
        if (c := _playable(r, alone=False))
    ][:limit]
    log.info("song_store_by_artist", artist=artist_key[:40], songs=len(out))
    return out


async def iter_all() -> list[dict[str, Any]]:
    """Every song in the catalogue, as `{songKey, artistKey, candidates}`.

    The jukebox needs the whole banked corpus to build an idle playlist. It
    used to get there by reaching into `menu_store._PK` and
    `menu_store._MENU_VERSION` — private names, from another package, in four
    scripts as well — because the store exposed no way to enumerate itself.
    One of those callers hardcoded the prefix as a literal `"m1|"` and would
    have broken silently on any version change: a stale prefix returns zero
    rows, which is indistinguishable from an empty catalogue.

    So the enumeration is public, and the prefix is nobody's business but this
    module's.
    """
    try:
        rows = await query_by_pk_with_sk_prefix(SONG_PK, f"{SCHEMA_PREFIX}|")
    except Exception as exc:
        log.warning("song_store_iter_failed", error=str(exc)[:120])
        return []
    out = []
    for r in rows:
        candidates = [c for c in (r.get("candidates") or []) if c.get("videoId")]
        if not candidates:
            continue
        parts = str(r["SK"]).split("|")
        out.append({
            "songKey": r["SK"],
            "artistKey": parts[1] if len(parts) > 1 else "",
            "titleKey": parts[2] if len(parts) > 2 else "",
            "candidates": candidates,
        })
    return out


async def iter_para_reparo() -> list[dict[str, Any]]:
    """Cada linha como `{PK, SK, titleRaw, artistRaw, candidates}`.

    O REPARO PRECISA DOS TRÊS, e nenhum dos outros dois leitores os tem:
    `iter_all` projeta a chave DOBRADA e **descarta `titleRaw`**;
    `iter_raw_names` traz os crus e **descarta `candidates`**, que são a única
    fonte do nome verdadeiro.

    ⚠️ ISTO JÁ CUSTOU UMA VARREDURA VAZIA. `rechave.repara_o_cru` foi escrita
    sobre `iter_all` e devolveu `dobradas=0` em 17.022 linhas — não porque o
    defeito não existisse (3.163 linhas), mas porque o campo que ela lia não
    vinha na projeção. O docstring de `rechave._sk_de` já registrava a mesma
    armadilha, com o mesmo leitor.

    Separado em vez de alargar `iter_all`, cujos chamadores querem a forma
    dobrada — "a reader that silently gained two fields is how a consumer ends
    up depending on a projection nobody meant to promise".
    """
    try:
        rows = await query_by_pk_with_sk_prefix(SONG_PK, f"{SCHEMA_PREFIX}|")
    except Exception as exc:  # noqa: BLE001
        log.warning("song_store_iter_reparo_failed", error=str(exc)[:120])
        return []
    return [
        {
            "PK": r.get("PK") or SONG_PK,
            "SK": r["SK"],
            "artistRaw": str(r.get("artistRaw") or ""),
            "titleRaw": str(r.get("titleRaw") or ""),
            "candidates": r.get("candidates") or [],
        }
        for r in rows
    ]


async def iter_raw_names() -> list[dict[str, Any]]:
    """Every song as `{songKey, artistRaw, titleRaw}` — the names a PERSON reads.

    `iter_all` deliberately returns FOLDED keys (`artistKey`, `titleKey`) plus
    candidates, because the jukebox builds playlists and needs identity, not
    display. The attribution sweep needs the opposite: the raw channel title,
    to notice it names a company rather than a performer.

    Kept separate rather than widening `iter_all`, whose callers all want the
    folded shape — and a reader that silently gained two fields is how a
    consumer ends up depending on a projection nobody meant to promise.
    """
    try:
        rows = await query_by_pk_with_sk_prefix(SONG_PK, f"{SCHEMA_PREFIX}|")
    except Exception as exc:
        log.warning("song_store_iter_raw_failed", error=str(exc)[:120])
        return []
    return [
        {
            "songKey": r["SK"],
            "artistRaw": str(r.get("artistRaw") or ""),
            "titleRaw": str(r.get("titleRaw") or ""),
        }
        for r in rows
    ]


async def _judge_new(
    merged: list[dict[str, Any]],
    *,
    rejected: set[str],
    examined: set[str],
) -> tuple[set[str], set[str]]:
    """Extend the verdict sets to cover candidates nobody has judged yet.

    WHY THE INDEX NEEDS THIS AT ALL. `station_pool` has judged its tracks since
    it was written, but nothing ever judged what went INTO this store — so
    covers by other artists were banked as if they were the song, and then
    competed with the real recording on every read. Measured on the live index:
    250 rows (4.8%) were someone else's performance — 2Cellos 27, Glee Cast 46,
    karaoke channels, and enough of them to put "back in black" and "eye of the
    tiger" under the wrong artist.

    THE RULE IS NOT NEW AND IS NOT REDEFINED HERE. `recording_judge` already
    draws exactly the line this product wants: reject *"a cover by a DIFFERENT
    artist... a tribute re-performance... karaoke"*, keep *"the artist's own
    release, whatever it is labelled"*. That is what keeps Elvis singing My Way
    — technically a cover, but it is his own record — while dropping 2Cellos
    playing Back in Black. Restating the rule here would be a second place for
    it to drift.

    ONLY THE UNEXAMINED. A candidate already carrying a verdict is never
    re-sent, so a re-write of an unchanged row costs zero model calls.

    FAILS OPEN, like every other model call in this codebase, and like
    `station_pool._judge` in particular. An outage that rejected candidates
    would quietly hide real songs from every user of a cross-user index; one
    that accepts them costs a cover that a later write re-judges. Only what the
    model ANSWERED for is recorded as examined — otherwise a Groq 429 (measured
    there for a full hour) would mark junk permanently clean.
    """
    fresh = [c for c in merged if str(c.get("videoId")) not in examined]
    if not fresh:
        return rejected, examined

    try:
        verdicts, answered = await recording_judge.judge_titles(
            # CHANNEL SHOWN SEPARATELY — `label` measured nearly double the junk
            # caught that way, because a `- Topic` upload's bare title is
            # indistinguishable from anyone else's video of the same name.
            [recording_judge.label(str(c.get("title") or ""), str(c.get("artist") or ""))
             for c in fresh]
        )
    except Exception as exc:
        log.warning("song_store_judge_failed", error=str(exc))
        return rejected, examined

    if len(answered) < len(fresh):
        log.warning(
            "song_store_judge_incomplete", judged=len(answered), of=len(fresh)
        )
    new_rejects = {
        str(fresh[i]["videoId"]) for i in verdicts if 0 <= i < len(fresh)
    }
    new_examined = {
        str(fresh[i]["videoId"]) for i in answered if 0 <= i < len(fresh)
    }
    if new_rejects:
        log.info("song_store_judge_rejected", count=len(new_rejects))
    return rejected | new_rejects, examined | new_examined


async def upsert(
    key: SongKey,
    candidates: list[dict[str, Any]],
    *,
    artist_raw: str,
    title_raw: str,
) -> None:
    """Merge candidates into a song row. THE only write path.

    ATOMIC BY NECESSITY. Two apps write this row now, so the blind whole-row
    `put_item` both old stores used would mean whoever wrote last silently
    discarded the other's candidates — `shared/dynamodb.put_items` says exactly
    this: *"never use for multi-writer rows."*

    Read-modify-write guarded by `updatedAt`: if another writer landed between
    our read and our write, the condition fires and we retry once against the
    fresher row. One retry is enough — the contention here is two apps
    resolving the same song at the same moment, not a hot counter.

    `artistRaw`/`titleRaw` are stored verbatim so the row can be RE-KEYED if the
    rule ever changes again. That property is why this migration cost zero
    YouTube units, and it is worth preserving deliberately.

    Best-effort: a failed write costs a re-paid search later, never a request.
    """
    if not key or not candidates:
        return

    for attempt in (1, 2):
        now = int(time.time())
        try:
            row = await get_item(key.pk, key.sk)
        except Exception as exc:
            log.warning("song_store_upsert_read_failed", error=str(exc))
            return

        prior = (row or {}).get("candidates") or []
        prior_stamp = int((row or {}).get("updatedAt") or 0)
        merged = merge_candidates(prior, candidates, now=now)
        if not merged:
            return

        # READS THE RAW ROW, NOT `_playable`. The write must still SEE the
        # rejected candidates or the merge would re-add them on every pass and
        # the verdict would never stick — the same reason `station_pool.save`
        # reads `_raw` instead of `load`.
        rejected = {str(v) for v in ((row or {}).get(_JUDGED_FIELD) or [])}
        # A row written before these fields existed knows only its rejects;
        # treating those as the examined set keeps it correct — nothing is
        # wrongly re-judged, and the unknown rest gets judged now.
        examined = {str(v) for v in ((row or {}).get(_EXAMINED_FIELD) or [])} | rejected
        rejected, examined = await _judge_new(
            merged, rejected=rejected, examined=examined
        )
        live = {str(c.get("videoId")) for c in merged}

        try:
            result = await update_item(
                key.pk,
                key.sk,
                update_expression=(
                    "SET candidates = :c, artistRaw = :a, titleRaw = :t, "
                    f"{_JUDGED_FIELD} = :j, {_EXAMINED_FIELD} = :e, "
                    "updatedAt = :now"
                ),
                expression_attribute_values={
                    ":c": merged,
                    ":a": str(artist_raw or "")[:120],
                    ":t": str(title_raw or "")[:200],
                    # Scoped to what the row still HOLDS. A verdict about a
                    # candidate the cap has since evicted is dead weight that
                    # would grow without bound.
                    ":j": sorted(rejected & live),
                    ":e": sorted(examined & live),
                    ":now": now,
                    ":prev": prior_stamp,
                },
                # Fires when someone else wrote between our read and this write.
                condition_expression=(
                    "attribute_not_exists(updatedAt) OR updatedAt = :prev"
                ),
            )
        except Exception as exc:
            log.warning("song_store_write_failed", error=str(exc))
            return

        if result is not None:
            log.info(
                "song_store_upsert", key=key.sk[:70], candidates=len(merged)
            )
            return

        log.info("song_store_conflict", key=key.sk[:70], attempt=attempt)

    log.warning("song_store_conflict_gave_up", key=key.sk[:70])


async def forget_candidate(key: SongKey, video_id: str) -> bool:
    """Drop ONE dead video. The only invalidation there is.

    SURGICAL FOR BOTH APPS. Music's old `forget()` deleted the whole row, which
    was right when a row held one answer and is wrong now: one dead upload says
    nothing about the other seven, and dropping them would re-pay ~100 units to
    rediscover videos that were never broken.

    A video id does not expire on a clock — it stops working when the upload is
    deleted, made private or blocked, and a playback failure is the only honest
    signal that has happened.

    Returns whether anything was removed, so the caller can log an eviction
    truthfully rather than claim one that did not happen.
    """
    if not key or not video_id:
        return False

    now = int(time.time())
    try:
        row = await get_item(key.pk, key.sk)
    except Exception as exc:
        log.warning("song_store_evict_read_failed", error=str(exc))
        return False
    if not row:
        return False

    kept = [c for c in (row.get("candidates") or []) if c.get("videoId") != video_id]
    if len(kept) == len(row.get("candidates") or []):
        return False

    from hearqa_ai.shared.dynamodb import delete_item

    try:
        if kept:
            await update_item(
                key.pk,
                key.sk,
                update_expression="SET candidates = :c, updatedAt = :now",
                expression_attribute_values={":c": kept, ":now": now},
            )
        else:
            # The last candidate died — the row now says nothing.
            await delete_item(key.pk, key.sk)
    except Exception as exc:
        log.warning("song_store_evict_failed", error=str(exc))
        return False

    log.info(
        "song_store_evicted",
        key=key.sk[:70], video_id=video_id[:64], remaining=len(kept),
    )
    return True


# --- harvest claims -------------------------------------------------------
#
# A DIFFERENT KIND OF FACT, so a different partition. These shared the song
# partition before, which is why `lookup` and `tracks_by_artist` both carried
# `if row.get("videoId")` guards to skip a row shape they never wanted.

_HARVEST_POLICY = "p4"


async def claim_harvest(channel_id: str) -> bool:
    """Claim a channel for harvesting. False when someone already holds it.

    A latch, not a cache: two Lambda containers discovering the same channel
    must not both spend quota enumerating it.
    """
    if not channel_id:
        return False
    pk, sk = harvest_claim(channel_id, policy=_HARVEST_POLICY)
    try:
        result = await update_item(
            pk, sk,
            update_expression="SET harvestedAt = :now",
            expression_attribute_values={":now": int(time.time())},
            condition_expression="attribute_not_exists(harvestedAt)",
        )
    except Exception as exc:
        # FAIL OPEN. A conditional-write failure is the latch doing its job —
        # somebody else holds the claim — and `update_item` reports that by
        # returning None, not by raising. An EXCEPTION is a storage blip, and
        # failing closed there would silently halt index growth for as long as
        # DynamoDB was unhappy. One duplicated harvest costs ~2 units; a
        # stalled catalogue costs the feature.
        log.warning("harvest_claim_failed", channel=channel_id[:30], error=str(exc))
        return True
    return result is not None


async def release_harvest_claim(channel_id: str) -> None:
    """Give a channel back when the harvest found nothing worth keeping.

    Without this a channel that yielded nothing THIS time is retired forever —
    and these rows have no TTL. A channel posts real songs too, just not in the
    last 50 uploads.
    """
    if not channel_id:
        return
    pk, sk = harvest_claim(channel_id, policy=_HARVEST_POLICY)
    from hearqa_ai.shared.dynamodb import delete_item

    try:
        await delete_item(pk, sk)
    except Exception as exc:
        log.warning("harvest_release_failed", channel=channel_id[:30], error=str(exc))


async def remember_alias(alias_key: AliasKey, keys: list[SongKey]) -> None:
    """Point one phrasing at the SONGS that answer it. Pointers, never copies.

    Both old stores wrote the full payload under the alias as well as the song
    key, and the two drifted — that is where 97 of the 514 shared keys came to
    disagree. A pointer can be dangling, which is recoverable; it cannot be
    stale-wrong, which is not.

    A LIST, because a phrasing names an ASK and the answer spans artists.
    Measured: all 608 multi-candidate karaoke menus hold versions by more than
    one artist — "creep" is Radiohead AND Stone Temple Pilots AND Kelly
    Clarkson, and a room may want any of them. Pointing at only the top-ranked
    one turned that menu into two entries by a band called "A".

    Order is preserved: it is the order the ranker returned, which the caller
    may keep or re-rank.
    """
    if not alias_key:
        return
    wanted = [k for k in keys if k]
    if not wanted:
        return
    try:
        # MERGE, never replace — the same lost-update hazard the candidate
        # write guards against, one level up.
        #
        # Music resolves ONE song per search and karaoke resolves a whole menu.
        # A blind `SET` meant music's single answer overwrote karaoke's list:
        # measured live, the 8-song "creep" alias (Radiohead, Stone Temple
        # Pilots, Kelly Clarkson…) became 2 songs by a band called "A", because
        # music happened to write last.
        #
        # Existing order is preserved and new songs append, so the ranker that
        # produced the richer list keeps its ordering.
        existing = await resolve_alias(alias_key)
        merged: list[SongKey] = list(existing)
        seen = {(k.artist_key, k.title_key) for k in merged}
        for k in wanted:
            if (k.artist_key, k.title_key) not in seen:
                seen.add((k.artist_key, k.title_key))
                merged.append(k)
        merged = merged[:MAX_CANDIDATES]

        await update_item(
            alias_key.pk,
            alias_key.sk,
            update_expression="SET songs = :s, aliasedAt = :now",
            expression_attribute_values={
                ":s": [{"artistKey": k.artist_key, "titleKey": k.title_key}
                       for k in merged],
                ":now": int(time.time()),
            },
        )
    except Exception as exc:
        log.warning("song_alias_write_failed", error=str(exc))


async def resolve_alias(alias_key: AliasKey) -> list[SongKey]:
    """The songs a phrasing points at, in stored order. Empty on a miss."""
    if not alias_key:
        return []
    try:
        row = await get_item(alias_key.pk, alias_key.sk)
    except Exception as exc:
        log.warning("song_alias_read_failed", error=str(exc))
        return []
    if not row:
        return []
    return [
        SongKey(artist_key=str(s.get("artistKey") or ""),
                title_key=str(s["titleKey"]))
        for s in (row.get("songs") or [])
        if s.get("titleKey")
    ]


__all__ = [
    "MAX_CANDIDATES",
    "by_artist",
    "claim_harvest",
    "forget_candidate",
    "get",
    "get_many",
    "iter_all",
    "iter_para_reparo",
    "iter_raw_names",
    "lyrics_verdict",
    "merge_candidates",
    "release_harvest_claim",
    "remember_alias",
    "resolve_alias",
    "upsert",
]
