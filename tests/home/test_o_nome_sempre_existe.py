"""Nenhum nome é LIDO num caminho onde ele pode não ter sido ligado.

POR QUE ISTE ARQUIVO EXISTE — TRÊS OCORRÊNCIAS EM UMA SESSÃO
=============================================================
A mesma família de defeito apareceu três vezes em 2026-11-01, e todas as três
escaparam de 1.800+ testes verdes:

1. `_do_pool_guardado`: `fame = await fame.cached_fame_tables(fresh)` — o `=`
   tornou `fame` local em TODO o corpo, e as leituras do módulo abaixo
   levantavam `UnboundLocalError`. Vivia no caminho QUENTE desde 2026-09-15.

2. `build_radio_batch`: `alvos_pedidos` era ligado só dentro de
   `if pode_gastar(...) and genre and seeds`, e lido fora. Eu mesmo introduzi
   nesta sessão; dois testes pegaram, por acaso.

3. `_seeds_do_gap`: quatro `return`, e eu atualizei três.

⚠️ O QUE AS TRÊS TÊM EM COMUM é o que torna um teste normal cego a elas: o
código está SINTATICAMENTE correto, o import existe, a suíte compila, e a falha
só acontece no caminho que os testes não percorrem. `UnboundLocalError` não é
pego por tipo nem por lint — é pego por EXECUÇÃO daquele ramo, ou por análise
de fluxo.

⚠️ E É POR ISSO QUE ESTE TESTE É DE FLUXO, NÃO DE EXECUÇÃO. Cobrir todos os
ramos de `radio.py` (4.200 linhas, 45% de cobertura) exigiria dezenas de
fixtures contra banco e provedor. A análise de fluxo custa milissegundos e pega
a classe inteira, inclusive nos ramos que nenhum teste alcança — que é
exatamente onde esses três viviam.

O QUE ELE PROCURA
=================
Para cada função: um nome que seja LIDO no corpo, ATRIBUÍDO apenas dentro de um
bloco condicional (`if`/`for`/`try`/`with`), e que não tenha uma ligação
incondicional antes da leitura. É o padrão exato dos casos 1 e 2.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_HOME = pathlib.Path(__file__).resolve().parents[2] / "src/hearqa_ai/home"

_VARRIDOS = [
    "radio.py",
    "ordenacao.py",
    "fila.py",
    "discovery/plan.py",
    "discovery/station_pool.py",
    "discovery/song_store.py",
    "discovery/fame.py",
    "discovery/sementes.py",
]


def _ligacoes_condicionais(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Nomes ligados SÓ dentro de bloco condicional, nunca no nível da função.

    ⚠️ ANINHADAS FICAM DE FORA. Uma função interna tem escopo próprio, e a
    ligação dela não diz nada sobre a externa — contá-la daria falso positivo
    em todo closure.
    """
    internas = {
        id(n)
        for filho in ast.walk(fn)
        if isinstance(filho, (ast.FunctionDef, ast.AsyncFunctionDef))
        and filho is not fn
        for n in ast.walk(filho)
    }

    no_topo: set[str] = set()
    for no in fn.body:  # só o nível direto do corpo
        for alvo in ast.walk(no):
            if (
                isinstance(alvo, ast.Name)
                and isinstance(alvo.ctx, ast.Store)
                and id(alvo) not in internas
                and _no_nivel_da_funcao(fn, alvo)
            ):
                no_topo.add(alvo.id)

    condicionais: set[str] = set()
    garantidos: set[str] = set()
    for no in ast.walk(fn):
        if id(no) in internas:
            continue
        if not isinstance(no, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            continue

        # ⚠️ UM `if/else` QUE LIGA NOS DOIS RAMOS É GARANTIDO, e sem esta
        # distinção a varredura acusava código correto. MEDIDO: `scores`,
        # `demoted`, `universo` e `shortlist` em `_ordered`/`_ranked` são
        # ligados no `if` E no `else` — seguros, e eram 11 dos 16 achados.
        #
        # Uma catraca que grita em caso legítimo é desligada na primeira
        # semana, e aí ela não protege nem os casos reais.
        if isinstance(no, ast.If) and no.orelse:
            def _ligados(corpo: list[ast.stmt]) -> set[str]:
                return {
                    f.id
                    for s in corpo
                    for f in ast.walk(s)
                    if isinstance(f, ast.Name)
                    and isinstance(f.ctx, ast.Store)
                    and id(f) not in internas
                }

            garantidos |= _ligados(no.body) & _ligados(no.orelse)

        for filho in ast.walk(no):
            if (
                isinstance(filho, ast.Name)
                and isinstance(filho.ctx, ast.Store)
                and id(filho) not in internas
            ):
                condicionais.add(filho.id)
    return condicionais - no_topo - garantidos


def _no_nivel_da_funcao(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, alvo: ast.Name
) -> bool:
    """O `Store` está no corpo direto, fora de if/for/try/while?"""
    for no in fn.body:
        if isinstance(no, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            continue
        for filho in ast.walk(no):
            if filho is alvo:
                return True
    return False


def _lidos_fora_do_bloco(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, nomes: set[str]
) -> list[str]:
    """Dos nomes dados, os que são LIDOS no nível direto do corpo.

    Ler no nível direto significa que o caminho que não entrou no bloco chega
    à leitura com o nome sem ligação.
    """
    internas = {
        id(n)
        for filho in ast.walk(fn)
        if isinstance(filho, (ast.FunctionDef, ast.AsyncFunctionDef))
        and filho is not fn
        for n in ast.walk(filho)
    }
    achados: list[str] = []
    for no in fn.body:
        if isinstance(no, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            continue
        for filho in ast.walk(no):
            if (
                isinstance(filho, ast.Name)
                and isinstance(filho.ctx, ast.Load)
                and filho.id in nomes
                and id(filho) not in internas
            ):
                achados.append(f"`{filho.id}` lido na linha {filho.lineno}")
    return achados


def _suspeitas(arquivo: pathlib.Path) -> list[str]:
    arv = ast.parse(arquivo.read_text(encoding="utf-8"))
    fora: list[str] = []
    for no in ast.walk(arv):
        if not isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        cond = _ligacoes_condicionais(no)
        if not cond:
            continue
        for achado in _lidos_fora_do_bloco(no, cond):
            fora.append(f"{no.name}: {achado}")
    return fora


class TestNenhumNomeELidoSemLigacaoGarantida:
    @pytest.mark.parametrize("nome", _VARRIDOS, ids=lambda s: s.replace("/", "_"))
    def test_sem_ligacao_condicional_lida_fora(self, nome: str) -> None:
        suspeitas = _suspeitas(_HOME / nome)
        assert not suspeitas, (
            f"{nome} lê nomes que podem não ter sido ligados:\n  "
            + "\n  ".join(suspeitas)
            + "\n\nO caminho que não entra no bloco chega à leitura com o nome "
            "solto -> `UnboundLocalError` em produção, no ramo que nenhum teste "
            "percorre. Declare o nome ANTES do bloco com o valor de abstenção "
            "(`None`), como `cobertura` e `faltam_famosos` já fazem."
        )

    def test_os_arquivos_existem(self) -> None:
        for nome in _VARRIDOS:
            assert (_HOME / nome).is_file(), f"{nome} não existe mais"

    def test_a_varredura_PEGA_o_padrao_dos_tres_defeitos(self, tmp_path) -> None:
        """Reconstrói o caso 2 (o meu) e exige que a varredura o encontre."""
        falso = tmp_path / "f.py"
        falso.write_text(
            "def f(cond):\n"
            "    if cond:\n"
            "        valor = 1\n"
            "    return valor\n",
            encoding="utf-8",
        )
        achados = _suspeitas(falso)
        assert any("valor" in a for a in achados), (
            "a varredura não achou o nome ligado só dentro do `if` e lido fora"
        )

    def test_a_declaracao_ANTES_do_bloco_nao_e_acusada(self, tmp_path) -> None:
        """O conserto correto tem de passar — senão a catraca é desligada."""
        ok = tmp_path / "ok.py"
        ok.write_text(
            "def f(cond):\n"
            "    valor = None\n"
            "    if cond:\n"
            "        valor = 1\n"
            "    return valor\n",
            encoding="utf-8",
        )
        assert _suspeitas(ok) == []

    def test_a_ligacao_da_externa_nao_acusa_a_aninhada(self, tmp_path) -> None:
        """⚠️ Funções aninhadas têm escopo próprio: contar as ligações delas na
        EXTERNA acusaria todo closure.

        ⚠️ E A PRIMEIRA VERSÃO DESTE TESTE ESTAVA ERRADA, não a varredura. Ela
        usava `for x in itens: achou = x` / `return achou` dentro da aninhada e
        esperava silêncio — mas isso é um defeito DE VERDADE: com `itens`
        vazio, `achou` nunca liga. A varredura acusou, e estava certa.
        """
        ok = tmp_path / "c.py"
        ok.write_text(
            "def f(itens):\n"
            "    total = 0\n"
            "    def g():\n"
            "        parcial = 0\n"
            "        for x in itens:\n"
            "            parcial += x\n"
            "        return parcial\n"
            "    return g, total\n",
            encoding="utf-8",
        )
        assert _suspeitas(ok) == []

    def test_o_for_sem_valor_inicial_E_acusado(self, tmp_path) -> None:
        """O caso que a versão anterior deste arquivo deixava passar: um `for`
        que pode não iterar deixa o nome solto. É defeito, não falso positivo.
        """
        falso = tmp_path / "d.py"
        falso.write_text(
            "def f(itens):\n"
            "    for x in itens:\n"
            "        achou = x\n"
            "    return achou\n",
            encoding="utf-8",
        )
        assert any("achou" in a for a in _suspeitas(falso))

    def test_if_else_que_liga_nos_DOIS_ramos_e_seguro(self, tmp_path) -> None:
        """⚠️ 11 DOS 16 PRIMEIROS ACHADOS ERAM ISTO, e acusá-los faria a
        catraca ser desligada: `scores`/`demoted`/`universo`/`shortlist` em
        `_ordered` e `_ranked` são ligados no `if` E no `else`."""
        ok = tmp_path / "e.py"
        ok.write_text(
            "def f(cond):\n"
            "    if cond:\n"
            "        valor = 1\n"
            "    else:\n"
            "        valor = 2\n"
            "    return valor\n",
            encoding="utf-8",
        )
        assert _suspeitas(ok) == []
