"""Estes testes têm o `.claude/` do MONOREPO como sujeito — e ele pode não estar.

POR QUE ISTO EXISTE
===================
`tests/docs/` audita a ferramenta de agente (skills, agentes, hooks e o
`CLAUDE.md`), que vive na RAIZ do monorepo, um nível acima deste pacote. Num
repositório separado — que é como `hearqa-ai` é publicado — essa raiz não
existe, e os 68 testes daqui falhavam todos de uma vez por procurar
`../.claude/skills/...`.

Falhar em bloco por ausência do sujeito não é defeito do motor: é teste rodando
onde não há o que testar. E a alternativa que eu quase tomei — apagar os testes
— trocaria uma guarda real por nada, porque dentro do monorepo eles PEGAM
coisa: skill que some, agente que perde a fase, `CLAUDE.md` que cresce demais.

Então eles pulam quando o sujeito não está, e continuam exigentes quando está.

⚠️ NÃO É UM `skipif` DE CONVENIÊNCIA. A condição é a existência do que se
audita, não o nome do ambiente: se o `.claude/` voltar a estar presente, os
testes voltam a rodar sem ninguém mexer aqui. Um skip amarrado a uma variável
de CI, esse sim esconderia regressão.
"""

from __future__ import annotations

import pathlib

import pytest

#: A raiz do monorepo, um nível acima do pacote do motor.
#:
#: ⚠️ `parents[3]`, e não `[2]` como nos testes vizinhos: eles moram em
#: `tests/<x>.py` e este arquivo em `tests/docs/`, um nível mais fundo.
#: Com `[2]` o alvo vira o próprio pacote, que nunca tem `.claude/` — e os
#: testes pulavam TAMBÉM dentro do monorepo, exatamente onde deveriam rodar.
#: Um skip que nunca desliga é o mesmo que apagar o teste.
_RAIZ_DO_MONOREPO = pathlib.Path(__file__).resolve().parents[3]


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Pula `tests/docs/` inteiro quando o `.claude/` não está presente."""
    if (_RAIZ_DO_MONOREPO / ".claude").is_dir():
        return

    pular = pytest.mark.skip(
        reason=(
            "sem `.claude/` na raiz: estes testes auditam a ferramenta de "
            "agente do monorepo, que não viaja com o repositório do motor"
        )
    )
    aqui = pathlib.Path(__file__).parent
    for item in items:
        if aqui in pathlib.Path(str(item.fspath)).parents:
            item.add_marker(pular)
