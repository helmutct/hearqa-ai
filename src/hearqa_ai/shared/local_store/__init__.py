"""O banco LOCAL: o mesmo contrato do DynamoDB, num arquivo SQLite.

POR QUE ISTO EXISTE
===================
    "nao tenho mais aws, cancelei, eu gostaria de continuar no app de musicas
     [...] o importante pra mim primeiro é o algoritmo funcionar, nao frontend
     ou api"

A AWS foi cancelada e os dados se foram. O algoritmo das músicas, porém, não
precisava da nuvem para nada além de guardar linhas — foi isso que a medição
mostrou antes de uma linha ser escrita:

    home/ que importa boto3 direto ........ NENHUM
    módulos que passam por shared.dynamodb .... 34
    verbos usados ......... get_item, query_by_pk_with_sk_prefix,
                            put_item, update_item, delete_item
    `scan` .................................. ZERO
    GSI / IndexName ......................... ZERO

Cinco verbos, chave de partição mais prefixo de ordenação, nenhuma varredura e
nenhum índice secundário. Isso não é um banco distribuído — é um **dicionário
ordenado**, e um arquivo SQLite serve melhor: você pode abrir com `sqlite3`,
versionar, inspecionar e zerar com `rm`.

⚠️ O PONTO DE ENXERTO É `_table()`, E ISSO JÁ ESTAVA PROVADO
=============================================================
Não escolhi o lugar; o `tests/conftest.py` já o havia encontrado, com o
raciocínio registrado: 33 módulos fazem `from ... import put_items`, o que liga
a função no namespace DELES em tempo de import, então remendar o módulo de
origem não muda nada do que eles chamam. `_table()` é o único objeto pelo qual
toda leitura E toda escrita passa, é buscado na hora da chamada, e nenhum estilo
de import o contorna.

Então este pacote não reescreve os 34 módulos nem o `shared/dynamodb.py`: ele
devolve, por `_table()`, um objeto que FALA O PROTOCOLO do recurso boto3 —
`KeyConditionExpression`, `ExpressionAttributeNames`, `ProjectionExpression`,
`LastEvaluatedKey`, `batch_writer()`. O código de produção continua sendo o
código de produção.

⚠️ TTL É APLICADO NA LEITURA, E ISTO É UM BUG QUE EU QUASE ENTREGUEI
=====================================================================
Medido: NENHUM leitor de `home/` confere `ttl` — zero ocorrências de
`get("ttl")` ou `["ttl"]`. Todos confiam na EVICÇÃO do DynamoDB para fazer o
cache expirar.

Um SQLite ingênuo nunca evicta, então toda linha vencida viveria para sempre: o
cache do Last.fm, o do oEmbed e o do pool de estação passariam a responder com
dado velho eternamente, e os caminhos que economizam cota se comportariam
DIFERENTE de produção. Isso não apareceria como erro — apareceria como uma
estação que não atualiza nunca, meses depois.

Então a linha vencida é filtrada na leitura e apagada preguiçosamente, que é
exatamente a semântica que o DynamoDB promete.

O QUE DELIBERADAMENTE NÃO ESTÁ AQUI
===================================
Não é um emulador de DynamoDB. Suporta a gramática que o caminho de música
REALMENTE usa, medida e não imaginada:

    SET a = :x, b = :y          (inclusive montado dinamicamente)
    ADD #contador :n            (o orçamento do YouTube)
    attribute_exists(PK) / attribute_not_exists(campo)
    <campo> = :valor            (a condição de concorrência do song_store)

Uma expressão fora disso levanta `LocalStoreUnsupported` com o texto recebido —
ALTO, nunca silencioso. Um remendo que ignora o que não entende seria pior que
nenhum: ele faria a escrita sumir e a estação pareceria apenas "ruim".
"""

from __future__ import annotations

from hearqa_ai.shared.local_store.sqlite_table import (
    LocalStoreUnsupported,
    LocalTable,
    local_store_path,
    usando_banco_local,
)

__all__ = [
    "LocalStoreUnsupported",
    "LocalTable",
    "local_store_path",
    "usando_banco_local",
]
