"""Arquiva os comentários de um módulo e deixa o código com o essencial.

O PROBLEMA: 13.527 linhas no caminho da estação, 63% comentário. Cada bloco
carrega a MEDIÇÃO que justifica a linha — conhecimento real — mas o agregado
não cabe em ninguém, e o ciclo (`hearqa-ai/CLAUDE.md`) pede abrir UMA função.

A REGRA: mover antes de apagar. Tudo o que sai vai para
`docs/comentarios-arquivados-<data>.md`, por arquivo e por função, com o
número da linha de origem. O que fica no código: a primeira linha de cada
docstring (o que a função faz) e os comentários curtos.

⚠️ O PORTÃO É A ÁRVORE, NÃO A SUÍTE. `ast.dump` do antes e do depois têm de
ser idênticos — se forem, nenhuma expressão mudou, e a suíte verde é
consequência, não evidência. Um docstring É um nó da árvore, então a
comparação ignora deliberadamente os docstrings (e só eles).

    python scripts/enxuga.py home/fila.py --check   # o que sairia
    python scripts/enxuga.py home/fila.py           # escreve
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import sys

RAIZ = pathlib.Path(__file__).resolve().parents[1]
SRC = RAIZ / "src" / "hearqa_ai"

#: Um bloco de comentário com até tantas linhas fica: é rótulo, não ensaio.
#:
#: ⚠️ A UNIDADE É O BLOCO, NÃO A LINHA, e medir linha a linha foi o meu
#: primeiro erro: um ensaio de 40 linhas é feito de linhas curtas, então um
#: teto por largura não pegava nenhuma delas — cortava 2.725 de 8.579.
_BLOCO_CURTO = 3

#: Primeiras linhas de docstring preservadas. Uma frase diz o que a função faz;
#: o resto é a medição, que vai para o arquivo.
#:
#: ⚠️ LINHAS NÃO SÃO FRASES, e cortar por linha deixou 10 docstrings abertos
#: ("…uploads are not a track a station"). Quem for mexer aqui: preservar UMA
#: linha é o default, mas `_corta_docstring` estende até fechar a frase.
_DOC_LINHAS = 1

#: Até quantas linhas procurar o fim da frase antes de desistir e cortar seco.
#: Pequeno de propósito: um docstring cuja primeira frase passa disto não é
#: uma frase de abertura, é um parágrafo — e esse vai inteiro para o arquivo.
_ATE_FECHAR = 3


def _corta_docstring(linhas: list[str], ini: int, fim: int) -> int:
    """Quantas linhas do docstring guardar: até a frase FECHAR.

    Devolve um número >= `_DOC_LINHAS`. Uma frase fecha em `.`, `!`, `?` ou
    `:`; se não fechar dentro de `_ATE_FECHAR`, guarda só o default e deixa o
    chamador fechar as aspas — o texto inteiro está no arquivo de qualquer
    forma, então o pior caso é um resumo curto demais, nunca um perdido.
    """
    for n in range(_DOC_LINHAS, min(_ATE_FECHAR, fim - ini) + 1):
        trecho = "".join(linhas[ini - 1 : ini - 1 + n]).strip().rstrip('"\'')
        if trecho.rstrip().endswith((".", "!", "?", ":")):
            return n
    return _DOC_LINHAS


def _blocos_de_comentario(src: str) -> list[list[int]]:
    """Os blocos de linhas-só-comentário CONSECUTIVAS, cada um como lista de
    números de linha. Comentário no fim de uma linha de código nunca entra:
    ele rotula aquela expressão e sai junto com ela se um dia sair."""
    linhas = src.splitlines()
    so_comentario = {
        i for i, linha in enumerate(linhas, 1) if linha.strip().startswith("#")
    }
    blocos: list[list[int]] = []
    atual: list[int] = []
    for i in range(1, len(linhas) + 1):
        if i in so_comentario:
            atual.append(i)
            continue
        if atual:
            blocos.append(atual)
            atual = []
    if atual:
        blocos.append(atual)
    return blocos


def _dono(arvore: ast.Module, lineno: int) -> str:
    """A função/classe que contém esta linha, para agrupar no arquivo."""
    melhor = "(módulo)"
    for no in ast.walk(arvore):
        if (
            isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and no.lineno <= lineno <= (no.end_lineno or no.lineno)
        ):
            melhor = no.name
    return melhor


def _arvore_sem_docstrings(src: str) -> str:
    """`ast.dump` com os docstrings removidos — a forma do CÓDIGO."""
    arvore = ast.parse(src)
    for no in ast.walk(arvore):
        if not isinstance(
            no, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        corpo = no.body
        if (
            corpo
            and isinstance(corpo[0], ast.Expr)
            and isinstance(corpo[0].value, ast.Constant)
            and isinstance(corpo[0].value.value, str)
        ):
            no.body = corpo[1:] or [ast.Pass()]
    return ast.dump(arvore)


def enxuga(src: str) -> tuple[str, list[tuple[int, str, str]]]:
    """`(fonte nova, [(linha, dono, texto)])` do que foi arquivado."""
    arvore = ast.parse(src)
    linhas = src.splitlines(keepends=True)
    tirar: set[int] = set()
    arquivado: list[tuple[int, str, str]] = []

    # 1. Os blocos de comentário com mais de `_BLOCO_CURTO` linhas.
    for bloco in _blocos_de_comentario(src):
        if len(bloco) <= _BLOCO_CURTO:
            continue
        ini = bloco[0]
        texto = "".join(linhas[n - 1] for n in bloco).rstrip()
        arquivado.append((ini, _dono(arvore, ini), texto))
        tirar.update(bloco)

    # 2. Docstrings: a primeira linha fica, o resto é arquivado.
    for no in ast.walk(arvore):
        if not isinstance(
            no, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        corpo = no.body
        if not (
            corpo
            and isinstance(corpo[0], ast.Expr)
            and isinstance(corpo[0].value, ast.Constant)
            and isinstance(corpo[0].value.value, str)
        ):
            continue
        doc = corpo[0]
        ini, fim = doc.lineno, doc.end_lineno or doc.lineno
        guardar = _corta_docstring(linhas, ini, fim)
        if fim - ini + 1 <= guardar + 1:
            continue  # já é curto: a frase e o fecho
        nome = no.name if not isinstance(no, ast.Module) else "(módulo)"
        texto = "".join(linhas[ini - 1 : fim]).rstrip()
        arquivado.append((ini, nome, texto))
        # Mantém a abertura e a(s) primeira(s) linha(s); fecha as aspas.
        aspas = '"""' if '"""' in linhas[ini - 1] else "'''"
        guardadas = linhas[ini - 1 : ini - 1 + guardar]
        nova = "".join(guardadas).rstrip()
        if not nova.endswith(aspas) or nova.count(aspas) < 2:
            nova += aspas
        linhas[ini - 1] = nova + "\n"
        for ln in range(ini + 1, ini + guardar):
            tirar.add(ln)  # já foram dobradas na linha de abertura
        for ln in range(ini + guardar, fim + 1):
            tirar.add(ln)

    nova_fonte = "".join(
        linha for i, linha in enumerate(linhas, 1) if i not in tirar
    )
    arquivado.sort()
    return nova_fonte, arquivado


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="arquiva comentários e enxuga um módulo")
    ap.add_argument("modulo", help="caminho relativo a src/hearqa_ai, ex: home/fila.py")
    ap.add_argument("--check", action="store_true", help="não escreve; só relata")
    # Fora do repositório de propósito: é sedimento, não documentação. A pasta
    # `docs/` da RAIZ do monorepo é gitignored (ver .gitignore).
    ap.add_argument(
        "--arquivo", default="../docs/comentarios-arquivados.md"
    )
    args = ap.parse_args(argv)

    p = SRC / args.modulo
    if not p.is_file():
        print(f"não existe: {p}")
        return 1
    src = p.read_text(encoding="utf-8")
    nova, arquivado = enxuga(src)

    antes, depois = _arvore_sem_docstrings(src), _arvore_sem_docstrings(nova)
    if antes != depois:
        print(f"RECUSADO: a árvore do código mudaria em {args.modulo}")
        return 2

    n_antes, n_depois = len(src.splitlines()), len(nova.splitlines())
    print(
        f"{args.modulo}: {n_antes} → {n_depois} linhas "
        f"(−{n_antes - n_depois}), {len(arquivado)} blocos arquivados; árvore idêntica"
    )
    if args.check:
        return 0

    p.write_text(nova, encoding="utf-8")
    destino = RAIZ / args.arquivo
    cabecalho = (
        "# Comentários arquivados do caminho da estação (2026-11-21)\n\n"
        "O que saiu do código ao enxugá-lo, por arquivo e por função, com a\n"
        "linha de origem. A LÓGICA não mudou: cada remoção passou pelo portão\n"
        "`ast.dump` (árvore idêntica). As medições que ainda explicam uma\n"
        "decisão pertencem a `decisoes-medidas.md` e à coluna `medidas` do\n"
        "mapa — isto aqui é o sedimento, guardado para não se perder.\n"
    )
    if not destino.exists():
        destino.write_text(cabecalho, encoding="utf-8")
    with destino.open("a", encoding="utf-8") as f:
        f.write(f"\n\n---\n\n## `{args.modulo}`\n")
        atual = None
        for ln, dono, texto in arquivado:
            if dono != atual:
                f.write(f"\n### {dono}\n")
                atual = dono
            f.write(f"\n```\n# (linha {ln})\n{texto}\n```\n")
    print(f"  arquivado em {args.arquivo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
