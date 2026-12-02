"""A ficha de uma caixa: o que ela decide, e QUEM MAIS depende dela.

POR QUE EXISTE
==============
O fundador: *"em que ponto do processo deu o erro, e se alterar ele traz
impacto bom ou ruim em outras buscas"*. Eu respondia isso de cabeça, e errei:
escrevi *"RISCO médio · são 100 buscas/dia"* — que é CUSTO, não alcance. O
alcance é contável: quem chama a função, e se ela decide o estoque de todos
(escrita) ou só esta visita (leitura).

Três correções de ordenação já foram revertidas por mexerem na seleção com o
defeito na escrita. Esta ficha existe para que essa distinção seja lida antes,
não descoberta depois.

    uv run python scripts/ficha.py LB        # zero cota, zero rede

⚠️ OS CHAMADORES SÃO CONTADOS PELO NOME, e a ficha diz isso. Duas guardas
tiram o ruído: o arquivo precisa importar o módulo, e `x.get(...)` só conta
quando `x` é o próprio módulo (medido: `get` dava 54 falsos sem a segunda).
Ainda assim é "pelo nome" — prometer precisão que não existe seria o mesmo
erro de antes.
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from relatorio import le_caixas

_SRC = Path(__file__).resolve().parents[1] / "src" / "hearqa_ai"


def _definidas(arquivo: Path) -> set[str]:
    """`nome` para função de módulo, `Classe.metodo` para método.

    Copiado de `tests/docs/test_o_mapa_bate_com_o_codigo.py` de propósito:
    `tests/docs` não é pacote importável, e um script não deve importar de
    `tests/` — a dependência correria na direção errada.
    """
    arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
    nomes: set[str] = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.ClassDef):
            for f in no.body:
                if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef):
                    nomes.add(f"{no.name}.{f.name}")
        elif isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef):
            nomes.add(no.name)
    return nomes


def _dono(arvore: ast.Module, lineno: int) -> str:
    """A função que contém esta linha — o nome do chamador."""
    melhor = "(nível do módulo)"
    for no in ast.walk(arvore):
        if (
            isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef)
            and no.lineno <= lineno <= (no.end_lineno or no.lineno)
        ):
            melhor = no.name
    return melhor


def _importa(arvore: ast.Module, modulo: str) -> bool:
    """Se este arquivo importa o módulo onde a função vive."""
    alvo = modulo.removesuffix(".py")
    for no in ast.walk(arvore):
        if (
            isinstance(no, ast.ImportFrom)
            and no.module
            and (no.module.endswith(alvo) or any(a.name == alvo for a in no.names))
        ):
            return True
        elif isinstance(no, ast.Import):
            if any(a.name.endswith(alvo) for a in no.names):
                return True
    return False


_ARVORES: dict[Path, ast.Module | None] = {}


def _arvore(caminho: Path) -> ast.Module | None:
    """A árvore deste arquivo, lida UMA vez.

    ⚠️ SEM O CACHE A FICHA VARRE `src/` UMA VEZ POR FUNÇÃO CITADA, e uma caixa
    cita até cinco: o teste levava 33s, que é tempo demais para uma ferramenta
    consultada no meio de uma investigação.
    """
    if caminho not in _ARVORES:
        try:
            _ARVORES[caminho] = ast.parse(caminho.read_text(encoding="utf-8"))
        except SyntaxError:
            _ARVORES[caminho] = None
    return _ARVORES[caminho]


def chamadores(arquivo_rel: str, funcao: str) -> list[str]:
    """`arquivo::função` de cada sítio que chama `funcao`, pelo nome.

    `funcao` pode ser `Classe.metodo`; a chamada é casada pelo nome nu
    (`admit`), que é o que aparece em `b.admit(...)`.
    """
    nu = funcao.split(".")[-1]
    modulo = Path(arquivo_rel).name
    fora: list[str] = []
    for caminho in sorted(_SRC.rglob("*.py")):
        arvore = _arvore(caminho)
        if arvore is None:
            continue
        mesmo = caminho.as_posix().endswith(arquivo_rel)
        if not mesmo and not _importa(arvore, modulo):
            continue
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            chamado = getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            if chamado != nu:
                continue
            # ⚠️ O NOME NU NÃO BASTA, E A GUARDA POR IMPORT TAMBÉM NÃO. Medido:
            # `get` aparecia 2.130 vezes nesta base (enrichment 250, discovery
            # 232, e 726 numa pasta que saiu em 2026-12),
            # e mesmo restrito aos arquivos que importam `station_pool` a ficha
            # trazia 54 "chamadores" — todos `dict.get`, nenhum do pool. Um
            # alcance cheio de ruído é pior que nenhum: parece informação.
            #
            # Então `x.get(...)` só conta quando `x` é o próprio módulo; a
            # chamada nua (`load(...)`, de um `from ... import load`) passa.
            if isinstance(no.func, ast.Attribute):
                dono_do_atributo = getattr(no.func.value, "id", "")
                if dono_do_atributo and dono_do_atributo != modulo.removesuffix(".py"):
                    continue
            dono = _dono(arvore, no.lineno)
            if dono == nu:  # recursão não é um dependente
                continue
            rotulo = f"{caminho.relative_to(_SRC).as_posix()}::{dono}"
            if rotulo not in fora:
                fora.append(rotulo)
    return fora


def ficha(cid: str) -> list[str]:
    caixas = le_caixas()
    linha = caixas.get(cid)
    if not linha:
        return [f"não existe caixa {cid!r} no mapa. Ids: {', '.join(sorted(caixas))}"]

    out = [
        f"{cid} · {linha['nome']}",
        "═" * 92,
        f"quem faz      {linha['ator']}",
        f"quando roda   {linha['quando'] or '—'}",
        "",
        f"decide        {linha['decide']}",
    ]
    if linha["sintoma"]:
        out += ["", f"sintoma       {linha['sintoma']}"]
    if linha["medidas"]:
        out += ["", f"medido        {linha['medidas']}"]

    # ⚠️ A DISTINÇÃO QUE O CONSERTO USA, e por isso ela vem antes das funções.
    # Uma caixa pode ser as duas coisas (Y3 e N5 rodam no refil E na escrita):
    # imprimir só uma faria o leitor concluir o contrário da outra.
    out += ["", "ALCANCE DE UMA MUDANÇA AQUI", "─" * 92]
    if "escrita no banco" in linha["quando"]:
        out.append("  ESCRITA · muda o estoque de TODOS os ouvintes, e o que já está")
        out.append("            salvo continua como está (o banco não tem prazo de validade)")
    if "refil" in linha["quando"] or "1ª visita" in linha["quando"]:
        out.append("  LEITURA · muda só o que esta visita monta, a partir do que já está salvo")
    if not linha["quando"]:
        out.append("  (o mapa não declara `quando` para esta caixa)")

    out += ["", "FUNÇÕES, E QUEM DEPENDE DELAS", "─" * 92]
    for ref in [f for f in linha["funcoes"].split(";") if f.strip()]:
        arquivo_rel, _, funcao = ref.strip().partition(":")
        caminho = _SRC / arquivo_rel
        existe = caminho.is_file() and funcao in _definidas(caminho)
        marca = "" if existe else "   (NÃO EXISTE MAIS — o mapa apodreceu)"
        quem = chamadores(arquivo_rel, funcao) if existe else []
        out.append(f"  {arquivo_rel} → {funcao}{marca}")
        if not quem:
            out.append("      nenhum chamador achado pelo nome")
        for q in quem:
            out.append(f"      ← {q}")
    out.append("")
    out.append("  (chamadores contados PELO NOME, nos arquivos que importam o módulo)")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="a ficha de uma caixa do mapa e o alcance dela")
    ap.add_argument("caixa", help="o id da caixa, ex.: LB")
    args = ap.parse_args(argv)
    linhas = ficha(args.caixa.strip())
    for linha in linhas:
        print(linha)
    return 1 if linhas and linhas[0].startswith("não existe") else 0


if __name__ == "__main__":
    sys.exit(main())
