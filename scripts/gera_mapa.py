"""Gera `docs/mapa/index.html` a partir de `caixas.csv` + `fluxo.mmd` + `template.html`.

O CSV é o que a IA lê; o HTML é o mesmo mapa para o fundador. Um só vocabulário
(os ids das caixas) liga os dois ao código: cada caixa clicável leva à sua linha,
cada linha leva às funções, e `tests/docs/test_o_mapa_bate_com_o_codigo.py`
garante que nada dos três apodrece em separado.

Só biblioteca padrão — este script não pode depender do pacote para rodar.

    python scripts/gera_mapa.py          # escreve docs/mapa/index.html
    python scripts/gera_mapa.py --check  # sai 1 se o index.html do disco diverge
"""

from __future__ import annotations

import argparse
import csv
import html
import pathlib
import re
import sys

RAIZ = pathlib.Path(__file__).resolve().parents[1]
MAPA = RAIZ / "docs" / "mapa"
CSV = MAPA / "caixas.csv"
MMD = MAPA / "fluxo.mmd"
TEMPLATE = MAPA / "template.html"
INDEX = MAPA / "index.html"

COLUNAS = [
    "id", "caixa_no_fluxo", "nome", "ator", "decide", "quando",
    "sintoma", "funcoes", "eventos", "medidas", "rastro",
]

# Um nó do mermaid é um id seguido da abertura da forma — `A([`, `Q1{`, `R[(`.
_NO = re.compile(r"^\s*([A-Za-z][A-Za-z0-9]*)\s*[\[\(\{]")
# Os dois lados de uma seta também nomeiam nós, com ou sem rótulo no meio.
_SETA = re.compile(r"-->(?:\|[^|]*\|)?")

_CLASSE_DO_ATOR = {
    "Last.fm": "a-lastfm", "LLM": "a-llm", "YouTube": "a-yt",
    "banco": "a-banco", "app": "a-app", "ouvinte": "a-ouvinte",
}


def ids_do_mermaid(texto: str) -> set[str]:
    """Todo id de nó do desenho — definido com forma ou citado numa seta.

    Linhas de `classDef`, `class` e `%%{init}` não nomeiam nós e ficam de fora.
    """
    ids: set[str] = set()
    for linha in texto.splitlines():
        s = linha.strip()
        if not s or s.startswith(("%%", "classDef", "class ", "flowchart", "click")):
            continue
        m = _NO.match(s)
        if m:
            ids.add(m.group(1))
        if "-->" in s:
            for lado in _SETA.split(s):
                m = re.match(r"\s*([A-Za-z][A-Za-z0-9]*)", lado)
                if m:
                    ids.add(m.group(1))
    return ids


def le_caixas(caminho: pathlib.Path = CSV) -> list[dict[str, str]]:
    with caminho.open(encoding="utf-8", newline="") as f:
        leitor = csv.DictReader(f)
        if leitor.fieldnames != COLUNAS:
            raise SystemExit(
                f"{caminho.name}: colunas {leitor.fieldnames} != {COLUNAS}"
            )
        return [{k: (v or "").strip() for k, v in linha.items()} for linha in leitor]


def _escrevem_no_banco(caixas: list[dict[str, str]]) -> set[str]:
    """Caixas que decidem o ESTOQUE, não a visita.

    A distinção que o conserto usa: o que estas caixas gravam vale para todos
    os ouvintes e não tem prazo de validade, então um defeito aqui não se
    conserta mexendo numa caixa de leitura — três correções de ordenação foram
    revertidas exatamente assim. No desenho elas ganham borda grossa.
    """
    return {
        c["caixa_no_fluxo"]
        for c in caixas
        if "escrita no banco" in c["quando"]
    }


def _pula_na_primeira_visita(caixas: list[dict[str, str]]) -> set[str]:
    """Caixas que a 1ª música NÃO atravessa: toda linha da caixa tem `quando`
    preenchido e nenhuma menciona a 1ª visita."""
    por_caixa: dict[str, list[str]] = {}
    for c in caixas:
        por_caixa.setdefault(c["caixa_no_fluxo"], []).append(c["quando"])
    return {
        cx for cx, quandos in por_caixa.items()
        if all(q for q in quandos) and not any("1ª visita" in q for q in quandos)
    }


def mermaid_final(caixas: list[dict[str, str]], mmd: str) -> str:
    """O desenho + os `click` + a classe das caixas puladas.

    ⚠️ SÓ IDS QUE EXISTEM NO DESENHO entram em `click` e em `class`: um id órfão
    numa linha `class` faz o mermaid não renderizar NADA, em silêncio — já
    aconteceu duas vezes. Nada do CSV entra no mermaid além do id.
    """
    ids = ids_do_mermaid(mmd)
    no_fluxo = sorted({c["caixa_no_fluxo"] for c in caixas} & ids)
    linhas = [mmd.rstrip("\n"), ""]
    for cx in no_fluxo:
        linhas.append(f'    click {cx} href "#caixa-{cx}"')
    puladas = sorted(_pula_na_primeira_visita(caixas) & ids)
    if puladas:
        linhas.append("    classDef pulada stroke-dasharray:6 4")
        linhas.append(f"    class {','.join(puladas)} pulada")
    # ⚠️ SÓ `stroke-width`, E A RAZÃO É QUE AS CLASSES SE ACUMULAM. O mermaid
    # empilha as classes de um nó (`fluxo.mmd` já dá `caro` a Y2 e o gerador
    # soma `pulada` em cima), e o último `classDef` vence por ATRIBUTO. Mexer
    # em `stroke-dasharray` aqui apagaria o tracejado de quem é as duas coisas.
    escrevem = sorted(_escrevem_no_banco(caixas) & ids)
    if escrevem:
        linhas.append("    classDef escrita stroke-width:3px")
        linhas.append(f"    class {','.join(escrevem)} escrita")
    return "\n".join(linhas) + "\n"


