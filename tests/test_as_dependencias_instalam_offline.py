"""Uma dependência recém-publicada quebra a instalação — e a suíte tem de dizer.

POR QUE ISTO É TESTE, E NÃO SÓ UM SCRIPT
========================================
`scripts/conferir_deps.py` já sabia responder isto, e não bastava: ele é
OPCIONAL. Quem acrescenta um pacote roda `pytest`, vê verde, e segue — a
ferramenta só ajuda quem já desconfia, que é justamente quem não precisa dela.

Medido: com `pymupdf 2.2` (8 dias de publicado) acrescentado ao lock, a suíte
passava com 2176 testes. O defeito ficava invisível até a instalação falhar
num ambiente sem rede, onde o erro não se parece com a causa: você acrescenta
um pacote e o que quebra é a instalação de TODOS os outros.

A guarda vive aqui porque aqui é onde se olha.

⚠️ NÃO É TESTE DE REDE. Lê as datas gravadas em `scripts/deps_conhecidas.json`,
então roda igual dentro de um sandbox offline — que é onde o risco importa.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import re

import pytest

RAIZ = pathlib.Path(__file__).resolve().parent.parent
LOCK = RAIZ / "uv.lock"
CONHECIDAS = RAIZ / "scripts" / "deps_conhecidas.json"

#: Abaixo disto o espelho interno frequentemente ainda não tem o pacote.
DIAS_DE_RISCO = 14


def _nome_do_projeto() -> str:
    m = re.search(r'^name = "([^"]+)"', (RAIZ / "pyproject.toml").read_text(), re.M)
    assert m, "precondition: o pyproject declara um nome"
    return m.group(1)


@pytest.fixture(scope="module")
def travados() -> dict[str, str]:
    """Nome → versão do `uv.lock`, exceto o próprio projeto.

    Ele aparece no lock como pacote local, não está no PyPI e nunca estará.
    """
    todos = dict(
        re.findall(
            r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"',
            LOCK.read_text(),
        )
    )
    todos.pop(_nome_do_projeto(), None)
    assert len(todos) > 50, "precondition: li o lock de verdade"
    return todos


@pytest.fixture(scope="module")
def datas() -> dict[str, str]:
    assert CONHECIDAS.exists(), (
        f"falta {CONHECIDAS.name} — rode "
        "`python3 scripts/atualizar_deps_conhecidas.py` numa máquina com rede"
    )
    return json.loads(CONHECIDAS.read_text())["publicado_em"]


def test_nenhuma_dependencia_e_RECENTE_DEMAIS(
    travados: dict[str, str], datas: dict[str, str]
) -> None:
    """A asserção que o `pymupdf 2.2` tinha de ter feito falhar.

    Não é preferência por software velho: é que o espelho interno não tem o
    que acabou de sair, e com lockfile uma ausência derruba o `uv sync`
    inteiro.
    """
    hoje = datetime.date.today()
    recentes = []
    for nome, versao in sorted(travados.items()):
        chave = f"{nome}=={versao}"
        if chave not in datas:
            continue  # coberto pelo teste seguinte
        dias = (hoje - datetime.date.fromisoformat(datas[chave])).days
        if dias < DIAS_DE_RISCO:
            recentes.append(f"{chave} ({dias} dias)")

    assert not recentes, (
        "dependência publicada há menos de "
        f"{DIAS_DE_RISCO} dias: {recentes}. O espelho offline provavelmente "
        "não a tem, e o `uv sync` falha POR INTEIRO. Fixe uma versão mais "
        "antiga (o README explica o critério)."
    )


def test_toda_dependencia_tem_data_CONHECIDA(
    travados: dict[str, str], datas: dict[str, str]
) -> None:
    """Pacote sem data é pacote que ninguém conferiu.

    ⚠️ ESTE É O TESTE QUE PEGA O CASO REAL. Quem acrescenta uma dependência
    mexe no `uv.lock` e não na lista de datas — então o pacote NOVO, que é
    exatamente o de maior risco, chega aqui como desconhecido. Silêncio seria
    pior que aviso.
    """
    faltando = sorted(
        f"{nome}=={versao}"
        for nome, versao in travados.items()
        if f"{nome}=={versao}" not in datas
    )
    assert not faltando, (
        f"{len(faltando)} dependência(s) sem data conhecida: {faltando[:5]}. "
        "Se você acrescentou ou subiu um pacote, rode "
        "`python3 scripts/atualizar_deps_conhecidas.py` (precisa de rede) e "
        "confira o resultado — não dá para saber daqui se a versão é velha o "
        "bastante para o espelho offline ter."
    )


def test_a_lista_de_datas_cobre_o_lock_ATUAL(
    travados: dict[str, str], datas: dict[str, str]
) -> None:
    """E o contrário: data de pacote que saiu do lock é lixo que engana.

    Uma entrada obsoleta faz a lista parecer mais completa do que é.
    """
    no_lock = {f"{n}=={v}" for n, v in travados.items()}
    orfas = sorted(set(datas) - no_lock)
    assert not orfas, (
        f"{len(orfas)} data(s) de pacote que não está mais no lock: "
        f"{orfas[:5]}. Rode `python3 scripts/atualizar_deps_conhecidas.py`."
    )


def test_NENHUMA_DEPENDENCIA_FLUTUA() -> None:
    """Toda dependência direta é fixada em versão EXATA, sem `>=`.

    ⚠️ O LOCK NÃO BASTA, e a diferença só aparece no dia em que alguém
    resolve de novo: `uv sync` obedece o lock, mas `uv add <pacote>` e
    `uv lock --upgrade` resolvem dentro do specifier — e um `>=` deixa subir
    para a versão mais nova, que é exatamente a que falta no espelho offline.

    Fixar faz a escolha durar mais que a sessão em que foi tomada. O preço é
    que atualizar vira edição explícita, que é o ponto: uma subida de versão
    passa a ser decisão visível em vez de efeito colateral.
    """
    texto = (RAIZ / "pyproject.toml").read_text()
    bloco = re.search(r"dependencies = \[(.*?)\n\]", texto, re.S)
    assert bloco, "precondition: o pyproject declara dependências"

    flutuando = re.findall(
        r'"([a-zA-Z0-9._-]+(?:\[[a-z,]+\])?)(>=|>|~=)([^"]+)"', bloco.group(1)
    )
    assert not flutuando, (
        "estas dependências podem subir sozinhas num resolve — fixe com `==`: "
        + ", ".join(f"{n}{op}{v}" for n, op, v in flutuando)
    )
