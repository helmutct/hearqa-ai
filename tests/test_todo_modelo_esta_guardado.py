"""Nenhum teste pode alcançar um modelo de verdade sem pedir.

O BURACO, MEDIDO
================
`conftest._no_live_model` existe para isso e listava DOIS módulos, enquanto o
repositório tem treze que chamam modelo. Uma sonda instalada em `judge_agent`
contou, numa rodada de `tests/home`:

    261 chamadas ao modelo durante a suíte
    257 delas de `shared/artist_of_upload.py`

Depois de fechar a lista: ZERO chamadas, e a suíte caiu de 308s para 247s.

⚠️ POR QUE ISSO IMPORTA ALÉM DO RELÓGIO. O docstring do fixture já diz: um
teste que passa porque o modelo estava INDISPONÍVEL passa pela razão errada, e
um modelo real não responde igual duas vezes. Este projeto já registra as duas
formas — "an empty model result is not a verdict" e "a dead dependency is not a
passing test".

⚠️ E A LISTA É EXPLÍCITA DE PROPÓSITO. Uma varredura por `rglob` cresceria
sozinha e silenciaria um módulo NOVO sem que ninguém decidisse isso. Este teste
faz a cobrança: quem acrescenta um módulo com modelo tem de dizer aqui que ele
existe.
"""

from __future__ import annotations

import ast
import pathlib
import re

_RAIZ = pathlib.Path(__file__).resolve().parents[1] / "src/hearqa_ai"
_CONFTEST = pathlib.Path(__file__).resolve().parent / "conftest.py"


def _modulos_com_agente() -> set[str]:
    """Os módulos que definem `_agent()` — a costura que o fixture bloqueia."""
    fora: set[str] = set()
    for f in _RAIZ.rglob("*.py"):
        try:
            arv = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        tem_agente = any(
            isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name in ("_agent", "_agente")
            for n in ast.walk(arv)
        )
        if tem_agente:
            fora.add(str(f.relative_to(_RAIZ.parent)).replace("/", ".")[:-3])
            # ⚠️ DUAS GRAFIAS DA MESMA COSTURA: `_agent` e `_agente`. O teste
            # tem de enxergar as duas, senão um módulo em português fica de
            # fora — foi assim que `mesma_musica` passou despercebido.
    return fora


def test_todo_modulo_com_agente_esta_na_guarda() -> None:
    guardados = set(re.findall(r'"(hearqa_ai(?:\.\w+)+?)\._agente?"', _CONFTEST.read_text()))
    faltam = {m for m in _modulos_com_agente() if m not in guardados}
    assert not faltam, (
        f"estes modulos chamam modelo e NAO estao na guarda offline do "
        f"conftest: {sorted(faltam)}. Um teste que os alcance vira rede real "
        f"dentro da suite — 261 chamadas foi o que isso ja custou, com 257 de "
        f"um modulo so. Acrescente-os a `_no_live_model`."
    )


def test_a_guarda_nao_aponta_para_modulo_que_sumiu() -> None:
    """Um alvo morto é uma proteção que ninguém percebe ter deixado de existir.

    `raising=False` no `monkeypatch.setattr` — necessário, porque os módulos
    são importados tarde — faz um caminho errado falhar em silêncio.
    """
    guardados = set(re.findall(r'"(hearqa_ai(?:\.\w+)+?)\._agente?"', _CONFTEST.read_text()))
    existentes = _modulos_com_agente()
    mortos = guardados - existentes
    assert not mortos, (
        f"a guarda aponta para modulos que nao definem mais `_agent`: "
        f"{sorted(mortos)}. Com `raising=False` isso falha em SILENCIO — a "
        f"protecao parece existir e nao existe."
    )
