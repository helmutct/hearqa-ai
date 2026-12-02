"""Os módulos de `home/` que são SUBSTRATO nunca importam `home.radio`.

⚠️ ESTE ARQUIVO EXISTE PORQUE A CATRACA TINHA UM BURACO DO TAMANHO DA COISA
QUE ELA PROTEGE. `test_as_camadas.py` varre `discovery/*.py` — 38 arquivos — e
**nunca olha para `home/*.py`**. Quando `home/fila.py` foi extraído de
`radio.py`, ele nasceu protegido por nada além da minha disciplina, e há outros
onze módulos irmãos na mesma situação.

A direção é a mesma de sempre: `radio` é o ORQUESTRADOR, conhece os outros; os
outros não podem conhecê-lo. Invertida, some a possibilidade de extrair
qualquer coisa de `radio.py` — e o sintoma não é erro claro, é `ImportError`
em cascata num módulo que nada tem a ver com a mudança.

⚠️ `TYPE_CHECKING` É A FORMA LEGAL, e o teste precisa saber disso. `fila.py`
anota `b: "_Batch"`, que é uma classe de `radio.py` — mas
`from __future__ import annotations` deixa a anotação como STRING nunca
avaliada, então o import vive sob `if TYPE_CHECKING:` e custa zero em runtime.
Provado: depois de `import fila`, `hearqa_ai.home.radio` NÃO está em
`sys.modules`. Proibir isso também tornaria o módulo pior (nome pendurado) sem
tornar nada mais seguro.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_HOME = pathlib.Path(__file__).resolve().parents[2] / "src/hearqa_ai/home"

#: Os módulos de `home/` que foram extraídos de `radio.py` ou que são substrato
#: dele. Um nome novo entra aqui quando sair do orquestrador.
_SUBSTRATO = ["fila.py", "ordenacao.py"]


def _imports_de_radio(arquivo: pathlib.Path) -> list[str]:
    """Os imports de `home.radio` em TEMPO DE EXECUÇÃO, por AST.

    ⚠️ POR AST E IGNORANDO `TYPE_CHECKING`: a palavra "radio" aparece em
    dezenas de comentários destes módulos — um `grep` acusaria todos — e o
    import sob `if TYPE_CHECKING:` é legal, então contá-lo daria vermelho na
    forma correta.
    """
    arv = ast.parse(arquivo.read_text(encoding="utf-8"))

    sob_type_checking: set[int] = set()
    for no in ast.walk(arv):
        if isinstance(no, ast.If):
            teste = ast.unparse(no.test)
            if "TYPE_CHECKING" in teste:
                for filho in ast.walk(no):
                    sob_type_checking.add(id(filho))

    achados: list[str] = []
    for no in ast.walk(arv):
        if id(no) in sob_type_checking:
            continue
        if isinstance(no, ast.ImportFrom) and no.module:
            if no.module.endswith("home.radio"):
                achados.append(f"linha {no.lineno}: from {no.module} import ...")
        elif isinstance(no, ast.Import):
            for a in no.names:
                if a.name.endswith("home.radio"):
                    achados.append(f"linha {no.lineno}: import {a.name}")
    return achados


class TestOSubstratoNaoConheceOOrquestrador:
    @pytest.mark.parametrize("nome", _SUBSTRATO)
    def test_nao_importa_radio_em_runtime(self, nome: str) -> None:
        achados = _imports_de_radio(_HOME / nome)
        assert not achados, (
            f"{nome} importa `home.radio` em runtime ({achados}) — isso inverte "
            "a direção das camadas e fecha a porta para extrair qualquer outra "
            "coisa de `radio.py`. Se o nome é só para anotação, mova o import "
            "para dentro de `if TYPE_CHECKING:`"
        )

    def test_o_arquivo_existe_mesmo(self) -> None:
        """⚠️ Um `parametrize` sobre uma lista de arquivos inexistentes passa
        vazio e não prova nada — o modo clássico de teste decorativo."""
        for nome in _SUBSTRATO:
            assert (_HOME / nome).is_file(), f"{nome} não existe mais"


class TestOImportDeTipoNaoCarregaNada:
    def test_importar_fila_nao_carrega_radio(self) -> None:
        """A prova de que `TYPE_CHECKING` é inerte, e não uma promessa.

        Se o guarda cair, `hearqa_ai.home.radio` passa a ser carregado por
        tabela ao importar `fila` — e o ciclo volta sem nada ficar vermelho.
        """
        import subprocess
        import sys

        r = subprocess.run(
            [sys.executable, "-c",
             "import sys; import hearqa_ai.home.fila; "
             "print('hearqa_ai.home.radio' in sys.modules)"],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, f"importar fila falhou: {r.stderr[-400:]}"
        assert r.stdout.strip() == "False", (
            "importar `fila` carregou `radio` — o import de tipo virou import "
            "de verdade, e o ciclo está de volta"
        )
