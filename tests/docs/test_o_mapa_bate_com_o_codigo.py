"""O mapa (`docs/mapa/caixas.csv`) não pode divergir do desenho nem do código.

Um vocabulário, três lugares: os ids das caixas vivem no `fluxo.mmd` (o
desenho), no `caixas.csv` (o que a IA lê) e no código (`passo("<id>", …)`, o
rastro). Se um dos três muda sozinho, o mapa mente — e um mapa que mente é pior
que nenhum, porque a próxima sessão vai confiar nele.

⚠️ TUDO LIDO DO DISCO por `pathlib`, nunca `inspect.getsource` de módulo: alguns
módulos deste pacote exportam um nome que sombreia o próprio módulo.

⚠️ COMPARAÇÃO LITERAL, sem regex nas asserções — o nome de um id aparece em
comentário antes de aparecer em código.
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
from typing import ClassVar

import pytest

_RAIZ = pathlib.Path(__file__).resolve().parents[2]
_MAPA = _RAIZ / "docs" / "mapa"
_SRC = _RAIZ / "src" / "hearqa_ai"


def _gera_mapa():
    spec = importlib.util.spec_from_file_location(
        "gera_mapa", _RAIZ / "scripts" / "gera_mapa.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def gera_mapa():
    return _gera_mapa()


@pytest.fixture(scope="module")
def caixas(gera_mapa) -> list[dict[str, str]]:
    return gera_mapa.le_caixas(_MAPA / "caixas.csv")


@pytest.fixture(scope="module")
def ids_do_desenho(gera_mapa) -> set[str]:
    return gera_mapa.ids_do_mermaid((_MAPA / "fluxo.mmd").read_text(encoding="utf-8"))


class TestODesenhoEOMapaSaoOMesmoConjunto:
    def test_toda_caixa_do_desenho_esta_no_csv_e_vice_versa(
        self, caixas, ids_do_desenho
    ) -> None:
        no_csv = {c["caixa_no_fluxo"] for c in caixas}
        so_no_desenho = sorted(ids_do_desenho - no_csv)
        so_no_csv = sorted(no_csv - ids_do_desenho)
        assert not so_no_desenho and not so_no_csv, (
            f"caixas só no desenho: {so_no_desenho}; só no CSV: {so_no_csv}. "
            "O desenho e o CSV têm de nomear exatamente as mesmas caixas — "
            "senão um `click` aponta para linha que não existe, ou uma linha "
            "descreve caixa que ninguém vê."
        )

    def test_toda_sub_linha_aponta_para_uma_caixa_do_desenho(
        self, caixas, ids_do_desenho
    ) -> None:
        for c in caixas:
            assert c["caixa_no_fluxo"] in ids_do_desenho, (
                f"a linha {c['id']!r} diz pertencer à caixa "
                f"{c['caixa_no_fluxo']!r}, que não está no desenho."
            )

    def test_os_ids_sao_unicos(self, caixas) -> None:
        ids = [c["id"] for c in caixas]
        repetidos = sorted({i for i in ids if ids.count(i) > 1})
        assert not repetidos, f"ids repetidos no CSV: {repetidos}"


def _funcoes_definidas(arquivo: pathlib.Path) -> set[str]:
    """`nome` para funções de módulo e `Classe.metodo` para métodos."""
    arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
    nomes: set[str] = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.ClassDef):
            for f in no.body:
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    nomes.add(f"{no.name}.{f.name}")
        elif isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)):
            nomes.add(no.name)
    return nomes


class TestTodaFuncaoCitadaExiste:
    def test_cada_arquivo_funcao_do_csv_existe_no_codigo(self, caixas) -> None:
        """⚠️ CITE POR CONTEÚDO, NUNCA POR LINHA — e conteúdo que não existe
        é a citação mais mentirosa de todas. Este teste é o que impede
        `funcoes` de virar o `router.py:597` que o CLAUDE.md registra ter
        apontado para uma linha VAZIA."""
        cache: dict[pathlib.Path, set[str]] = {}
        mortas: list[str] = []
        for c in caixas:
            for ref in filter(None, (p.strip() for p in c["funcoes"].split(";"))):
                arquivo, _, nome = ref.partition(":")
                caminho = _SRC / arquivo
                if not caminho.is_file():
                    mortas.append(f"{c['id']}: {ref} (arquivo não existe)")
                    continue
                if caminho not in cache:
                    cache[caminho] = _funcoes_definidas(caminho)
                if nome not in cache[caminho]:
                    mortas.append(f"{c['id']}: {ref}")
        assert not mortas, (
            "o CSV cita função que não existe no código:\n  " + "\n  ".join(mortas)
        )


def _ids_com_passo_no_codigo() -> set[str]:
    """Todo `passo("X", …)` / `passo_de_uma("X", …)` sob `src/hearqa_ai/home`,
    por AST. Um id que só aparece em comentário não conta — é o ponto."""
    ids: set[str] = set()
    for arquivo in (_SRC / "home").rglob("*.py"):
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            nome = getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            if nome not in {"passo", "passo_de_uma"}:
                continue
            # passo(funil, "X", …): o id é o SEGUNDO argumento posicional.
            if len(no.args) >= 2 and isinstance(no.args[1], ast.Constant) \
                    and isinstance(no.args[1].value, str):
                ids.add(no.args[1].value)
    return ids


class TestORastroEOMapaConcordam:
    def test_quem_promete_rastro_tem_passo_no_codigo(self, caixas) -> None:
        """`rastro=sim` no CSV ⇔ existe `passo("<id>", …)` no código."""
        prometidos = {c["id"] for c in caixas if c["rastro"] == "sim"}
        no_codigo = _ids_com_passo_no_codigo()
        sem_passo = sorted(prometidos - no_codigo)
        assert not sem_passo, (
            f"o CSV promete rastro para {sem_passo} e o código não tem "
            "`passo(...)` com esse id. Ou se liga o passo, ou se muda a coluna "
            "para 'não' — o mapa não pode prometer o que o rastro não entrega."
        )

    def test_nenhum_passo_usa_id_inventado(self, caixas) -> None:
        conhecidos = {c["id"] for c in caixas}
        inventados = sorted(_ids_com_passo_no_codigo() - conhecidos)
        assert not inventados, (
            f"há `passo(...)` no código com id que o CSV não conhece: "
            f"{inventados}. Todo degrau do rastro tem de ser uma caixa do mapa."
        )


def _sitios_de_passo_por_id() -> dict[str, int]:
    """Quantos `passo`/`passo_de_uma` existem no código, POR id de caixa."""
    contagem: dict[str, int] = {}
    for arquivo in (_SRC / "home").rglob("*.py"):
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            nome = getattr(no.func, "id", "") or getattr(no.func, "attr", "")
            if nome not in {"passo", "passo_de_uma"}:
                continue
            if len(no.args) >= 2 and isinstance(no.args[1], ast.Constant) \
                    and isinstance(no.args[1].value, str):
                contagem[no.args[1].value] = contagem.get(no.args[1].value, 0) + 1
    return contagem


class TestCadaSitioDoRastroEstaPreso:
    """⚠️ A LIÇÃO QUE O `mutar.py` ESCONDEU. Um id que aparece em dois
    sítios (O1 está em `admit`, em `_ordered` e no parcial) sobrevive à
    remoção de UM deles: o teste "o id existe no código" continua verde, e
    o `mutar.py` reportou "morreu" para uma mutação que, refeita à mão,
    deixou os 14 testes verdes. Esta contagem prende cada sítio, um a um.
    """

    #: Quantos sítios cada caixa tem no código. Mudar a instrumentação —
    #: tirar ou pôr um `passo` — é legítimo; este número só exige que a
    #: mudança seja DECLARADA aqui, junto com o CSV.
    SITIOS: ClassVar[dict[str, int]] = {
        # leitura
        "R": 1, "B1": 2, "B4": 2, "B5": 4, "B7": 1,
        "F1a": 2, "F1b": 3, "F1c": 2, "F1d": 1,
        # O1 ganhou DOIS sítios, os dois pela mesma razão — `_spaced` só
        # ESPAÇA, nunca limita, e esgotados os outros artistas a rotação volta
        # ao mesmo. Medido em `reggae`, 18 das 20 vagas eram de um artista só:
        #   4º  `_ordered` — o retorno do REFIL, que tinha o teto por CANÇÃO
        #       e não o por ARTISTA
        #   5º  `_completa_do_indice` — o que a PONTE traz do índice, que num
        #       banco raso é o catálogo inteiro de um artista
        "O1": 5, "O2": 2, "Z": 1,
        # escrita (N4/N5 têm um sítio na leitura e um no `_judge`)
        # B6 ganhou o 4º sítio: `_sem_as_de_outra_cena`, o juiz que pergunta
        # "esta faixa é da cena pedida?" — ver `shared/cena_do_artista.py`.
        "Y3": 1, "LB": 1, "B3": 4, "B6": 4, "N4": 2, "N5": 2,
    }

    def test_a_contagem_de_sitios_por_caixa(self) -> None:
        agora = _sitios_de_passo_por_id()
        assert agora == self.SITIOS, (
            "a instrumentação mudou. Diferença (caixa: no código / esperado): "
            + ", ".join(
                f"{k}: {agora.get(k, 0)}/{self.SITIOS.get(k, 0)}"
                for k in sorted(set(agora) | set(self.SITIOS))
                if agora.get(k, 0) != self.SITIOS.get(k, 0)
            )
            + ". Se foi de propósito, atualize SITIOS e a coluna `rastro` do CSV."
        )


class TestOHtmlEstaEmDia:
    def test_index_html_e_o_que_o_gerador_produz(self, gera_mapa) -> None:
        """O HTML é derivado; se alguém editou o CSV e esqueceu de gerar, o
        fundador lê um mapa velho. `scripts/gera_mapa.py` conserta."""
        esperado = gera_mapa.gera()
        atual = (_MAPA / "index.html").read_text(encoding="utf-8")
        assert atual == esperado, (
            "docs/mapa/index.html está desatualizado em relação a caixas.csv / "
            "fluxo.mmd / template.html — rode `python scripts/gera_mapa.py`."
        )

    def test_nenhum_id_orfao_nas_linhas_class_do_mermaid(self, gera_mapa, caixas) -> None:
        """⚠️ O MODO DE QUEBRA QUE JÁ ACONTECEU DUAS VEZES: um id numa linha
        `class` que não é nó faz o mermaid não desenhar NADA, em silêncio."""
        mmd = (_MAPA / "fluxo.mmd").read_text(encoding="utf-8")
        final = gera_mapa.mermaid_final(caixas, mmd)
        ids = gera_mapa.ids_do_mermaid(mmd)
        for linha in final.splitlines():
            s = linha.strip()
            if s.startswith("class "):
                for cx in s.split()[1].split(","):
                    assert cx in ids, f"`class` cita {cx!r}, que não é nó do desenho"
            if s.startswith("click "):
                assert s.split()[1] in ids, f"`click` cita nó inexistente: {s}"
