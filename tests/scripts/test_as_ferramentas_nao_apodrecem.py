"""A catraca de `scripts/`: o instrumento de diagnóstico não apodrece em silêncio.

POR QUE ISTO EXISTE
===================
`test_as_camadas.py` varre `discovery/*.py`; `test_o_substrato_nao_volta.py`
varre `home/*.py`. **Ninguém varria `scripts/`** — e é justamente ali que mora o
instrumento que diagnostica a estação (`why_station.py`, por trás do
`/hea-estacao`).

É o pior lugar possível para ficar sem rede: uma ferramenta de diagnóstico chama
funções INTERNAS por nome (`radio._quem_toca_hoje`), então todo refactoring a
quebra, e ela só é executada quando alguém já está investigando um problema —
quando a última coisa que se quer descobrir é que a régua está torta.

O QUE FOI MEDIDO, e é a razão deste arquivo (2026-11-01)
========================================================
Depois do refactoring que criou `home/ordenacao.py`, `home/fila.py` e
`discovery/sementes.py`, **4 dos 6 nomes** que o funil chamava em `radio` já não
existiam:

    radio._build_seed_set       -> discovery/sementes.build_seed_set (renomeado)
    radio._cached_fame_tables   -> discovery/fame
    radio._uma_vaga_por_musica  -> home/ordenacao
    radio._quem_toca_hoje       -> home/ordenacao

O `/hea-estacao` respondia `ESTAÇÃO 'SAMBA': não deu para medir`, e a suíte
inteira seguia verde. Custou uma sessão de diagnóstico artesanal: sem o funil,
cada degrau (índice, pool, fila) teve de ser reconstruído à mão, e cada
reconstrução é uma chance nova de medir a coisa errada.

⚠️ E O TESTE QUE DEVIA PEGAR ISSO PASSAVA — 10 verdes. Ver
`test_os_atalhos_rodam.py::test_o_script_RODA_sem_argumento`: ele exigia
`"funil de 1 semente" in saida`, e esse banner é impresso ANTES do crash. A
asserção era satisfeita pela própria falha.

⚠️ POR AST E CONTRA O MÓDULO DE VERDADE, nunca por texto. Um `grep` por
`radio.` acusaria os comentários (e `why_station.py` fala de `radio` em dezenas
deles);
e uma lista de nomes esperados escrita à mão seria só mais uma coisa para
divergir. Aqui o teste IMPORTA o módulo e pergunta `hasattr` — a mesma pergunta
que o Python fará em tempo de execução, feita antes do fundador.
"""

from __future__ import annotations

import ast
import importlib
import pathlib

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "scripts"


def _scripts() -> list[pathlib.Path]:
    return sorted(p for p in _SCRIPTS.glob("*.py") if p.name != "__init__.py")


def _modulos_locais(arv: ast.Module) -> dict[str, str]:
    """`{nome local: módulo do hearqa_ai}` para os imports deste arquivo.

    Cobre as três formas que os scripts usam de verdade:
    `import hearqa_ai.home.radio as radio`, `from hearqa_ai.home import radio` e
    `from hearqa_ai.home.discovery import station_pool as sp`.
    """
    locais: dict[str, str] = {}
    for no in ast.walk(arv):
        if isinstance(no, ast.ImportFrom) and no.module and "hearqa_ai" in no.module:
            for a in no.names:
                locais[a.asname or a.name] = f"{no.module}.{a.name}"
        elif isinstance(no, ast.Import):
            for a in no.names:
                if "hearqa_ai" in a.name:
                    locais[a.asname or a.name.split(".")[-1]] = a.name
    return locais


