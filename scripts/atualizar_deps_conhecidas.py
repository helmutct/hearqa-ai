#!/usr/bin/env python3
"""Atualiza `scripts/deps_conhecidas.json` consultando o PyPI.

A METADE QUE PRECISA DE REDE. `conferir_deps.py` julga a idade das
dependências SEM internet, lendo as datas gravadas aqui; este script é o que
grava essas datas, e por isso só roda onde há rede.

    python3 scripts/atualizar_deps_conhecidas.py

Rode depois de mexer no `uv.lock`. Se não rodar, o `conferir_deps.py` reporta
os pacotes novos como DESCONHECIDOS — de propósito: silêncio seria pior que
aviso, porque o pacote recém-acrescentado é justamente o de maior risco.

Só biblioteca padrão.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

RAIZ = pathlib.Path(__file__).resolve().parent.parent
LOCK = RAIZ / "uv.lock"
SAIDA = RAIZ / "scripts" / "deps_conhecidas.json"


def main() -> int:
    pacotes = dict(
        re.findall(
            r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"',
            LOCK.read_text(),
        )
    )
    print(f"consultando {len(pacotes)} pacotes no PyPI…")

    datas: dict[str, str] = {}
    sem_resposta: list[str] = []
    for nome, versao in sorted(pacotes.items()):
        url = f"https://pypi.org/pypi/{nome}/{versao}/json"
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                d = json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            sem_resposta.append(nome)
            continue
        arquivos = d.get("urls") or []
        if not arquivos:
            sem_resposta.append(nome)
            continue
        datas[f"{nome}=={versao}"] = arquivos[0]["upload_time"][:10]

    if not datas:
        print("nada obtido — sem rede?", file=sys.stderr)
        return 1

    SAIDA.write_text(
        json.dumps(
            {
                "_": (
                    "Datas de publicação no PyPI das versões travadas em "
                    "uv.lock. Existe para `scripts/conferir_deps.py` julgar "
                    "idade SEM REDE — o ambiente onde o risco importa é "
                    "justamente o offline. Para atualizar, numa máquina COM "
                    "rede: python3 scripts/atualizar_deps_conhecidas.py"
                ),
                "atualizado_em": str(datetime.date.today()),
                "publicado_em": datas,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    print(f"gravadas {len(datas)} datas em {SAIDA.name}")
    # O próprio projeto não está no PyPI; qualquer outro ausente merece olhar.
    restantes = [n for n in sem_resposta if n != "hearqa-ai"]
    if restantes:
        print(f"sem resposta (confira à mão): {', '.join(restantes)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
