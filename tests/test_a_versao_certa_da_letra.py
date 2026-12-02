"""A letra tem de ser a DESTA gravação, não de outra do mesmo nome.

O RELATO, do fundador, sobre "The Outfield - Your Love (Official HD Video)":
*"a letra começou quando eu dei o play, mas o canto só começa bem depois. ou
seja, completamente nao sincronizado"*.

MEDIDO contra a API real. O LRCLIB tem **20 versões** desta música, e os
primeiros versos caem em três grupos:

    ~1s    7 versões          ~4s    6 versões          ~37s   5 versões

O vídeo tem 253s e uma introdução instrumental de **37 segundos**, então só o
terceiro grupo serve. Nós escolhíamos um de 1,84s — **35 segundos adiantado**.

⚠️ E A CAUSA NÃO ERA O RANKING, ERA O PORTÃO DE ARTISTA. O canal é
`TheOutfieldVEVO`, que normaliza para `theoutfieldvevo` — uma palavra só, sem
espaço. Por continência:

    "Outfield"      ESTÁ contido em "theoutfieldvevo"   -> casa   (a versão de 1,84s)
    "The Outfield"  NÃO está (tem espaço no meio)       -> recusa (as de 36,79s)

O passo estrito achava a errada, devolvia-a, e o passo relaxado — que escolhia
a certa — nunca corria. Medido: estrito → 1,84s, relaxado → 36,73s.

⚠️ O CONSENSO NÃO SALVA AQUI, e é por isso que ele não é a resposta.
`_onset_consensus` devolve `None`: com 7/6/5 versões em três grupos não há
maioria. É o caso multimodal que a pesquisa de 2026 registra como **sem
precedente publicado** — a mediana cairia no vale entre os grupos, num valor
que ninguém propôs.

O que separa os grupos é o CABIMENTO no vídeo: as de 37s terminam o último
verso a 246s num vídeo de 253s (6,7s de sobra), e todas as outras terminam
entre 204s e 213s — deixando 40 a 48 segundos mudos no fim.
"""

from __future__ import annotations

import pytest

from hearqa_ai.home.providers.lrclib import _artist_matches


class TestOCanalDeMarca:
    def test_O_CASO_RELATADO(self) -> None:
        """`TheOutfieldVEVO` tem de casar com a credit "The Outfield"."""
        assert _artist_matches("TheOutfieldVEVO", "The Outfield"), (
            "o canal não casa com o próprio artista — o portão aceita a versão "
            "errada (1,84s) e recusa a certa (36,79s), 35s de deriva"
        )

    @pytest.mark.parametrize(
        ("canal", "credito"),
        [
            ("TheOutfieldVEVO", "The Outfield"),
            ("TheOutfieldVEVO", "Outfield"),
            ("QueenOfficial", "Queen"),
            ("acdcVEVO", "AC/DC"),
            ("NirvanaVEVO", "Nirvana"),
            ("Ney Matogrosso - Topic", "Ney Matogrosso"),
        ],
    )
    def test_o_selo_do_canal_nao_esconde_o_artista(self, canal: str, credito: str) -> None:
        assert _artist_matches(canal, credito)


class TestAGuardaDaMusicaErrada:
    """⚠️ O QUE ESTE CONSERTO NÃO PODE AFROUXAR.

    O portão de artista existe porque `artist=Adele title=Thunderstruck`
    devolvia a letra de uma música portuguesa. Alargar a comparação aproxima
    perigosamente esse caso, e estas asserções são o que separa o conserto de
    uma regressão.
    """

    @pytest.mark.parametrize(
        ("canal", "credito"),
        [
            ("Adele", "Thunderstruck"),
            ("TheOutfieldVEVO", "Nirvana"),
            ("Sing King", "Adele"),
            ("Queen", "Nirvana"),
        ],
    )
    def test_artistas_diferentes_continuam_recusados(self, canal: str, credito: str) -> None:
        assert not _artist_matches(canal, credito)

    def test_UM_NOME_CURTO_NAO_CASA_COM_MEIO_CATALOGO(self) -> None:
        """⚠️ O PISO DE QUATRO CARACTERES. Sem ele, o ramo novo compara strings
        coladas por continência — e um canal de três letras casaria com
        qualquer credit que as contenha."""
        assert not _artist_matches("ABC Music", "ABCDEFG Orchestra")
        assert not _artist_matches("U2 Official", "U2 Tribute Band Brasil XYZ")