def _referencias_mortas(arquivo: pathlib.Path) -> list[str]:
    """`modulo.atributo` citados pelo script que o módulo não tem mais."""
    arv = ast.parse(arquivo.read_text(encoding="utf-8"))
    locais = _modulos_locais(arv)

    mortas: list[str] = []
    for no in ast.walk(arv):
        if not (
            isinstance(no, ast.Attribute)
            and isinstance(no.value, ast.Name)
            and no.value.id in locais
        ):
            continue
        caminho = locais[no.value.id]
        try:
            modulo = importlib.import_module(caminho)
        except Exception:
            # ⚠️ NÃO É FALHA: `from ... import Target` dá um nome local que é
            # uma CLASSE, não um módulo, e `Target.algo` é acesso legítimo a
            # atributo de classe. Só módulos importáveis são auditados aqui.
            continue
        if not hasattr(modulo, no.attr):
            mortas.append(f"linha {no.lineno}: {no.value.id}.{no.attr} (de {caminho})")
    return mortas


class TestNenhumaFerramentaChamaNomeQueNaoExiste:
    @pytest.mark.parametrize("script", _scripts(), ids=lambda p: p.name)
    def test_as_referencias_do_script_existem(
        self, script: pathlib.Path
    ) -> None:
        mortas = _referencias_mortas(script)
        assert not mortas, (
            f"{script.name} chama nomes que não existem mais:\n  "
            + "\n  ".join(mortas)
            + "\n\nUm refactoring moveu ou renomeou essas funções e a ferramenta "
            "ficou quebrada em silêncio. É o instrumento de DIAGNÓSTICO: ele só "
            "roda quando alguém já está investigando um problema, e descobrir "
            "ali que a régua está torta custa a sessão inteira."
        )

    def test_a_varredura_enxerga_mesmo_os_arquivos(self) -> None:
        """⚠️ Um `parametrize` sobre lista vazia passa sem provar nada — o modo
        clássico de uma catraca virar decoração."""
        nomes = {p.name for p in _scripts()}
        assert "rastro.py" in nomes, (
            f"rastro.py não foi varrido (achei {sorted(nomes)[:5]}…) — "
            "a ferramenta principal de diagnóstico ficou fora da catraca"
        )

    def test_a_catraca_PEGA_um_nome_morto_de_verdade(self, tmp_path) -> None:
        """⚠️ A ASSERÇÃO PODE FICAR VERMELHA? Esta é a prova.

        O `CLAUDE.md` avisa: uma versão de um doc deste repo descrevia um teste
        que comparava duas constantes derivadas uma da outra — tautologia, verde
        com o código quebrado. Então aqui se constrói o defeito de propósito e
        se exige que a varredura o encontre.
        """
        falso = tmp_path / "ferramenta_falsa.py"
        falso.write_text(
            "from hearqa_ai.home import radio\n"
            "x = radio._funcao_que_nunca_existiu()\n",
            encoding="utf-8",
        )
        achadas = _referencias_mortas(falso)
        assert any("_funcao_que_nunca_existiu" in m for m in achadas), (
            "a varredura não achou um nome inventado — ela não está medindo nada"
        )

    def test_um_nome_que_EXISTE_nao_e_acusado(self, tmp_path) -> None:
        """A outra metade: uma catraca que acusa tudo é tão inútil quanto uma
        que não acusa nada, e seria desligada na primeira semana."""
        ok = tmp_path / "ferramenta_boa.py"
        ok.write_text(
            "from hearqa_ai.home import radio\n"
            "x = radio.build_radio_batch\n",
            encoding="utf-8",
        )
        assert _referencias_mortas(ok) == []

    def test_comentario_que_fala_de_radio_nao_conta(self, tmp_path) -> None:
        """⚠️ POR QUE AST E NÃO `grep`. `why_station.py` menciona `radio.` em
        dezenas de comentários; uma varredura textual acusaria todos."""
        comentado = tmp_path / "so_comentario.py"
        comentado.write_text(
            "from hearqa_ai.home import radio\n"
            "# antes isto chamava radio._nome_antigo_que_sumiu()\n"
            '"""e a docstring tambem fala de radio._outro_sumido"""\n'
            "x = radio.build_radio_batch\n",
            encoding="utf-8",
        )
        assert _referencias_mortas(comentado) == []
