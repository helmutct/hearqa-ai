"""Mutação dirigida: o conserto está mesmo preso, ou o teste passa sem ele?

O PROBLEMA QUE ISTO RESOLVE
===========================
Este repositório tem casos registrados de teste que ficou VERDE com a correção
revertida, e eles não são raros. Medido numa única sessão de trabalho:

    14 mutações aplicadas a mão, 4 SOBREVIVERAM na primeira tentativa (29%)

E três das quatro pela MESMA causa — o teste cobria a função e deixava o PONTO
DE CHAMADA livre. Uma delas passou por 315 testes verdes com o conserto fora.

A disciplina existia; a ferramenta não. Fazer à mão significa fazer de forma
inconsistente, e justamente nas correções em que se está com pressa.

O QUE ELE FAZ, E O QUE NÃO FAZ
==============================
Ele NÃO é um mutador genérico (`mutmut`, `cosmic-ray`): esses geram centenas de
mutantes sobre o módulo inteiro e levam horas num repo com 3.800 testes. Este
faz a pergunta estreita que interessa depois de uma correção:

    "apagar ESTA chamada deixa algum teste vermelho?"

⚠️ E POR ISSO ELE É BARATO. Medido: rodar os testes de um módulo leva ~2s,
então mutar as chamadas de uma função e rodar os testes de cada mutante cabe
no laço de quem está corrigindo — que é o único momento em que a resposta muda
alguma coisa.

⚠️ ELE NUNCA DEIXA O ARQUIVO MUTADO PARA TRÁS. O original é restaurado no
`finally`, inclusive quando o pytest é interrompido — um script de mutação que
falha e deixa o código quebrado é pior que nenhum.
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import subprocess
import sys

#: Quanto tempo um alvo pode tomar antes de ser abandonado. Um mutante que faz
#: a suíte travar não pode travar o script junto.
_TIMEOUT_S = 900

#: Chamadas que não são DECISÕES do produto. Mutar `len()` produz um relatório
#: de dez linhas onde nove são encanamento, e um relatório que ninguém lê é
#: igual a não ter relatório. Não é uma lista de exceções do domínio — são
#: builtins, então ela não cresce com o app nem com o idioma.
_ENCANAMENTO = frozenset({
    "len", "type", "str", "int", "float", "bool", "list", "dict", "set",
    "tuple", "sorted", "sum", "min", "max", "abs", "round", "range",
    "enumerate", "zip", "any", "all", "isinstance", "getattr", "setattr",
    "hasattr", "print", "repr", "format", "join", "split", "strip", "lower",
    "upper", "append", "extend", "add", "update", "get", "keys", "values",
    "items", "copy", "pop", "discard", "setdefault",
})


def _chamadas(fonte: str, funcao: str) -> list[tuple[int, int, str]]:
    """`(linha, coluna, nome)` de cada chamada DENTRO de `funcao`.

    Pela ÁRVORE e não por texto: um `grep` não distingue código de comentário,
    e neste repo os comentários citam justamente os nomes que a correção
    introduziu — é o defeito que este script existe para pegar.
    """
    try:
        arvore = ast.parse(fonte)
    except SyntaxError:
        return []
    alvo = None
    for no in ast.walk(arvore):
        if isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef) and no.name == funcao:
            alvo = no
            break
    if alvo is None:
        return []
    fora: list[tuple[int, int, str]] = []
    for no in ast.walk(alvo):
        if not isinstance(no, ast.Call):
            continue
        nome = getattr(no.func, "attr", None) or getattr(no.func, "id", None)
        if nome and not nome.startswith("_" * 2) and nome not in _ENCANAMENTO:
            fora.append((no.lineno, no.col_offset, nome))
    return fora


class _Neutraliza(ast.NodeTransformer):
    """Troca UMA chamada por um literal inerte, preservando a sintaxe.

    ⚠️ NÃO É APAGAR A LINHA, e a primeira versão deste script era assim — ela
    pulava `if t == titulo and identity.mesmo_ato(a, b):`, que é exatamente a
    forma das correções mais importantes: a chamada mora DENTRO de uma
    expressão. Pular o caso difícil e relatar "todos morreram" seria um verde
    falso, que é pior que não medir.

    `False` é o neutro certo para uma chamada usada como condição — é o que
    "esta regra nunca dispara" significa. Para uma chamada usada por valor, o
    resultado é um TypeError que os testes pegam igual.
    """

    def __init__(self, lineno: int, col: int) -> None:
        self.lineno = lineno
        self.col = col
        self.trocou = False

    def visit_Call(self, no: ast.Call) -> ast.AST:  # noqa: N802 - API do ast
        self.generic_visit(no)
        if no.lineno == self.lineno and no.col_offset == self.col:
            self.trocou = True
            return ast.copy_location(ast.Constant(value=False), no)
        return no


def _mutantes(fonte: str, alvos: list[tuple[int, int, str]]) -> list[tuple[str, str]]:
    """Um mutante por chamada, neutralizada NA ÁRVORE.

    ⚠️ A MUTAÇÃO É A MAIS CRUA POSSÍVEL de propósito. O objetivo não é imitar um
    bug plausível — é responder "algum teste depende disto?". Uma mutação
    sofisticada que ninguém entende produz um relatório que ninguém acredita.
    """
    fora: list[tuple[str, str]] = []
    for lineno, col, nome in alvos:
        arvore = ast.parse(fonte)
        t = _Neutraliza(lineno, col)
        novo = t.visit(arvore)
        if not t.trocou:
            continue
        ast.fix_missing_locations(novo)
        fora.append((f"linha {lineno}: {nome}()", ast.unparse(novo)))
    return fora


def _roda(testes: list[str]) -> bool:
    """True quando a suíte passa (ou seja: o mutante SOBREVIVEU)."""
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x", *testes],
        capture_output=True, text=True, timeout=_TIMEOUT_S,
    )
    return r.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Apaga cada chamada de uma função e vê se algum teste fica vermelho.",
    )
    ap.add_argument("arquivo", help="o módulo a mutar, ex: src/hearqa_ai/home/radio.py")
    ap.add_argument("funcao", help="a função cujas chamadas serão apagadas")
    ap.add_argument("testes", nargs="+", help="quais testes rodar por mutante")
    ap.add_argument("--so", default="", metavar="NOME",
                    help="mutar só as chamadas com este nome")
    # ⚠️ O RESTO VAI PARA O PYTEST. Sem isto não dá para mutar contra um
    # subconjunto (`-k`), e o subconjunto é o que torna o laço barato o
    # suficiente para alguém rodar durante a correção.
    args, do_pytest = ap.parse_known_args()

    caminho = pathlib.Path(args.arquivo)
    original = caminho.read_text(encoding="utf-8")
    alvos = _chamadas(original, args.funcao)
    if args.so:
        alvos = [a for a in alvos if a[2] == args.so]
    if not alvos:
        print(f"nenhuma chamada em `{args.funcao}`"
              f"{f' com o nome `{args.so}`' if args.so else ''}.", file=sys.stderr)
        return 2

    print(f"\n{len(alvos)} chamada(s) em `{args.funcao}` — mutando uma a uma\n",
          file=sys.stderr)
    sobreviventes: list[str] = []
    rodados = 0
    try:
        for rotulo, texto in _mutantes(original, alvos):
            rodados += 1
            caminho.write_text(texto, encoding="utf-8")
            if _roda([*args.testes, *do_pytest]):
                sobreviventes.append(rotulo)
                print(f"  ⚠️ SOBREVIVEU  {rotulo}", file=sys.stderr)
            else:
                print(f"  ✓ morreu      {rotulo}", file=sys.stderr)
    finally:
        # ⚠️ SEMPRE, inclusive em Ctrl+C: deixar o arquivo mutado transformaria
        # um script de verificação na causa do próximo bug.
        caminho.write_text(original, encoding="utf-8")

    print(file=sys.stderr)
    if sobreviventes:
        print(f"⚠️ {len(sobreviventes)} mutante(s) SOBREVIVERAM — o conserto nao "
              f"esta preso por teste nenhum:", file=sys.stderr)
        for s in sobreviventes:
            print(f"   {s}", file=sys.stderr)
        print("\nAncore por AST no PONTO DE CHAMADA, nao por texto da fonte "
              "(um `in src` passa com a chamada apagada: o nome fica no "
              "comentario).", file=sys.stderr)
        return 1
    if not rodados:
        # ⚠️ NUNCA DECLARE VITÓRIA SEM TER RODADO NADA. A primeira versão deste
        # script pulava a chamada difícil e imprimia "todos morreram" — um
        # verde falso, que é o defeito que ele existe para pegar.
        print("nenhum mutante pode ser construido — NADA foi verificado.",
              file=sys.stderr)
        return 2
    print(f"todos os {rodados} mutantes morreram — as chamadas estao presas.",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
