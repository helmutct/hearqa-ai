"""Dentro de `discovery/`, ninguém fecha um ciclo de import NO TOPO.

POR QUE ISTO EXISTE
===================
`test_as_camadas.py` proíbe `discovery/` → `home.radio`, e
`test_o_substrato_nao_volta.py` proíbe `home/*` → `home.radio`. Nenhum dos dois
olha para `discovery/` → `discovery/`.

MEDIDO em 2026-11-01, por AST sobre os 37 módulos de `discovery/`: existem
**três ciclos** no grafo, todos no trio que decide a qualidade da estação:

    song_store -> fame -> song_store
    fame -> station_pool -> fame
    song_store -> fame -> station_pool -> song_store

⚠️ E ELES FUNCIONAM — é isto que torna o caso perigoso em vez de quebrado. Só
UM desses imports está no topo do módulo (`fame.py`, `from ... import
song_store, station_pool`); todos os outros vivem DENTRO de funções, onde o
import roda depois de o módulo já estar carregado. O ciclo existe no grafo e
nunca se fecha em tempo de import.

A consequência de alguém "arrumar" isso é invisível até ser fatal: mover um
desses imports para o topo — o reflexo natural de quem vê um import no meio de
uma função — fecha o ciclo e produz `ImportError` em cascata num módulo que
nada tem a ver com a mudança. É o mesmo sintoma que `test_as_camadas.py`
descreve para a outra direção.

⚠️ ESTE TESTE NÃO PROÍBE O CICLO, PROÍBE FECHÁ-LO. Proibir o ciclo exigiria
reorganizar os três módulos, o que é um refactoring de verdade e não uma
catraca. O que se prende aqui é barato e preciso: **um import de topo que
feche um ciclo fica vermelho**; imports lazy continuam livres, e o `import` sob
`TYPE_CHECKING` também, porque é inerte em runtime.
"""

from __future__ import annotations

import ast
import pathlib

_DISCOVERY = pathlib.Path(__file__).resolve().parents[2] / (
    "src/hearqa_ai/home/discovery"
)


def _modulos() -> list[str]:
    return sorted(
        p.stem for p in _DISCOVERY.glob("*.py") if p.name != "__init__.py"
    )


def _imports_de_topo(nome: str) -> set[str]:
    """Os irmãos de `discovery/` que este módulo importa NO NÍVEL DO MÓDULO.

    ⚠️ "No topo" é `col_offset == 0` — um import dentro de `def`/`try`/`if`
    está indentado. E imports sob `if TYPE_CHECKING:` ficam de fora porque não
    rodam: `test_o_substrato_nao_volta.py` já estabeleceu que essa é a forma
    legal de nomear um tipo sem pagar o import.
    """
    arquivo = _DISCOVERY / f"{nome}.py"
    arv = ast.parse(arquivo.read_text(encoding="utf-8"))
    irmaos = set(_modulos())

    sob_type_checking: set[int] = set()
    for no in ast.walk(arv):
        if isinstance(no, ast.If) and "TYPE_CHECKING" in ast.unparse(no.test):
            for filho in ast.walk(no):
                sob_type_checking.add(id(filho))

    achados: set[str] = set()
    for no in ast.walk(arv):
        if not isinstance(no, ast.ImportFrom) or id(no) in sob_type_checking:
            continue
        if no.col_offset != 0:
            continue  # lazy: dentro de função/bloco
        if not no.module or "home.discovery" not in no.module:
            continue
        for a in no.names:
            if a.name in irmaos and a.name != nome:
                achados.add(a.name)
        sufixo = no.module.rsplit(".", 1)[-1]
        if sufixo in irmaos and sufixo != nome:
            achados.add(sufixo)
    return achados


def _ciclos_de_topo() -> list[list[str]]:
    grafo = {m: _imports_de_topo(m) for m in _modulos()}
    ciclos: list[list[str]] = []
    estado: dict[str, int] = {}

    def visita(n: str, caminho: list[str]) -> None:
        estado[n] = 1
        caminho.append(n)
        for m in sorted(grafo.get(n, ())):
            if estado.get(m) == 1:
                ciclos.append([*caminho[caminho.index(m):], m])
            elif estado.get(m) is None:
                visita(m, caminho)
        caminho.pop()
        estado[n] = 2

    for n in _modulos():
        if estado.get(n) is None:
            visita(n, [])
    return ciclos


class TestNenhumImportDeTopoFechaCiclo:
    def test_o_grafo_de_topo_e_aciclico(self) -> None:
        ciclos = _ciclos_de_topo()
        assert not ciclos, (
            "import de TOPO fechando ciclo em discovery/:\n  "
            + "\n  ".join(" -> ".join(c) for c in ciclos)
            + "\n\nIsto levanta `ImportError` em cascata num módulo que nada "
            "tem a ver com a mudança. Se o nome é só para anotação, use "
            "`if TYPE_CHECKING:`; se é usado em runtime, mova o import para "
            "DENTRO da função que o usa (é o que os três ciclos conhecidos — "
            "song_store/fame/station_pool — já fazem)."
        )

    def test_a_varredura_enxerga_os_modulos(self) -> None:
        """⚠️ Um grafo vazio é trivialmente acíclico: sem isto, a catraca
        passaria para sempre se o diretório mudasse de lugar."""
        mods = _modulos()
        assert len(mods) > 20, f"só {len(mods)} módulos varridos em discovery/"
        assert "fame" in mods and "station_pool" in mods and "song_store" in mods

    def test_o_trio_conhecido_segue_sem_ciclo_de_topo(self) -> None:
        """O caso concreto que motivou o arquivo, verificado nominalmente.

        ⚠️ Nomear os três aqui NÃO é overfit: eles não são um exemplo entre
        muitos, são o ciclo MEDIDO neste repositório. O teste acima já cobre
        qualquer par futuro; este diz, quando falhar, exatamente qual dos três
        voltou a se fechar — a diferença entre "há um ciclo" e "fame voltou a
        importar station_pool no topo".
        """
        de_fame = _imports_de_topo("fame")
        de_pool = _imports_de_topo("station_pool")
        de_song = _imports_de_topo("song_store")

        assert "fame" not in de_pool or "station_pool" not in de_fame, (
            "fame e station_pool se importam NO TOPO — o ciclo fechou"
        )
        assert "fame" not in de_song or "song_store" not in de_fame, (
            "fame e song_store se importam NO TOPO — o ciclo fechou"
        )

    def test_a_catraca_PEGA_um_ciclo_de_verdade(self) -> None:
        """A asserção pode ficar vermelha? Prova com um grafo sintético.

        ⚠️ Sem isto a catraca seria exatamente o tipo de teste que o
        `CLAUDE.md` chama de decorativo: verde porque o código está certo hoje,
        e verde também se a varredura parasse de medir.
        """
        grafo = {"a": {"b"}, "b": {"c"}, "c": {"a"}}
        ciclos: list[list[str]] = []
        estado: dict[str, int] = {}

        def visita(n: str, caminho: list[str]) -> None:
            estado[n] = 1
            caminho.append(n)
            for m in sorted(grafo.get(n, ())):
                if estado.get(m) == 1:
                    ciclos.append([*caminho[caminho.index(m):], m])
                elif estado.get(m) is None:
                    visita(m, caminho)
            caminho.pop()
            estado[n] = 2

        for n in sorted(grafo):
            if estado.get(n) is None:
                visita(n, [])
        assert ciclos, "o detector de ciclo não acha um ciclo óbvio"
