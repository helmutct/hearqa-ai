#!/usr/bin/env python3
"""Confere se as dependências deste projeto sobrevivem a uma instalação OFFLINE.

POR QUE ISTO EXISTE
===================
Este projeto é construído e testado em ambientes sem internet, que instalam de
espelhos internos do PyPI. Um espelho desses costuma não ter versão publicada
há menos de ~2 semanas, e com lockfile UMA versão ausente faz o `uv sync`
INTEIRO falhar — nada instala, nada roda.

O erro que isso produz não se parece com o seu problema: você acrescenta um
pacote, e o que quebra é a instalação de todos os outros.

    python3 scripts/conferir_deps.py            # relatório
    python3 scripts/conferir_deps.py --check    # sai 1 se houver risco

⚠️ FUNCIONA SEM REDE, de propósito: o ambiente onde o risco importa é
justamente o que não tem internet. A idade sai das datas gravadas em
`scripts/deps_conhecidas.json`, atualizado por quem tem rede. Pacote que não
estiver lá é reportado como DESCONHECIDO — que é um aviso, não um aval.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import re
import sys

#: Abaixo disto o espelho interno frequentemente não tem o pacote.
DIAS_DE_RISCO = 14
#: Margem confortável: ~3x a janela de risco.
DIAS_CONFORTAVEIS = 45

RAIZ = pathlib.Path(__file__).resolve().parent.parent
LOCK = RAIZ / "uv.lock"
CONHECIDAS = pathlib.Path(__file__).resolve().parent / "deps_conhecidas.json"


def travados() -> dict[str, str]:
    """Nome → versão, como o `uv.lock` fixou.

    Fora o PRÓPRIO projeto: ele aparece no lock como pacote local, não está no
    PyPI e nunca vai estar — contá-lo faria o relatório acusar um
    "desconhecido" permanente, e um aviso que sempre aparece é um aviso que
    ninguém lê.
    """
    txt = LOCK.read_text()
    todos = dict(
        re.findall(r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"', txt)
    )
    eu = re.search(r'^name = "([^"]+)"', (RAIZ / "pyproject.toml").read_text(), re.M)
    if eu:
        todos.pop(eu.group(1), None)
    return todos


def main() -> int:
    check = "--check" in sys.argv
    pacotes = travados()
    print(f"{len(pacotes)} pacotes travados em uv.lock\n")

    if not CONHECIDAS.exists():
        print(f"falta {CONHECIDAS.name} — não dá para julgar idade", file=sys.stderr)
        return 1

    dados = json.loads(CONHECIDAS.read_text())
    datas: dict[str, str] = dados["publicado_em"]
    hoje = datetime.date.today()

    arriscados: list[tuple[int, str, str]] = []
    desconhecidos: list[str] = []
    mais_novo = 10_000

    for nome, versao in sorted(pacotes.items()):
        chave = f"{nome}=={versao}"
        if chave not in datas:
            desconhecidos.append(chave)
            continue
        dias = (hoje - datetime.date.fromisoformat(datas[chave])).days
        mais_novo = min(mais_novo, dias)
        if dias < DIAS_CONFORTAVEIS:
            arriscados.append((dias, nome, versao))

    if arriscados:
        print("dentro da janela de risco (ou sem folga):")
        for dias, nome, versao in sorted(arriscados):
            marca = "⚠️" if dias < DIAS_DE_RISCO else "·"
            print(f"  {marca} {nome:28} {versao:14} {dias:4} dias")
        print()

    if desconhecidos:
        print(
            f"⚠️ {len(desconhecidos)} pacote(s) SEM DATA CONHECIDA — provavelmente "
            "acrescentados depois da última atualização da lista:"
        )
        for c in desconhecidos[:10]:
            print(f"     {c}")
        print(
            "\n   Isto NÃO quer dizer que estão bem: quer dizer que não dá para\n"
            "   saber daqui. Quem tiver rede deve rodar a atualização da lista\n"
            f"   (ver o cabeçalho de {CONHECIDAS.name}).\n"
        )
        return 1 if check else 0

    if mais_novo == 10_000:
        print("nenhuma data utilizável", file=sys.stderr)
        return 1

    print(f"O pacote mais novo tem {mais_novo} dias "
          f"(o espelho costuma falhar abaixo de {DIAS_DE_RISCO}).")

    if mais_novo < DIAS_DE_RISCO:
        print(
            "\n⚠️ RISCO REAL: há versão na faixa em que o espelho interno "
            "costuma não ter o pacote.\n   Fixe uma versão mais antiga antes "
            "de seguir.",
            file=sys.stderr,
        )
        return 1 if check else 0

    if mais_novo < DIAS_CONFORTAVEIS:
        print("\n· Aceitável, mas sem folga.")
        return 0

    print(f"\n✓ Margem de {mais_novo - DIAS_DE_RISCO} dias sobre a janela de risco.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