def _badge(ator: str) -> str:
    classe = _CLASSE_DO_ATOR.get(ator, "a-app")
    return f'<span class="ator {classe}">{html.escape(ator)}</span>'


def _links_de_funcoes(funcoes: str) -> str:
    partes = [p.strip() for p in funcoes.split(";") if p.strip()]
    saida = []
    for p in partes:
        arquivo, _, nome = p.partition(":")
        href = html.escape(f"../../src/hearqa_ai/{arquivo}")
        saida.append(f'<a href="{href}">{html.escape(arquivo)}:{html.escape(nome)}</a>')
    return "".join(saida) or "—"


def tabela_das_caixas(caixas: list[dict[str, str]]) -> str:
    linhas = [
        '  <div class="tabela-wrap caixas">',
        "    <table>",
        "      <thead>",
        "        <tr>",
        "          <th>caixa</th>",
        "          <th>o que decide</th>",
        "          <th>quando roda</th>",
        "          <th>função no código</th>",
        "          <th>medido</th>",
        "        </tr>",
        "      </thead>",
        "      <tbody>",
    ]
    for c in caixas:
        sub = c["id"] != c["caixa_no_fluxo"]
        classe = ' class="sub"' if sub else ""
        linhas += [
            f'        <tr id="caixa-{html.escape(c["id"])}"{classe}>',
            f'          <td class="caixa"><span class="id">{html.escape(c["id"])}</span>'
            f'{_badge(c["ator"])}{html.escape(c["nome"])}</td>',
            f'          <td class="decide">{html.escape(c["decide"])}</td>',
            f'          <td class="quando">{html.escape(c["quando"]) or "—"}</td>',
            f'          <td class="mono">{_links_de_funcoes(c["funcoes"])}</td>',
            f'          <td class="medido">{html.escape(c["medidas"]) or "—"}</td>',
            "        </tr>",
        ]
    linhas += ["      </tbody>", "    </table>", "  </div>"]
    return "\n".join(linhas)


def lista_de_sintomas(caixas: list[dict[str, str]]) -> str:
    linhas = ['    <div class="sint">']
    for c in caixas:
        if not c["sintoma"]:
            continue
        linhas += [
            '      <div class="sintoma">',
            f'        <p class="sintoma-q">{html.escape(c["sintoma"])}</p>',
            f'        <p class="sintoma-a">→ caixa <a href="#caixa-{html.escape(c["id"])}">'
            f'<b>{html.escape(c["id"])}</b> · {html.escape(c["nome"])}</a>'
            f' &nbsp;·&nbsp; quem faz: {html.escape(c["ator"])}</p>',
            "      </div>",
        ]
    linhas.append("    </div>")
    return "\n".join(linhas)


def gera(
    csv_path: pathlib.Path = CSV,
    mmd_path: pathlib.Path = MMD,
    template_path: pathlib.Path = TEMPLATE,
) -> str:
    caixas = le_caixas(csv_path)
    mmd = mmd_path.read_text(encoding="utf-8")
    template = template_path.read_text(encoding="utf-8")
    for marcador in ("<!--@@FLUXO@@-->", "<!--@@CAIXAS@@-->", "<!--@@SINTOMAS@@-->"):
        if template.count(marcador) != 1:
            raise SystemExit(f"{template_path.name}: esperava 1× {marcador}")
    fluxo = (
        '  <figure class="diagrama">\n<pre class="mermaid">\n'
        + mermaid_final(caixas, mmd)
        + "</pre>\n  </figure>"
    )
    return (
        template.replace("<!--@@FLUXO@@-->", fluxo)
        .replace("<!--@@CAIXAS@@-->", tabela_das_caixas(caixas))
        .replace("<!--@@SINTOMAS@@-->", lista_de_sintomas(caixas))
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Gera docs/mapa/index.html a partir de caixas.csv + fluxo.mmd + template.html"
    )
    ap.add_argument("--check", action="store_true",
                    help="não escreve; sai 1 se o index.html do disco diverge")
    args = ap.parse_args(argv)
    novo = gera()
    if args.check:
        atual = INDEX.read_text(encoding="utf-8") if INDEX.exists() else ""
        if atual != novo:
            print(f"{INDEX.relative_to(RAIZ)} está desatualizado — rode scripts/gera_mapa.py")
            return 1
        print(f"{INDEX.relative_to(RAIZ)} em dia")
        return 0
    INDEX.write_text(novo, encoding="utf-8")
    print(f"escrito {INDEX.relative_to(RAIZ)} ({len(novo):,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
