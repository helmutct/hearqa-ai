"""How good is this track, as a number — the signals both apps share.

WHY THIS EXISTS
===============
`party/singalong.py` answers "would a room SING this", and its score is built
from menu position, guest-typed demand and fame. Two of those three are not
karaoke-specific at all:

  * MENU POSITION is structural and language-free. Position 0 is the ranked
    winner of a search somebody paid 101 YouTube units for; the deeper entries
    are that search's REJECTED alternatives. Measured on the live index,
    singability falls 90% -> 28% from position 0 to 7.
  * FAME is an artist's own top-tracks rank from Last.fm.

Only DEMAND is karaoke-only: it reads a `q|` alias row, written when a party
guest types a title. Music has no such rows, so `demand_score` stays in
`singalong.py` and is not re-exported here.

`shared/sequencing.py` and `shared/recording_judge.py` are the precedent — a
primitive both apps call, in one place, so the two cannot drift. This codebase
has already paid for the alternative: three channel-branding regexes and two
`_fold`s that disagreed on 28% of the index.

THE WEIGHTS ARE RENORMALISED, NOT COPIED
========================================
Karaoke uses position 0.4 / demand 0.3 / fame 0.3. Dropping demand without
rebalancing would silently cap every music score at 0.7 and squash the top
band, so music splits demand's share between the two signals it does have.
That is a re-derivation from the same principle — "a song the ranker put first,
that the artist is known for, should outrank one that is neither" — not a new
tuning surface.

A NOTE ON WHAT THE KARAOKE SCORE ACTUALLY IS TODAY
==================================================
Worth recording, because it changes what "reuse the karaoke logic" can mean:
in `jukebox.py` both call sites pass `guest_typed=False` and `rank=None`
(`:382,387` and `:505,506`), so demand and fame are CONSTANT there and the
score reduces to `0.4 * position + 0.15`. The pipeline SHAPE — score, band,
interleave, judge, rotate — is the valuable part and is what music reuses.
Music is the first caller to give `fame` a real input, since
`_pool_from_catalogue` already fetches `artist_top_tracks`.
"""

from __future__ import annotations

from math import log1p

import random

# Music's split of karaoke's three weights across the two signals it has.
# Position stays dominant: it is evidence from a ranker that already did the
# work, while fame is a hint from a service that abstains on much of the
# world's catalogue.
#
# REBALANCED once fame became available on GENRE stations too. The reasoning
# above — "fame is a hint from a service that abstains on much of the world's
# catalogue" — was written when only an ANCHOR artist had a fame table, and it
# is now measurably false: across real 80s / samba / sertanejo / rock batches,
# 39 of 40 artists (97%) have one.
#
# With position dominant, the 80s rail still served deep cuts a listener
# complained about — Bonnie Tyler's "Lost In France" (rank 7) and Michael
# Jackson's "Earth Song" (unranked) — because a ranker's ordering outweighed
# the artist's own listening figures. Measured over a 12-track batch:
#
#     position .6 / fame .4   mean fame rank 9.0, 3 unranked tracks
#     position .4 / fame .6   mean fame rank 7.8, 1 unranked track
#     position .35 / fame .65 mean fame rank 9.2, 3 unranked  <- worse
#
# So .4/.6 is an optimum rather than "more fame is always better", and it costs
# nothing elsewhere: samba, sertanejo and rock all still return a full batch of
# distinct artists. An artist Last.fm does not index still scores NEUTRAL, so
# raising this weight cannot bury a long-tail catalogue.
_POSITION_WEIGHT = 0.4
_FAME_WEIGHT = 0.6

# What the model's verdict costs a track.
#
# IT MUST EXCEED `_POSITION_WEIGHT`, and that is an invariant rather than a
# tuning choice: otherwise a countdown video that the ranker happened to put
# first outscores a real recording the ranker put fourth, and the model's
# verdict is worth less than one place in the search results.
#
# Measured, on the first version of this: with position 0.6 and penalty 0.5,
# "Top 10 Famous Songs by Queen" (flagged, position 0) scored 0.30 and tied
# with "Queen - We Will Rock You" (a real recording, position 3) at 0.20 — the
# two landed in the SAME band, so the shuffle picked between them at random and
# the countdown video led the station roughly half the time. The test caught it
# only as a 40%-flaky failure.
#
# Karaoke has the same relationship for the same reason (position 0.4, penalty
# 0.5). Still bounded well below 1.0, because the score RANKS and never
# deletes: on a thin catalogue the only upload of a song may be a reupload.
_NOT_THE_RECORD_PENALTY = 0.7

