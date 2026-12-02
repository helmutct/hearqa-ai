"""O consenso descreve a versão mais COMUM, não a que está a tocar.

⚠️ O DEFEITO, relatado pelo fundador sobre três músicas seguidas (*"as 3
musicas que olhei estavam com problema ... nosso processo está ruim"*).

`_onset_consensus` pergunta à multidão onde a letra começa, e demove quem
discorda. Isso apanha o upload solitário com o tempo trocado — era para isso
que foi feito, e funciona. Mas quando o VÍDEO é outra gravação (uma mix
estendida, um 12"), a folha certa legitimamente começa noutro instante, e ser
minoria é justamente o sinal de que ela é a correcta.

MEDIDO, "Noel - Silent Morning" num vídeo de **331s**:

    consenso de início          34,76s   (o single, que é maioria)
    linha de 331s, 1º cue       42,6s    -> punida, perdia
    linha servida               265s     -> 66s mais curta que o vídeo

A regra: **uma medida directa (a duração do vídeo) vence um voto de maioria.**

⚠️ E A PRIMEIRA VERSÃO DESTA REGRA TINHA UMA REGRESSÃO REAL, apanhada ao
medir a fila inteira — está presa no segundo teste abaixo.
"""

from __future__ import annotations

import re
from pathlib import Path

FONTE = (
    Path(__file__).resolve().parents[2]
    / "src/hearqa_ai/home/providers/lrclib.py"
).read_text()

BLOCO = FONTE[
    FONTE.index("off_consensus = 0") : FONTE.index("rank = (overrun")
]


def test_a_duracao_do_video_anula_a_punicao_do_consenso() -> None:
    """Sem isto, a mix estendida perde para o single — medido."""
    assert "off_consensus = 0" in BLOCO.split("off_consensus = 1")[-1], (
        "a anulação sumiu — uma gravação que encaixa na duração do vídeo volta "
        "a ser demovida por começar noutro instante que a maioria"
    )
    assert "abs(row_dur - duration) <= _DURATION_TOLERANCE_SECONDS" in BLOCO, (
        "a anulação deixou de exigir que a linha encaixe na duração do vídeo — "
        "assim ela limpa a punição de qualquer folha, e a guarda do consenso "
        "deixa de existir"
    )


def test_mas_so_quando_a_folha_COBRE_a_gravacao() -> None:
    """⚠️ A REGRESSÃO QUE A PRIMEIRA VERSÃO CAUSOU, presa aqui.

    "Never Gonna Give You Up" tem no LRCLIB uma linha-piada de UM cue —
    `*Rickrolling*` aos 0.0s — com `duration` 213,5s, que encaixa ao segundo
    num vídeo de 213s. Sem a exigência de cobertura, a anulação limpava a
    punição dela e a piada ganhava das 47 linhas verdadeiras.

    Medido antes e depois do conserto:

        sem cobertura exigida   1 cue, `*Rickrolling*`  (regressão)
        com cobertura exigida   46 cues, 18,6s -> 208,9s
    """
    assert re.search(r"effective\s*>=\s*duration \* _COBERTURA_MINIMA", BLOCO), (
        "a cobertura deixou de ser medida pelo último cue contra a duração"
    )
    # ⚠️ CALCULAR NÃO É USAR, e esta distinção apanhou um mutante sobrevivente:
    # apagar o `and cobre` da condição deixava os quatro testes verdes, porque
    # `_COBERTURA_MINIMA` continuava a aparecer no bloco. A asserção tem de
    # olhar a CONDIÇÃO, não a vizinhança.
    condicao = BLOCO[BLOCO.index("cobre = bool(") :]
    assert re.search(r"if \(\s*off_consensus\s*and cobre\b", condicao), (
        "a anulação deixou de consultar `cobre` — a folha-piada de um cue que "
        "por acaso declare a duração certa volta a vencer a folha completa"
    )


def test_a_cobertura_nao_e_um_piso_que_corta() -> None:
    """⚠️ NÃO É RÉGUA: a constante só decide quem pode CONTRADIZER o consenso.

    Uma folha de cobertura baixa continua a ser servida quando é o que existe
    — o que ela não pode é vencer uma folha completa por acaso de duração.
    Se esta constante passar a filtrar, corta exactamente a cauda que o
    `CLAUDE.md` proíbe cortar (uma música com outro longo é cobertura baixa e
    letra certa).
    """
    assert "continue" not in BLOCO.split("_COBERTURA_MINIMA")[-1][:200], (
        "a cobertura passou a REJEITAR uma linha em vez de só decidir a "
        "anulação — isso é um piso, e pisos cortam a cauda"
    )


def test_a_guarda_do_consenso_continua_viva() -> None:
    """A anulação é a excepção; a guarda tem de continuar a correr."""
    assert "off_consensus = 1" in BLOCO, (
        "a guarda do consenso sumiu — volta o upload solitário com o tempo "
        "trocado a ganhar de 13 que concordam"
    )
    assert "_ONSET_CLUSTER_SECONDS" in BLOCO, "a tolerância de início sumiu"
