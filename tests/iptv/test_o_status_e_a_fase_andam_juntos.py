"""Um cadastro que falhou dizia `connecting` para sempre.

O DEFEITO, visível em produção
==============================
Quando um import falha, o handler tem DOIS campos a atualizar na linha da fonte:

    status       -> "error"   (lido pela lista de fontes)
    importPhase  -> "error"   (a fase do import: connecting|loading|matching|ready|error)

O caminho Stalker atualizava os dois. Os caminhos **Xtream e M3U atualizavam só
o `status`** — então `importPhase` ficava congelado em `connecting`, o valor
gravado no começo do cadastro.

Em produção há **3 fontes com `status=error` e `importPhase=connecting` desde
julho**. A linha mente: diz que ainda está conectando, para sempre.

⚠️ ISTO É PARIDADE ENTRE RAMOS DO MESMO ENDPOINT, NÃO UMA FEATURE. Não depende
de nenhuma fonte específica — é uma assimetria entre três caminhos de código que
deveriam se comportar igual. Que nenhum cliente leia `importPhase` hoje (o
formulário foi deletado num refactor) não torna correto gravar um valor falso:
o servidor continua servindo esse campo, e o próximo consumidor herdaria a
mentira.
"""

from __future__ import annotations

import inspect
import re

import pytest

from hearqa_ai.iptv import router as iptv_router


def _pares(fn) -> list[tuple[int, bool]]:
    """Para cada `update_source_status(..., "error")` da função, se a linha
    seguinte também atualiza a FASE. Devolve `[(linha, tem_par)]`."""
    linhas = inspect.getsource(fn).split("\n")
    out: list[tuple[int, bool]] = []
    for i, l in enumerate(linhas):
        if re.search(r'update_source_status\(\s*source_id\s*,\s*"error"', l):
            seguinte = linhas[i + 1] if i + 1 < len(linhas) else ""
            out.append((i, 'set_import_progress(source_id, "error")' in seguinte))
    return out


class TestOsDoisCamposAndamJuntos:
    @pytest.mark.parametrize(
        "handler",
        [iptv_router.connect_xtream, iptv_router.register_source, iptv_router.connect_stalker],
    )
    def test_todo_erro_atualiza_status_E_fase(self, handler) -> None:
        """⚠️ O DEFEITO EXATO, e a asserção é sobre TODOS os sítios do handler —
        não sobre um. Um `except` novo que atualize só o `status` volta a
        congelar a fase, e o sintoma some dentro de uma linha do DynamoDB que
        ninguém olha."""
        pares = _pares(handler)
        assert pares, f"{handler.__name__} não marca erro em lugar nenhum — revisar este teste"
        sem_par = [ln for ln, ok in pares if not ok]
        assert not sem_par, (
            f"{handler.__name__}: {len(sem_par)} de {len(pares)} sítios atualizam "
            "só o `status` — a fase fica congelada em `connecting` e a linha passa "
            "a mentir (3 fontes assim em produção desde julho)"
        )

    def test_os_tres_caminhos_de_cadastro_se_comportam_igual(self) -> None:
        """⚠️ A ASSIMETRIA ERA O BUG. Stalker fazia certo; Xtream e M3U não. O
        que se prende aqui é a paridade, não um handler específico."""
        for h in (iptv_router.connect_xtream, iptv_router.register_source,
                  iptv_router.connect_stalker):
            pares = _pares(h)
            assert all(ok for _, ok in pares), (
                f"{h.__name__} divergiu dos outros dois — foi exatamente assim "
                "que Xtream e M3U ficaram para trás do Stalker"
            )


class TestOQueNAOPodeQUEBRAR:
    def test_o_status_continua_sendo_atualizado(self) -> None:
        """⚠️ A FRONTEIRA: acrescentar a fase não pode ter substituído o
        `status`, que é o campo que a LISTA DE FONTES lê. Trocar um pelo outro
        deixaria a lista dizendo que a fonte está pronta."""
        for h in (iptv_router.connect_xtream, iptv_router.register_source,
                  iptv_router.connect_stalker):
            codigo = inspect.getsource(h)
            assert 'update_source_status(source_id, "error")' in codigo, (
                f"{h.__name__} deixou de marcar `status=error` — a lista de "
                "fontes passa a mostrar uma fonte quebrada como normal"
            )
