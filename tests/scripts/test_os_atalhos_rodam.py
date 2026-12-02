"""Os `/hea-*` têm de PASSAR na checagem de permissão — falhou três vezes.

O QUE ACONTECEU
===============
O comando injetava esta linha, e o fundador pediu três vezes para consertar:

    !`cd hearqa-ai && AWS_PROFILE=techrocks .venv/bin/python scripts/why_station.py --funil "$ARGUMENTS" --tecnico 2>&1`

Cada tentativa mexeu na regra de permissão por adivinhação. A documentação
tem TRÊS motivos, e um deles não é adivinhável:

  1. **Compostos são separados.** `&&`, `||`, `;`, `|`, `&` e nova linha são
     separadores reconhecidos, e **cada subcomando é conferido sozinho**. Uma
     regra que contém `&&` não casa com nada: ela tenta casar a string toda.

  2. **Variável de ambiente na frente invalida.** O matcher tira uma
     atribuição inicial só de variáveis conhecidas como seguras (`NODE_ENV`,
     por exemplo). `AWS_PROFILE=` não está na lista, então a regra **não casa
     depois dela**.

  3. **`allowed-tools` do frontmatter precisa NOMEAR o comando.** Um `Bash`
     pelado não pré-aprova a injeção.

A CORREÇÃO NÃO É UMA REGRA MELHOR, É REMOVER O MOTIVO: a linha virou um
script em `.claude/bin/`, então a regra é um prefixo simples — sem operador,
sem variável, sem redirecionamento. Que é a forma para a qual o matcher foi
feito.

⚠️ E ESTE TESTE EXISTE PORQUE LER A LINHA NÃO BASTOU. Três leituras minhas
disseram "parece certo". Só um teste diz.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[3]
_COMANDOS = sorted((_RAIZ / ".claude/commands").glob("hea-*.md"))

#: Separadores que o matcher reconhece — a linha injetada não pode ter nenhum,
#: senão ela vira vários subcomandos e cada um precisaria da própria regra.
_SEPARADORES = re.compile(r"&&|\|\||;|\||&|\n")

#: Uma atribuição de variável na frente do comando. O matcher só ignora as
#: conhecidas como seguras, e nenhuma das nossas está entre elas.
_ATRIBUICAO = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _linha_injetada(md: pathlib.Path) -> str:
    for l in md.read_text(encoding="utf-8").split("\n"):
        if l.startswith("!`"):
            return l[2:].rstrip("`")
    return ""


@pytest.mark.parametrize("md", _COMANDOS, ids=lambda p: p.stem)
def test_a_linha_e_UM_subcomando(md: pathlib.Path) -> None:
    linha = _linha_injetada(md)
    assert linha, f"{md.name} nao tem linha injetada"
    achados = _SEPARADORES.findall(linha)
    assert not achados, (
        f"{md.name} injeta um comando COMPOSTO ({achados}). O matcher separa "
        f"em subcomandos e confere cada um sozinho — uma regra com `&&` dentro "
        f"nao casa com nada. Ponha a logica num script em `.claude/bin/`."
    )


@pytest.mark.parametrize("md", _COMANDOS, ids=lambda p: p.stem)
def test_a_linha_nao_comeca_com_variavel(md: pathlib.Path) -> None:
    linha = _linha_injetada(md)
    assert not _ATRIBUICAO.match(linha), (
        f"{md.name} comeca com uma atribuicao de variavel. O matcher so ignora "
        f"as conhecidas como seguras, e a regra nao casa depois dela — exporte "
        f"a variavel DENTRO do script."
    )


@pytest.mark.parametrize("md", _COMANDOS, ids=lambda p: p.stem)
def test_o_allowed_tools_NOMEIA_o_comando(md: pathlib.Path) -> None:
    texto = md.read_text(encoding="utf-8")
    linha = next((l for l in texto.split("\n") if l.startswith("allowed-tools:")), "")
    assert "Bash(" in linha, (
        f"{md.name} tem `allowed-tools: Bash` pelado, que NAO pre-aprova a "
        f"injecao. Nomeie o comando: `Bash(<caminho>:*)`."
    )


@pytest.mark.parametrize("md", _COMANDOS, ids=lambda p: p.stem)
def test_existe_uma_regra_que_casa(md: pathlib.Path) -> None:
    """A regra tem de existir em `.claude/settings.json` — versionado, então
    vale em qualquer clone, e não só na máquina de quem escreveu."""
    regras = json.loads(
        (_RAIZ / ".claude/settings.json").read_text(encoding="utf-8")
    )["permissions"]["allow"]
    prefixos = [
        r[len("Bash(") : -len(":*)")]
        for r in regras
        if r.startswith("Bash(") and r.endswith(":*)")
    ]
    comando = _linha_injetada(md).split()[0]
    assert any(comando == p for p in prefixos), (
        f"nenhuma regra de `.claude/settings.json` casa com {comando!r}. "
        f"Prefixos disponiveis: {prefixos}"
    )


@pytest.mark.parametrize("md", _COMANDOS, ids=lambda p: p.stem)
def test_o_script_EXISTE_e_e_executavel(md: pathlib.Path) -> None:
    """Uma regra apontando para um script que nao existe falha na hora de
    rodar, que e tarde demais — e foi assim que a terceira tentativa passou
    'certa' na leitura."""
    import os

    caminho = _RAIZ / _linha_injetada(md).split()[0]
    assert caminho.is_file(), f"{caminho} nao existe"
    assert os.access(caminho, os.X_OK), f"{caminho} nao e executavel"


@pytest.mark.lento
def test_o_script_RODA_sem_argumento() -> None:
    """Sem semente o rastro mostra o ESTADO (banco, pools, cota) — custo ZERO.

    Antes, sem semente, o atalho escolhia uma cena de referencia e GASTAVA
    busca para um teste de que o instrumento roda. O estado responde o mesmo
    ("o atalho esta inteiro?") sem tocar na cota."""
    # ⚠️ SEM ARGUMENTO DE VERDADE, e nao com uma flag inventada: uma flag
    # invalida testa o argparse, e o caso real e `/hea-estacao` sozinho.
    # O `--funil ""` que isso produz e exatamente o que ja falhou uma vez.
    r = subprocess.run(
        [str(_RAIZ / ".claude/bin/hea-estacao")],
        capture_output=True, text=True, timeout=900,
    )
    saida = r.stdout + r.stderr

    # ⚠️ A FALHA PRIMEIRO, E A RAZAO E MEDIDA. As duas assercoes abaixo eram as
    # unicas aqui, e as duas PASSAVAM com o instrumento quebrado: o banner
    # "funil de 1 semente" e impresso ANTES de qualquer chamada ao pipeline,
    # entao um `AttributeError` logo depois nao mexia em nenhuma delas.
    #
    # Medido em 2026-11-01: quatro dos seis nomes que o funil chamava em
    # `radio` ja nao existiam (o refactoring que criou `home/ordenacao.py` e
    # `discovery/sementes.py` os moveu), o `/hea-estacao` respondia
    # "ESTACAO 'SAMBA': nao deu para medir", e este arquivo seguia 10 verdes.
    #
    # Uma assercao satisfeita pela propria falha e pior que nenhuma: ela ensina
    # que o atalho esta coberto.
    assert not any(
        marca in saida
        for marca in ("Traceback", "AttributeError", "ERRO ", "nao deu para medir")
    ), (
        "o atalho rodou mas o instrumento esta QUEBRADO — provavelmente um "
        f"refactoring moveu um nome que o funil chama.\nSaida:\n{saida[-800:]}"
    )
    assert "cota:" in saida and "banco:" in saida, (
        f"sem semente o atalho tem de mostrar o estado (cota e banco), nao "
        f"gastar busca numa cena de referencia. Saida: {saida[:300]}"
    )
    assert "rastro de " not in saida, (
        "sem semente o atalho rodou uma estacao — isso gasta busca num teste "
        f"que so precisa saber se o instrumento esta inteiro. Saida: {saida[:200]}"
    )