# Bands, not a strict sort. A strict sort plays the same highest-scoring tracks
# every visit, which is the loop this exists to avoid; shuffling WITHIN a band
# keeps quality high and the order fresh. Coarse on purpose — a finer split
# would be fitting to today's score distribution, and a band edge is not a
# threshold anything is rejected by. Every track still plays, just later.
_BANDS = 5


def position_score(index: int, pool_size: int) -> float:
    """1.0 for the ranked winner, decaying with depth.

    Normalised by pool size so a two-candidate list and a twenty-five-candidate
    one are comparable.
    """
    if pool_size <= 1:
        return 1.0
    return max(0.0, 1.0 - (index / (pool_size - 1)))


#: The artist HAS a top-tracks table and this song is not in it — a deep cut,
#: which is evidence rather than the absence of it. Distinct from `None`, which
#: means Last.fm knows nothing about the artist at all.
MISSING_FROM_TABLE = -1

#: Quantos ranks a fama leva para decair de 1.0 ate o piso.
#:
#: ERA 25, CALIBRADO PARA UMA TABELA DE 20 NOMES — e a tabela passou a ter 200.
#: Medido, o efeito era saturacao: do rank 25 em diante TODA faixa pontuava
#: 0.160, o mesmo valor para o hit numero 25 e para o numero 199.
#:
#:     rank   0 -> 1.000  banda 4        rank  50 -> 0.160  banda 0
#:     rank   5 -> 0.800  banda 4        rank 199 -> 0.160  banda 0
#:
#: Nos pools vivos isso prendia **63% das faixas** (219 de 346) numa banda so, e
#: as bandas do meio quase nao existiam: 6 faixas na banda 1, 13 na 2, 17 na 3,
#: contra 226 na banda 0.
#:
#: ⚠️ E O CUSTO ERA A RANDOMICIDADE, que e uma assercao do plano. `band_of`
#: existe para criar EMPATES — "a qualidade decide QUAL banda, o acaso decide
#: dentro dela". Com a cauda toda na banda 0, as 20 vagas da fila cabiam nas
#: bandas altas e o acaso nunca agia: medido em `samba`, dois cliques do MESMO
#: ouvinte davam a fila IDENTICA (0% de diferenca, contra os >70% do plano).
#:
#: ⚠️ E AS FAIXAS PRESAS NAO ERAM LIXO: zero delas sem tabela. Sao hits reais em
#: posicao mais baixa — `Gonzaguinha / O Que E O Que E` (rank 192),
#: `Simone / To Voltando` (55), `Marcelo D2 / Desabafo` (88).
#:
#: 200 e a profundidade que `TOP_TRACKS_FETCH_LIMIT` realmente busca. Amarrar os
#: dois numeros e o que impede a proxima defasagem silenciosa — foi assim que o
#: teto de fama tambem ficou para tras quando `_MAX_POOL` mudou.
_FAME_SPAN = 200.0  # a tabela inteira

#: Quantos ranks contam como "o topo" para `top_tier`.
#:
#: SEPARADO DE `_FAME_SPAN` de proposito. Os dois numeros vinham amarrados
#: (`margin = _TOP_TIER_RANKS / _FAME_SPAN`) e o comentario antigo avisava que
#: mexer num mexia no outro — "a deriva que este modulo existe para prevenir".
#: Alargar o span de 25 para 200 teria estreitado a margem de 0,24 para 0,03,
#: mudando em silencio quantas faixas contam como topo.
#:


#: The worst a KNOWN rank may score, just above `MISSING`'s 0.15. A cached
#: table is deeper than `_FAME_SPAN`, so without this a rank-26 track scored
#: 0.0 and lost to a track nobody ranked at all.
_RANKED_FLOOR = 0.16


