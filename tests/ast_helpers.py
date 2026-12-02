"""Prender uma correção pela ÁRVORE, nunca pelo texto da fonte.

O DEFEITO QUE ISTO RESOLVE, e ele é do próprio teste
====================================================
Este repositório tem **82 asserções** da forma:

    assert "mesmo_ato" in inspect.getsource(fn)

E a forma é falha, provado: apagando a CHAMADA de `identity.mesmo_ato` em
`radio._dup_song`, o nome CONTINUA no texto — porque os comentários que
explicam a correção o citam. O teste fica verde com o conserto revertido.

⚠️ E O PROBLEMA PIORA COM A QUALIDADE DO COMENTÁRIO. Quanto melhor a explicação
do porquê de uma chamada existir, mais provável que o nome dela apareça em
prosa — então a prática boa de documentar sabota a prática boa de testar,
enquanto o teste for por texto.

Um `grep` não distingue código de comentário. A AST só enxerga código.

⚠️ ISTO NÃO SUBSTITUI TESTE DE COMPORTAMENTO. Prender o ponto de chamada
responde "a fiação existe?", nunca "ela está certa?". Onde dá para afirmar o
resultado, afirme o resultado; isto é para o caso em que a correção é uma
LIGAÇÃO — três mutações desta base sobreviveram exatamente aí, porque o teste
cobria a função e deixava o ponto de chamada livre.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from typing import Any


def chamadas_em(alvo: Any) -> set[str]:
    """Os nomes chamados DENTRO de `alvo`, incluindo closures aninhadas.

    `alvo` pode ser uma função ou o código-fonte dela. `obj.metodo()` entra
    como `metodo`, `funcao()` como `funcao` — que é o nome pelo qual quem lê o
    teste reconhece a correção.
    """
    fonte = alvo if isinstance(alvo, str) else inspect.getsource(alvo)
    arvore = ast.parse(textwrap.dedent(fonte))
    fora: set[str] = set()
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Call):
            continue
        nome = getattr(no.func, "attr", None) or getattr(no.func, "id", None)
        if nome:
            fora.add(nome)
    return fora


def chama(alvo: Any, nome: str) -> bool:
    """`alvo` chama `nome`? A pergunta que `"nome" in fonte` erra."""
    return nome in chamadas_em(alvo)


def argumentos_de(alvo: Any, nome: str) -> list[set[str]]:
    """Uma entrada por chamada de `nome`: os argumentos NOMEADOS dela.

    Serve ao caso em que a correção não é a chamada existir, e sim ela receber
    um parâmetro — `find_all(..., interactive=False)` é o exemplo desta base, e
    o teste que o prende já existia com AST própria.
    """
    fonte = alvo if isinstance(alvo, str) else inspect.getsource(alvo)
    arvore = ast.parse(textwrap.dedent(fonte))
    fora: list[set[str]] = []
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Call):
            continue
        chamado = getattr(no.func, "attr", None) or getattr(no.func, "id", None)
        if chamado == nome:
            fora.append({kw.arg or "**" for kw in no.keywords})
    return fora


def ordem_de(alvo: Any, nome: str) -> list[int]:
    """As POSIÇÕES das chamadas de `nome` dentro de `alvo`, em ordem.

    ⚠️ O QUE FALTAVA PARA CONVERTER OS TESTES DE SEQUÊNCIA. `chama` responde
    "existe?"; um pipeline precisa de "vem antes de quê?", e 8 asserções desta
    suíte faziam isso com `fonte.index(x) < fonte.index(y)` — texto, que casa
    com a citação dentro do comentário que explica a chamada.

    A posição é o índice da linha DENTRO da função (`lineno` relativo), então
    duas chamadas comparam-se diretamente:

        assert ordem_de(f, "_spaced") < ordem_de(f, "_so_as_famosas")

    Lista vazia quando `nome` não é chamado — e `[] < [1]` é `True` em Python,
    então compare só depois de afirmar que as duas existem.
    """
    fonte = alvo if isinstance(alvo, str) else inspect.getsource(alvo)
    arvore = ast.parse(textwrap.dedent(fonte))
    fora: list[int] = []
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Call):
            continue
        chamado = getattr(no.func, "attr", None) or getattr(no.func, "id", None)
        if chamado == nome:
            fora.append(no.lineno)
    return sorted(fora)


def atribuicao(alvo: Any, nome: str) -> ast.AST | None:
    """O VALOR atribuído a `nome` dentro de `alvo`, como nó da AST.

    ⚠️ PARA AFIRMAR SOBRE UMA CONDIÇÃO SEM LER O TEXTO DELA. `pool_serve` é uma
    expressão booleana cujo formato três testes verificavam por `.index()` e
    por regex sobre a fonte — e um deles casava o bloco literal
    `pool_serve = (...)`, então qualquer reformatação o quebrava sem mudar
    comportamento.

    Com o nó em mãos, `ast.unparse` dá o código NORMALIZADO (sem comentários,
    sem quebras de linha arbitrárias), e a ordem dos operandos vira uma
    pergunta sobre a árvore em vez de sobre caracteres.
    """
    fonte = alvo if isinstance(alvo, str) else inspect.getsource(alvo)
    arvore = ast.parse(textwrap.dedent(fonte))
    for no in ast.walk(arvore):
        if isinstance(no, ast.Assign):
            for destino in no.targets:
                if getattr(destino, "id", None) == nome:
                    return no.value
        if isinstance(no, ast.AnnAssign) and getattr(no.target, "id", None) == nome:
            return no.value
    return None


def envelope(
    titulo: str = "Uma Musica",
    artista: str = "Um Artista",
    *,
    vid: str = "",
    **campos: Any,
) -> Any:
    """Um `MediaEnvelope` de teste, com o mínimo preenchido.

    ⚠️ EXISTE PORQUE `_env(...)` ESTÁ REDEFINIDO EM 44 LUGARES, com ordens de
    argumento incompatíveis (`_env(artist, title, vid)`, `_env(i, artist)`,
    `_env(env_id, title, subtitle)`…). Quando `admit` passou a devolver
    `Admissao` em vez de `bool`, DOIS testes quebraram por isso — cada um tinha
    a sua própria versão do mesmo objeto.

    ⚠️ E OS 44 NÃO SÃO REESCRITOS DE UMA VEZ: as assinaturas divergem de
    verdade, então a conversão em massa seria um diff enorme com risco real e
    ganho nenhum hoje. O que esta função faz é parar o CRESCIMENTO — teste novo
    usa esta; teste antigo migra quando for tocado por outro motivo.

    `titulo` e `artista` primeiro porque é a ordem em que se lê uma faixa.
    """
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    base: dict[str, Any] = {
        "id": vid or f"yt-{abs(hash((titulo, artista))) % 10**8}",
        "kind": "music",
        "adapter": "youtube",
        "title": titulo,
        "subtitle": artista,
        "src": vid or "x",
        "provider": ProviderRef(id="youtube", label="YouTube"),
    }
    base.update(campos)
    return MediaEnvelope(**base)


__all__ = [
    "argumentos_de",
    "atribuicao",
    "chama",
    "chamadas_em",
    "envelope",
    "ordem_de",
]
