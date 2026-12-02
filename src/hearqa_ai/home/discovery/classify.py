"""Is this upload a SONG, or a tour vlog the channel also published?

WHY A MODEL AND NOT A RULE
==========================
An artist's official channel is not their catalogue. Measured on real harvests,
~26% of what survived every structural gate was tour vlogs, documentary
trailers, festival recaps and social clips — "BURNING AMBITION | Official
Trailer", "EddFest guitars", "Bruce arrives at Sweden Rock".

They pass every deterministic gate there is: categoryId 10, 2-4 minutes,
correctly attributed to the artist. Duration cannot separate them either — a
92s vlog against a 65s song, measured. The distinction is **semantic**, which
is exactly what a rule cannot express and a model can.

WHY IT CANNOT BE TRUSTED ALONE
==============================
The index has no TTL, so the two errors are wildly asymmetric:

  * a surviving vlog  — one junk row, evictable, mildly annoying
  * a removed song    — the artist's track is MISSING, and the next search
                        re-pays 100 YouTube units to rediscover it

Measured on the calibration set, the model alone removed **3 real Marília
Mendonça songs**, including a lyric video and a clipe oficial. Its weakness is
non-Anglophone titles — precisely the catalogue this product exists to reach.

That asymmetry is handled in the PROMPT — it is told that a release-marked
upload is a song in any language, and that removing a real song is far worse
than keeping a non-song. A regex veto used to do this job and was deleted; see
the note below the constants for what it was worth when measured.

MEASURED, WITH HOLDOUT DISCIPLINE
=================================
250 real titles from 5 channels (EN rock/metal/pop, BR sertanejo), split by
CHANNEL so no channel's title conventions leak between sets.

    calibration (3 channels, 150)  model alone: 1 song killed (6.7%)
    HOLDOUT     (2 channels, 100)  model+veto:  0 songs killed (0.0%)
                                   75 of 83 junk removed
                                   16 model mistakes caught by the veto

The holdout spans both languages (Metallica, Zé Neto e Cristiano) and was never
used to tune the prompt or the marker list.

COST
====
ONE batched call per channel — 50 titles in a single prompt, ~1.3s — not one
call per title. Nova Micro, ~$0.000024 per call. Harvest already awaits network
work, so this adds one round-trip to a path that does several.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_TIMEOUT_SECONDS = 8.0

# Titles per prompt. 50 matches one `playlistItems` page, so a harvest issues
# exactly one classification call per page it already fetched.
_MAX_BATCH = 50

# WHY THERE IS NO REGEX VETO HERE ANY MORE
#
# There was one: a `_RELEASE_MARKER_RX` that force-kept any title carrying an
# explicit release marker ("(Official Video)", "(Clipe Oficial)"), on the
# grounds that the model could not be trusted to spare them. That was true when
# the tier-1 model was Nova Micro — it deleted three real Marília Mendonça
# songs on the calibration set.
#
# Re-measured on 2026-08-07 against llama-3.3-70b:
#
#     300 veto-protected titles from the live catalogue -> 0 wrongly deleted
#     the documented Portuguese failure set, 3 runs      -> 0 wrongly deleted,
#                                                           0 junk missed
#
# It never fired usefully, and it was quietly WRONG in two of the eight locales
# this product ships: "(Clip Officiel)" and "米津玄師 - Lemon（MV）" went
# unprotected, because the pattern was anchored on ASCII brackets and could not
# see a Japanese title at all. A safety net with holes in the shape of two
# markets is worse than none, because it invites trust it has not earned.
#
# The asymmetry that made a veto attractive is real and still holds — a wrongly
# REMOVED song is gone from an index with no TTL, while a surviving junk row is
# merely annoying — so the protection stayed, but moved into the PROMPT, where
# it generalises across languages instead of accumulating vocabulary. If a
# future model regresses, fix the prompt or change the model; do not
# reintroduce a word list.

_PROMPT = (
    "You are given numbered YouTube upload titles.\n"
    "Return the indexes of uploads that are NOT a single song recording.\n"
    "NOT songs: tour vlogs, trailers, interviews, behind-the-scenes, "
    "announcements, festival recaps, gear talk, social posts.\n"
    # ⚠️ A CATEGORIA QUE FALTAVA, e ela nao e um detalhe do prompt: este texto
    # nasceu para a COLHEITA, onde todo título vem do canal de UM artista e o
    # teto de duração já tinha tirado a compilação. A ESTAÇÃO pergunta o mesmo
    # a resultados de BUSCA, e buscar a frase do pedido no YouTube devolve
    # exatamente isto — sem nada estrutural que as veja: duração normal, não
    # são livestream, canais de nome comum.
    #
    # MEDIDO em `hits de 2010`, a fila inteira era disso:
    #
    #     Top 100 Songs From 2010 To 2020            610s
    #     DECADE OF POP • 100 Song Mashup            180s
    #     Guess The Popular Song from 2010 to 2020   472s   (um QUIZ)
    #
    # Descrito como REGRA — "uma faixa, não muitas" — e não como lista de
    # palavras, pela mesma razão que a linha de release abaixo: vale em
    # qualquer idioma, e é o que este arquivo já registra como a única forma
    # que não fica cega em dois dos oito mercados.
    "ALSO NOT songs — anything that is MANY songs in one upload, or is about "
    "songs rather than being one: mixes, megamixes, mashups, compilations, "
    "'top N' or countdown videos, full-album uploads, quizzes and challenge "
    "videos, non-stop or continuous playlists, DJ sets. A real track is ONE "
    "recording; if the upload presents a collection, a ranking or a game, it "
    "is not a song, in ANY language.\n"
    "ARE songs: studio tracks, remasters, lyric videos, official videos, live "
    "performances.\n"
    # This line replaces the deleted regex veto. Stated as a RULE rather than a
    # vocabulary list, so it holds in every language the catalogue reaches —
    # "(Clipe Oficial)", "(Clip Officiel)", "（MV）" — instead of only the ones
    # somebody remembered to type.
    "A title marked as a release — official video, clipe, MV, lyric video, "
    "audio, remaster, in ANY language or script — is a song. Keep it.\n"
    "When unsure, do NOT list the index. Removing a real song is far worse "
    "than leaving a non-song in.\n"
    "Return indexes only."
)


class _Verdict(BaseModel):
    non_songs: list[int] = Field(default_factory=list)


def _agent():
    """The shared tier-1 factory decides the provider and caches the agent.

    Was a private `lru_cache`d builder pinned to Bedrock. Centralised so an
    outage at one vendor is a config change rather than an incident — see
    `shared/agents.py` for why the switch is explicit and never automatic.
    """
    from hearqa_ai.shared.agents import tier1_agent

    return tier1_agent(system_prompt=_PROMPT, output_type=_Verdict)


async def non_song_indexes(titles: list[str]) -> set[int]:
    """Indexes of `titles` that are not songs. Empty set on ANY failure.

    Failing open is the only safe direction: a timeout that removed tracks
    would silently shrink the catalogue, while a timeout that keeps them costs
    a few junk rows the existing gates already tolerate.
    """
    if not titles:
        return set()

    shown = titles[:_MAX_BATCH]
    listing = "\n".join(f"{i}. {(t or '')[:120]}" for i, t in enumerate(shown))

    try:
        result = await asyncio.wait_for(
            _agent().run(listing), timeout=_TIMEOUT_SECONDS
        )
        flagged = {int(i) for i in result.output.non_songs}
    except Exception as exc:
        # WARNING, not info: an unreachable model and "nothing to flag" both
        # return an empty set here, and that ambiguity hid a day-long Bedrock
        # outage. `note_unavailable` is the one signal that tells them apart.
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("classify", exc)
        log.info("classify_unavailable", count=len(shown), error=str(exc))
        return set()

    out = {i for i in flagged if 0 <= i < len(shown)}
    if out:
        log.info("classify_non_songs", flagged=len(out), total=len(shown))
    return out