def fame_score(rank: int | None) -> float:
    """Where this song sits among the artist's OWN top tracks.

    WITHIN ONE ARTIST, never across artists. That distinction is the whole
    safety argument: it puts "Infiel" top for Marília Mendonça (12 global
    listeners) exactly as it puts "Creep" top for Radiohead. Comparing artists
    by fame is what `lastfm.py` records testing and rejecting three times,
    because it deletes non-Anglophone music.

    `None` means Last.fm has no ranking for this artist, and it scores NEUTRAL,
    not zero. Penalising the unknown would freeze the catalogue against every
    artist who is not already famous — and Last.fm abstains hardest on exactly
    the catalogue this product exists to reach.

    TWO DIFFERENT UNKNOWNS, and collapsing them is what let "Earth Song"
    survive on an 80s station:

      `None`      no table for this artist — a genuine ABSTENTION. Neutral,
                  per the argument above.
      `MISSING`   the artist HAS a table and this track is not in it. That is
                  evidence, not silence: the song is a deep cut. Measured, the
                  two used to score identically, so "no data" (0.50) outranked
                  a genuinely known rank-8 track late in the pool (0.45) — and
                  an unranked Michael Jackson B-side beat Billie Jean.

    `MISSING` scores below every ranked track and above nothing else, so a deep
    cut sinks without ever being deleted.

    THAT LAST SENTENCE IS AN INVARIANT, and it silently broke once: the decay
    slope was calibrated when a cached table held 20 names, so a rank past
    `_FAME_SPAN` scored 0.0 — BELOW `MISSING`. Measured on C418, whose only two
    banked tracks Last.fm ranks are 25 and 26: both scored 0.0 while every
    unranked track scored 0.15, so being KNOWN made a track rank worse than
    being unknown. Ranked tracks are now floored just above `MISSING`, which
    keeps the ordering the docstring promises no matter how deep the table goes.
    """
    if rank is None:
        return 0.5
    if rank == MISSING_FROM_TABLE:
        return 0.15
    if rank <= 0:
        return 1.0
    # DECAIMENTO LOGARITMICO, e a linearidade era o defeito.
    #
    # A reta gastava toda a escala nos primeiros `_FAME_SPAN` ranks e saturava
    # depois: com span 25 numa tabela de 200, o hit numero 25 e o numero 199
    # pontuavam IDENTICO (0.160). Medido nos pools vivos, isso prendia 63% das
    # faixas (219 de 346) numa banda so, e as bandas do meio quase nao existiam
    # — 6 faixas na banda 1, 13 na 2, 17 na 3, contra 226 na banda 0.
    #
    # ⚠️ E O CUSTO ERA A RANDOMICIDADE, uma assercao do plano. `band_of` existe
    # para criar EMPATES ("a qualidade decide QUAL banda, o acaso decide dentro
    # dela"); com a cauda toda na banda 0, as 20 vagas cabiam nas bandas altas e
    # o acaso nunca agia. Medido em `samba`: dois cliques do MESMO ouvinte davam
    # a fila IDENTICA — 0% de diferenca contra os >70% que o plano pede.
    #
    # ⚠️ ALARGAR O SPAN MANTENDO A RETA NAO SERVE, e foi medido: com span 200 a
    # abstencao (0.5) passaria a empatar no rank 100, acima da MEDIANA REAL dos
    # pools (rank 56) — um artista desconhecido venceria mais da metade das
    # faixas conhecidas, e quatro testes de invariante ficaram vermelhos.
    #
    # O log resolve as duas coisas porque e a forma da propria fama: a distancia
    # entre o 1o e o 10o hit de um artista importa muito mais que entre o 100o e
    # o 190o. Medido:
    #
    #     rank    reta(25)   log(200)
    #        1      0.960      0.869
    #       12      0.520      0.516     <- a abstencao empata aqui, como antes
    #       24      0.160      0.393
    #      100      0.160      0.160
    #
    # As cinco bandas voltam a existir: 0-1, 2-7, 8-23, 24-68, 69-199.
    return max(_RANKED_FLOOR, 1.0 - log1p(rank) / log1p(_FAME_SPAN))


#: A audiência em que uma música já é reconhecida por todo mundo. Acima disto
#: a diferença entre 3 e 30 milhões não muda a fila — as duas são hits.
#: Quanto vale uma música que ninguém mediu — nem prêmio nem castigo.
_NEUTRO = 0.5

_AUDIENCIA_CHEIA = 1_000_000

#: Onde a curva fica NEUTRA. Uma música sem medida e uma com esta audiência
#: pontuam igual, e nenhuma das duas é punida.
_AUDIENCIA_NEUTRA = 50_000


