"""Quando a consulta falha, tenta o que vem DEPOIS do artista.

⚠️ O NÚMERO QUE CONSTRUIU ESTE DEGRAU, e a razão de ele existir em vez de um
modelo. O fundador perguntou se devíamos usar LLM na busca da letra; a resposta
honesta exigia um corpus, então foi construído um: 175 títulos reais do banco
local **cuja música existe no LRCLIB** (`tests/corpus/titulos.json`).

    a consulta limpa, SEM portão de artista    163/175 = 93%
    as 12 restantes, só com a cauda             12/12 recuperadas
    ⚠️ pela ESCADA REAL, com o portão            4/12

⚠️ **E A DIFERENÇA ENTRE 12 E 4 É A LIÇÃO.** Eu medi primeiro chamando
`_search_lyrics` direto e anunciei "12 de 12". Pela escada inteira foram 4 — as
outras 8 o PORTÃO DE ARTISTA recusa, e recusa com razão: "Killa - Dunkle
Wolken" é do **Disarstar** ("Killa" é quem subiu o vídeo), e aceitá-la seria o
defeito "Adele / Thunderstruck" que devolvia letra portuguesa. Relaxar o portão
para ganhar as 8 seria trocar um ganho por um defeito pior.

As que o degrau recupera de verdade têm o artista a mais na consulta:

    "Lobão e Os Eremitas da Montanha - Inútil"       -> "Inútil"
    "MPB4 e Kleiton e Kledir - Vira virou"           -> "Vira virou"
    "【公式和訳】クイーン – … / Queen - We Are the Champions"

⚠️ **E ISTO NÃO É UMA RÉGUA.** Não há lista de artistas nem de cenas: é uma
propriedade do texto (`" - "` separa artista de música na convenção do
YouTube), e corre por ÚLTIMO, só quando toda leitura mais fiel já falhou. É a
mesma forma do `search_medley`, que já existia.

Estes testes NÃO tocam a rede: prendem a DECISÃO (quando o degrau corre e o que
ele consulta), que é a parte que regride em silêncio.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

FONTE = (
    Path(__file__).resolve().parents[2]
    / "src/hearqa_ai/home/providers/lrclib.py"
).read_text()


def test_o_degrau_existe_e_corre_por_ultimo() -> None:
    """Depois do medley, que já era o último — e nunca antes dele."""
    i_medley = FONTE.find('via = "search_medley"')
    i_novo = FONTE.find('via = "search_sem_artista"')
    assert i_medley > 0, "o degrau de medley sumiu"
    assert i_novo > 0, (
        "o degrau que tira o artista sumiu — sem ele 4 títulos medidos do "
        "corpus voltam a não achar letra nenhuma"
    )
    assert i_novo > i_medley, (
        "o degrau que tira o artista subiu na escada — ele descarta metade do "
        "título e só pode correr depois de toda leitura mais fiel falhar"
    )


def test_so_corre_quando_nada_melhor_foi_achado() -> None:
    """`_wants_better` é o que impede este degrau de estragar um acerto."""
    bloco = FONTE[FONTE.find("# 5. O LADO DIREITO") : FONTE.find('via = "search_sem_artista"')]
    assert "_wants_better(found)" in bloco, (
        "o degrau deixou de perguntar se já há algo melhor — passa a sobrepor "
        "uma folha correcta por uma consulta que descarta o artista"
    )
    assert '" - " in cleaned' in bloco, (
        "o degrau deixou de exigir o separador — passa a correr em títulos que "
        "não têm artista nenhum para tirar"
    )


def test_nao_reprocura_a_mesma_string_nem_um_resto_vazio() -> None:
    bloco = FONTE[FONTE.find("# 5. O LADO DIREITO") : FONTE.find('via = "search_sem_artista"')]
    assert "cauda != cleaned" in bloco, (
        "sem esta guarda o degrau repete a consulta anterior — uma chamada a "
        "mais ao LRCLIB por faixa, e o rate-limit desta API é real"
    )
    assert "len(cauda) >= 3" in bloco, "um resto de 1-2 caracteres não é consulta"


def test_leva_o_lado_DIREITO_e_nao_o_esquerdo() -> None:
    """⚠️ O medley leva o lado ESQUERDO; este leva o DIREITO.

    Os dois dividem no mesmo tipo de separador e fazem o contrário um do
    outro — trocar os lados deixaria a suíte verde e a busca errada, porque
    `"Artista - Música"` devolveria o ARTISTA como nome da música.
    """
    bloco = FONTE[FONTE.find("# 5. O LADO DIREITO") : FONTE.find('via = "search_sem_artista"')]
    assert re.search(r'split\("\s-\s", 1\)\[1\]', bloco), (
        "o degrau passou a levar o lado ESQUERDO do separador — isso procura "
        "pelo nome do ARTISTA em vez do nome da música"
    )


# O corpus é dado, não opinião: fica no repo para a próxima pessoa medir contra.
def test_o_corpus_esta_no_repo_e_tem_o_numero_de_base() -> None:
    caminho = Path(__file__).resolve().parents[1] / "corpus/titulos.json"
    assert caminho.exists(), (
        "o corpus de títulos sumiu — ele é a única prova de que 93% era o "
        "ponto de partida, e sem ele nenhuma mudança futura pode ser medida"
    )
    corpus = json.loads(caminho.read_text())
    assert len(corpus) >= 150, f"corpus encolheu para {len(corpus)}"
    achou = sum(1 for x in corpus if x.get("clean_acha_sem_portao"))
    # ⚠️ Prende a BASE medida, não o resultado: se alguém melhorar a limpeza,
    # este número sobe e o teste avisa que o corpus precisa ser remedido.
    # ⚠️ O CAMPO CHAMA-SE `_sem_portao` PORQUE FOI MEDIDO SEM O PORTÃO DE
    # ARTISTA, e essa distinção custou-me uma conclusão errada: eu anunciei
    # "12 de 12 recuperadas" com base nele, e pela escada real foram 4. Uma
    # linha que o portão recusa de propósito ("Killa - Dunkle Wolken" é do
    # Disarstar) contava como acerto nesta medição.
    assert achou == 163, (
        f"a limpeza sozinha acha {achou}/175 e não 163 — este número é a BASE "
        "SEM portão de artista; se mudou, remeça o corpus"
    )


@pytest.mark.parametrize(
    ("titulo", "esperado"),
    [
        ("Lobão e Os Eremitas da Montanha - Inútil", "Inútil"),
        ("Killa - Dunkle Wolken", "Dunkle Wolken"),
        ("Primeira Afinação - Verdes Anos", "Verdes Anos"),
        # Mais de um separador: o PRIMEIRO divide artista de música.
        ("MPB4 e Kleiton e Kledir - Vira virou", "Vira virou"),
    ],
)
def test_a_cauda_e_o_nome_da_musica(titulo: str, esperado: str) -> None:
    """A conta que o degrau faz, isolada — sem rede."""
    assert titulo.split(" - ", 1)[1].strip() == esperado
