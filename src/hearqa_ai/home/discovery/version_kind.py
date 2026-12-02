"""Que TIPO de upload um titulo do YouTube anuncia. Sem rede, sem quota.

POR QUE ISTO E UM MODULO SEPARADO
=================================
Vivia dentro de `search.py`, e passou a ter DOIS chamadores em camadas
diferentes: `search` (L1), que o usa para RANQUEAR, e `song_store` (L0), que o
usa para gravar o campo `version` de cada faixa. A catraca de camadas
(`test_module_layering`) barrou o import de L0 para L1 — corretamente.

A funcao nao depende de nada de L1: le uma string e devolve outra. Entao o
lugar certo dela e L0, onde os dois lados alcancam.

O QUE ELA NAO E
===============
Nao e um detector de clipe confiavel: medido sobre os 9.830 candidatos do
indice, 87% caem em `unknown` porque a maioria dos titulos nao usa convencao
nenhuma. Serve para RANQUEAR (um titulo que se anuncia como clipe oficial
provavelmente e) e nunca deve decidir a FORMA de uma moldura na tela — para
isso, ver `mountsVideoFrame` no app, que pergunta o que vai ser montado em vez
de ler um rotulo.
"""

from __future__ import annotations

import re

# NOT AN OPEN-ENDED KEYWORD LIST — these are the direct translations of the
# English markers already handled below, which is what keeps this a closed set.
# Measured over the 6,801 stored candidates: English-only matching found 318
# official videos (4.7%) and missed 211 (3.1%) that announce themselves just as
# plainly in Portuguese, Spanish, French, German, Korean or Japanese. The
# founder's own listening is in one of them.
_LYRIC_MARKERS = re.compile(r"lyric|letra\s+oficial|con\s+letra|legendad", re.I)
# A making-of, teaser or behind-the-scenes reel is NOT the music video, and
# "M/V MAKING" would otherwise match the `M/V` marker below. Measured: this is
# why the K-pop rows needed a guard rather than a bare pattern.
# `react` is here for the SAME reason as `making`: it names a kind of upload
# ABOUT the video rather than the video. Reactions are normally caught
# structurally (categoryId != 10 carries a 0.40 penalty, which needs no words in
# any language) — but that only fires on an ENRICHED row, and the real example
# that forced this had `categoryId: None`:
#
#   "Our First Time Reaction to: AC/DC - Back In Black (Official 4K Video)"
#
# It would otherwise be promoted to `official_video` by the qualifier rule below
# and SHOWN AS THE VIDEO. Measured over the 6,845 stored candidates, adding it
# reclassifies nothing that is currently correct: 0 titles matching
# react/reaction/reacting are classified as a real upload today.
_NOT_THE_CLIP = re.compile(
    r"\bmaking\b|behind the scenes|bastidores|\bteaser\b|\bpreview\b|\breact(s|ion|ing)?\b",
    re.I,
)
_OFFICIAL_AUDIO_MARKERS = re.compile(r"[áa]udio oficial|audio officiel", re.I)
_OFFICIAL_VIDEO_MARKERS = re.compile(
    r"clipe oficial|videoclipe oficial|v[ií]deo oficial|v[ií]deo musical oficial|"
    r"clip officiel|официальный клип|"
    # GERMAN COMPOUNDS THE EXACT PHRASE MISSES. Nena's own upload is titled
    # "NENA | 99 Luftballons [1983] [Offizielles HD Musikvideo]" — two things
    # defeat `offizielles video`: the qualifier ("HD") and the compound noun
    # ("Musikvideo"). Measured, that single miss is why the query "99
    # luftballons" served a radio-show clip instead of Nena. Same shape as the
    # English qualifier rule below: stem, one optional word, video-noun.
    r"offiziell\w*(\s+\w{2,12})?\s+(musik)?video|"
    r"공식\s*뮤직비디오|オフィシャル(ビデオ|ミュージックビデオ)|"
    r"\bofficial m/?v\b|\bm/v\b",
    re.I,
)

# "Official HD Video", "Official 4K Video", "Official Performance Video" — the
# same convention with a QUALIFIER wedged in, which the exact-phrase match above
# misses.
#
# THE CASE THAT FOUND IT: TotoVEVO titles its clip "Toto - Africa (Official HD
# Video)", so it classified as `unknown` (ladder 0.72) while an unofficial
# re-upload calling itself "(Official Video)" got the full 1.0 — the official
# channel losing to a copy of itself on a missing word.
#
# Bounded on purpose: ONE word, 2-12 characters, between "official" and "video".
# That admits HD/4K/8K/Performance/Dance/Animated and cannot run away into an
# open-ended keyword list. Measured over the 6,845 stored candidates: +8
# official videos, 0 losses, and the only false positive it introduced (a
# reaction video) is why `react` joined `_NOT_THE_CLIP` above — checked first,
# so it still resolves to `unknown`.
_OFFICIAL_VIDEO_QUALIFIED = re.compile(r"\bofficial\s+\w{2,12}\s+video\b", re.I)


def _classify_version(title: str) -> str:
    """Video-type from the SMALL closed set of universal YouTube title
    conventions (not an open-ended keyword list). Covers/live/remixes are NOT
    classified here — they're handled by entity-match + channel + duration."""
    blob = title.lower()
    if "official video" in blob or "official music video" in blob:
        return "official_video"
    # LYRIC IS CHECKED BEFORE VIDEO, in every language. "Lyric Video Oficial" is
    # a lyric video, and matching the video marker first would promote 27 of
    # them to official_video — a still image sold as a clip.
    if "lyric" in blob or _LYRIC_MARKERS.search(title):
        return "lyric_video"
    if _NOT_THE_CLIP.search(title):
        return "unknown"
    if _OFFICIAL_VIDEO_MARKERS.search(title) or _OFFICIAL_VIDEO_QUALIFIED.search(title):
        return "official_video"
    # 17 rows say this in Portuguese/Spanish. Only a rank nudge (0.85 vs the
    # 0.72 for unknown) — both are static audio, so nothing visible changes —
    # but it costs one pattern in a set that is already here.
    if "official audio" in blob or _OFFICIAL_AUDIO_MARKERS.search(title):
        return "official_audio"
    if "audio" in blob:
        return "audio_only"
    return "unknown"

__all__ = ["_classify_version"]