def fama_da_musica(ouvintes: int | None) -> float:
    """Quão reconhecida é ESTA MÚSICA. `[0, 1]`, e `None` é NEUTRO.

    ⚠️ A MEDIDA É DA MÚSICA, e comparável entre intérpretes — que é
    exatamente o que a posição no catálogo de alguém não é. O maior sucesso de
    um desconhecido e o de Queen ocupam a mesma posição no catálogo de cada
    um; os ouvintes deles não.

    ⚠️ SEM MEDIDA É NEUTRO, NUNCA ZERO. O provedor se cala mais justamente na
    música que este produto existe para alcançar — enka, qawwali, fado — e
    punir o silêncio congelaria o catálogo contra ela. É a mesma disciplina de
    abstenção que a régua de fama usa.

    ⚠️ E A CURVA É LOGARÍTMICA porque a audiência é. Medido no índice: a
    mediana das famosas é 563.766 e a das fundas 107.684 — cinco vezes, não
    cinquenta. Uma escala linear faria um hit de 3 milhões esmagar um hit
    regional de 200 mil, que é o filtro de idioma disfarçado que este projeto
    já rejeitou duas vezes.

    ⚠️ MAS ZERO MEDIDO NÃO É "SEM MEDIDA", e colapsar os dois era o defeito.
    O guard dizia `ouvintes is None or ouvintes <= 0`, então uma faixa que o
    provedor respondeu ZERO pontuava 0.5 — melhor que uma com 235 ouvintes
    (0.0) e igual a "nunca perguntei". São fatos opostos: um é silêncio da
    fonte, o outro é a fonte dizendo que ninguém ouve. Mesma forma que este
    projeto registra em `one-return-value-two-facts`.

    MEDIDO nos pools vivos: 226 faixas com audiência exatamente zero, e 8 das
    40 primeiras vagas das filas servidas. `forró` abria com uma faixa de 0
    ouvintes, `pagode` também, `bossa nova` na quarta posição.

    ⚠️ E ISTO NÃO É UM PISO DE AUDIÊNCIA — o que o projeto rejeitou três vezes
    era um piso de FAMA (100k, 250k) que apaga Amália (30.239) e Nusrat
    (29.620). Aqui só o zero desce, e ele é minoria em toda cena medida:
    `frevo` mantém 16 de 41, `enka` 25 de 57, `qawwali` 16 de 37, `chorinho`
    11 de 14. Quem o provedor não cataloga (`None`) continua NEUTRO.
    """
    if ouvintes is None:
        return _NEUTRO
    if ouvintes <= 0:
        return 0.0
    import math

    if ouvintes >= _AUDIENCIA_CHEIA:
        return 1.0
    # log(ouvintes) mapeado para [0,1] entre "neutro" e "audiência cheia",
    # com a metade de baixo comprimida para não zerar ninguém.
    lo, hi = math.log(1_000), math.log(_AUDIENCIA_CHEIA)
    x = (math.log(max(ouvintes, 1_000)) - lo) / (hi - lo)
    return max(0.0, min(1.0, x))


def combine(*, position: float, fame: float, is_the_record: bool = True) -> float:
    """One number in [0, 1]. Higher means a better track to play."""
    base = _POSITION_WEIGHT * position + _FAME_WEIGHT * fame
    if not is_the_record:
        base -= _NOT_THE_RECORD_PENALTY
    return max(0.0, min(1.0, base))


def band_of(score: float) -> int:
    """Which quality band a score falls in. `0.._BANDS - 1`, higher is better.

    PUBLIC because a caller that needs the BAND rather than the score is
    answering a real and different question, and `party/jukebox.py` proved it:
    its artist rotation must see quality, but feeding it the raw score picks
    the same winner every single time. Fame rank gives every song a distinct
    value (0.700, 0.688, 0.676…), so a sort on it is total — and a jukebox with
    an identical opener every night is the loop that feature exists to avoid.

    Collapsing to the band restores the ties a shuffle needs: quality decides
    WHICH band, chance decides within it. That caller had its own `_band`
    doing this, which is how it also missed the clamp below.
    """
    clamped = max(0.0, min(1.0, score))
    # `min(..., _BANDS - 1)` so a perfect 1.0 shares the top band instead of
    # getting one to itself: `int(1.0 * 5)` is 5 while `int(0.95 * 5)` is 4,
    # which would make an exactly-perfect score always play first and turn the
    # top band into a strict sort of one.
    return min(int(clamped * _BANDS), _BANDS - 1)


def banded[T](
    items: list[T],
    *,
    score_of,
    rng: random.Random | None = None,
) -> list[T]:
    """Highest-scoring band first, shuffled within each band.

    The same shape as `jukebox._band`: quality decides the band, chance decides
    the order inside it. Two visits to one station return the same good tracks
    in a different order rather than an identical list.

    `rng` is passed in so a caller can make a batch reproducible; omitted, the
    order is fresh on every call.
    """
    shuffler = rng or random.Random()
    bands: dict[int, list[T]] = {}
    for item in items:
        bands.setdefault(band_of(score_of(item)), []).append(item)
    for bucket in bands.values():
        shuffler.shuffle(bucket)
    return [item for band in sorted(bands, reverse=True) for item in bands[band]]


