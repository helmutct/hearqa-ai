"""Um apóstrofo não abre aspas.

⚠️ O DEFEITO, relatado pelo fundador ouvindo a música: *"Guns N' Roses - Sweet
Child O' Mine ... esta com letras completamente des-sincronizadas e
aparecendo"*.

A CAUSA não estava na sincronização nem na escolha de versão por duração — as
duas funcionavam. Estava na LIMPEZA DO TÍTULO: `Guns N' Roses - Sweet Child O'
Mine` tem dois apóstrofos, e o texto entre eles parecia um trecho citado. O
título limpo saía ``Roses - Sweet Child O``, que é outra consulta — e o LRCLIB
devolvia a folha de uma gravação de 298s cujos cues acabam aos 224s dentro de
um vídeo de 303s.

Medido antes e depois, na rota de verdade:

    antes   cues 44.7s -> 224.6s   (78s de vídeo sem letra nenhuma, e o
                                    refrão final empilhado em 3,4 segundos)
    depois  cues 50.4s -> 291.1s   (o "where do we go now" aos 280-291s,
                                    onde ele realmente está)

⚠️ E A REGRA NÃO É UMA LISTA DE TÍTULOS. É uma propriedade do texto: uma aspa
de verdade encosta a espaço ou ao fim da linha, e um apóstrofo de posse ou
contração fica COLADO a letras dos dois lados. Nenhuma banda é nomeada no
código.
"""

import pytest

from hearqa_ai.home.providers.lrclib import _clean_title


# Títulos com DOIS apóstrofos, onde o segundo é contração/posse e não um
# fecho de aspas. O título tem de sobreviver inteiro.
@pytest.mark.parametrize(
    "titulo",
    [
        # O caso relatado.
        "Guns N' Roses - Sweet Child O' Mine (Official Music Video)",
        # Medidos no banco local, as outras duas mutilações reais.
        "Anything That's Rock 'N' Roll (2026 Mix / Visualizer)",
        "Shaggy - 'It Wasn't Me (Official Music Video)",
        "(I've Been) Searchin' So Long",
        # Um apóstrofo só nunca disparou, mas prende a vizinhança.
        "Bon Jovi - Livin' On A Prayer",
        "Sinéad O'Connor - Nothing Compares 2 U",
        "Rock'n'Roll Train - AC/DC",
    ],
)
def test_o_apostrofo_nao_mutila_o_titulo(titulo: str) -> None:
    limpo = _clean_title(titulo)
    # ⚠️ A ASSERÇÃO É SOBRE O NOME DA MÚSICA, não sobre a string inteira: a
    # limpeza ainda pode (e deve) tirar "(Official Music Video)".
    assert not limpo.startswith("'"), (
        f"{titulo!r} virou {limpo!r} — começa num apóstrofo, ou seja, a limpeza "
        "tratou uma contração como aspas e cortou o começo do título"
    )
    assert not limpo.endswith("'"), (
        f"{titulo!r} virou {limpo!r} — termina num apóstrofo, sinal de que a "
        "limpeza cortou no meio de uma palavra"
    )
    # E não pode encolher a ponto de perder o nome: o defeito deixava 4 palavras
    # de um título de 9.
    assert len(limpo.split()) >= 3, (
        f"{titulo!r} virou {limpo!r} — curto demais para ser o nome da música"
    )


# ⚠️ O OUTRO LADO DA REGRA: aspas DE VERDADE continuam a extrair o nome. Sem
# isto o conserto seria uma regressão — a extração existe porque remove o
# artista e a proveniência num passo só.
@pytest.mark.parametrize(
    ("titulo", "esperado"),
    [
        ('Coldplay - "Fix You" | Glastonbury 2024', "Fix You"),
        ("João Gomes EMOCIONA com 'Dengo' ao vivo | Rock in Rio 2026", "Dengo"),
        ("Carlos Do Carmo, Fado e Amor  'Canoas Do Tejo'", "Canoas Do Tejo"),
        ("XRAY XCAT TRIO - 'WIND UP' @ MILO BAR, LEEDS 14/10/10", "WIND UP"),
    ],
)
def test_aspas_de_verdade_continuam_a_dar_o_nome(titulo: str, esperado: str) -> None:
    assert _clean_title(titulo) == esperado, (
        f"{titulo!r} devia render {esperado!r} — a extração de nome entre aspas "
        "é o que remove o artista e a proveniência de uma vez"
    )


# ⚠️ ESTA ASSERÇÃO NASCEU DE UM MUTANTE SOBREVIVENTE. `scripts/mutar.py`
# apagou a normalização de espaços de `_clean_title` e NENHUM teste ficou
# vermelho — e ela importa: os títulos reais do banco trazem espaço duplo
# ("MPB4 e Kleiton e Kledir -  Vira virou", "Falamansa  - Xote da Alegria"),
# e uma consulta com espaço duplo não é a mesma string para o LRCLIB.
@pytest.mark.parametrize(
    ("titulo", "esperado"),
    [
        ("MPB4 e Kleiton e Kledir -  Vira virou", "MPB4 e Kleiton e Kledir - Vira virou"),
        ("Falamansa  - Xote da Alegria (DVD Universos)", "Falamansa - Xote da Alegria"),
        # E o `strip` das pontas: um separador solto no fim não é nome de nada.
        ("Pedro Moutinho e Mayra Andrade -  Alfama", "Pedro Moutinho e Mayra Andrade - Alfama"),
    ],
)
def test_espaco_duplo_e_separador_solto_sao_normalizados(titulo: str, esperado: str) -> None:
    assert _clean_title(titulo) == esperado, (
        "a normalização de espaços saiu de `_clean_title` — os títulos reais do "
        "banco trazem espaço duplo, e a consulta deixa de casar"
    )
