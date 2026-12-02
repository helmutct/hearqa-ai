"""A catraca de camadas: `discovery/` nunca importa `home.radio`.

POR QUE ISTO EXISTE
===================
`radio.py` é o ORQUESTRADOR: ele conhece `discovery/`, e `discovery/` não pode
conhecê-lo. Sem essa direção única, extrair qualquer coisa de `radio.py` cria um
ciclo de import — e o sintoma não é um erro claro, é um `ImportError` em cascata
num módulo que nada tem a ver com a mudança.

⚠️ ESTE TESTE SUBSTITUI UM QUE FOI APAGADO. `test_module_layering.py` morreu com
a suíte antiga, e a regra ficou sem guarda justamente na sessão em que se começou
a mover código para fora de `radio.py`. Uma regra sem teste é prosa: foi assim
que três "strippers" de artista diferentes surgiram neste mesmo repositório.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_DISCOVERY = pathlib.Path(__file__).resolve().parents[2] / (
    "src/hearqa_ai/home/discovery"
)


def _modulos() -> list[pathlib.Path]:
    return sorted(p for p in _DISCOVERY.glob("*.py") if p.name != "__init__.py")


def _importa_radio(arquivo: pathlib.Path) -> list[str]:
    """Os imports de `home.radio` deste arquivo, por AST.

    ⚠️ POR AST, NÃO POR TEXTO: a palavra "radio" aparece em dezenas de
    comentários destes módulos, e um `grep` acusaria todos eles.
    """
    arv = ast.parse(arquivo.read_text(encoding="utf-8"))
    achados: list[str] = []
    for no in ast.walk(arv):
        if isinstance(no, ast.ImportFrom) and no.module:
            if no.module.endswith("home.radio") or no.module == "hearqa_ai.home.radio":
                achados.append(f"from {no.module} import ...")
        elif isinstance(no, ast.Import):
            for a in no.names:
                if a.name.endswith("home.radio"):
                    achados.append(f"import {a.name}")
    return achados


class TestDiscoveryNaoConheceORadio:
    @pytest.mark.parametrize(
        "modulo", _modulos(), ids=lambda p: p.name
    )
    def test_nenhum_modulo_de_discovery_importa_radio(
        self, modulo: pathlib.Path
    ) -> None:
        achados = _importa_radio(modulo)
        assert not achados, (
            f"{modulo.name} importa `home.radio` ({achados}) — isso inverte a "
            "direção das camadas e cria ciclo. O orquestrador conhece as peças; "
            "as peças não conhecem o orquestrador."
        )

    def test_a_varredura_enxerga_algum_modulo(self) -> None:
        """Uma catraca que não lê nada passa sempre — e foi exatamente assim
        que uma versão anterior de um teste deste repositório ficou verde sobre
        zero arquivos."""
        assert len(_modulos()) > 10, (
            f"a varredura achou só {len(_modulos())} módulos em discovery/"
        )