#: How many rank steps below the pool's best still count as "the top tier".
#: Six, so an artist's top seven are interchangeable for the purpose of
#: choosing what to play — nobody asking for Queen minds hearing their 7th-most
#: played instead of their 2nd.
_TOP_TIER_RANKS = 6

#: DERIVADA DA CURVA, e nao um numero fixo — foi assim que ela ficou para tras.
#:
#: A margem antiga era `6 / _FAME_SPAN`, o que so vale enquanto o decaimento e
#: uma RETA. Com o log, `6/25` deixava passar apenas o rank 0: o teste
#: `test_the_margin_is_six_rank_steps_whatever_the_slope` — cujo nome ja avisa —
#: pegou isso.
#:
#: Calculada da mesma curva que pontua, ela continua significando "os seis
#: primeiros hits do artista" qualquer que seja a forma do decaimento.
_TOP_TIER_MARGIN = log1p(_TOP_TIER_RANKS) / log1p(_FAME_SPAN)

#: Widen to at least this many before giving up, so an artist Last.fm barely
#: indexes still varies.
#:
#: ONE, not five, and that is a product decision rather than a tuning choice.
#: A top-up only fires when the margin admits fewer tracks than this, which
#: means the artist has almost nothing Last.fm ranks — so every track it reaches
#: for is a deep cut. Measured at five: asking for "metallica" served
#: *Devil Dance ("Devil's Dance" Take 11 - July 31st, 1995)*, a studio outtake,
#: because Metallica had four ranked tracks banked and the fifth slot had to
#: come from somewhere.
#:
#: The requirement is "vary, but ALWAYS be correct". Where those conflict,
#: correctness wins: a listener who hears the same four Metallica hits rotate
#: is served; one who gets take 11 of a rehearsal is not. Widening the tier to
#: manufacture variety is buying the wrong half of the requirement.
_MIN_TIER = 1


def top_tier[T](
    items: list[T],
    *,
    score_of,
    min_pool: int = _MIN_TIER,
    margin: float = _TOP_TIER_MARGIN,
) -> list[T]:
    """The tracks good enough to be interchangeable, RELATIVE to this pool.

    WHY NOT `banded`. That function cuts at fixed absolute widths, which is
    right for `radio`'s cross-artist pool and wrong here. `fame_score` promises
    "within one artist, never across artists", and against a fixed cut the top
    band becomes *by definition* "ranked 0-5 in this artist's own table" — a
    structural ceiling of six, not a distribution. Measured on the live index:
    Queen had 8 banked hits (ranks 0,5,6,8,10,11,12,13) and a top band of TWO,
    because rank 6 scores 0.76 and 0.76 falls one hundredth below the 0.80 cut.
    Widening the bands cannot fix that; it only moves which artist it hurts.

    A RELATIVE MARGIN handles both shapes with one rule, which is the reason to
    prefer it over a shape detector:

      Last.fm barely indexes the artist — nearly every track scores `None`
      (0.50), so the best is 0.50 and everything ties into one wide pool.
      Variety already worked here and keeps working.

      Last.fm partly indexes the artist — the best is a real rank, the margin
      admits the next few ranks, and `MISSING` deep cuts sit 0.35 below any
      `None` and further below any rank. They cannot be reached while ranked
      tracks remain, because 0.35 exceeds this margin BY CONSTRUCTION. That
      inequality is assertable, which makes it a stronger guarantee than two
      band edges happening to fall between the two unknowns — a distinction
      this codebase has already collapsed twice.

    NOT weighted-random-by-score, which has no floor: measured on Judas Priest
    (11 ranked, 29 deep cuts), proportional sampling would serve a rehearsal
    take about a third of the time. "Never a rehearsal take when hits exist" is
    a hard requirement, so it needs a hard cut.

    `min_pool` tops up with the next-best when the margin admits too few. It
    reaches past the ranked tracks only for an artist who has fewer than
    `min_pool` ranked at all — at which point a deep cut is the only remaining
    answer, and answering is the requirement. Degrades to the whole pool rather
    than to empty, so two banked tracks always answer.
    """
    if not items:
        return []
    scored = [(item, score_of(item)) for item in items]
    best = max(score for _, score in scored)
    keep = [item for item, score in scored if score >= best - margin]
    if len(keep) >= min_pool:
        return keep
    # Stable: equal scores keep the caller's order rather than an arbitrary one.
    ranked = sorted(range(len(scored)), key=lambda i: (-scored[i][1], i))
    return [scored[i][0] for i in ranked[:min_pool]]


__all__ = ["band_of", "banded", "combine", "fame_score", "position_score", "top_tier"]
