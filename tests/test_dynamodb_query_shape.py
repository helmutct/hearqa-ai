"""O formato do pedido que vai para o DynamoDB, não o que ele devolve.

POR QUE ISTO EXISTE, e é um bug que já aconteceu. `purge_old_versions` passava
um prefixo VAZIO para varrer a partição inteira. Sete testes unitários dela
passavam — todos com um duplo de `query_by_pk_with_sk_prefix`, e um duplo aceita
qualquer coisa. Contra a tabela real:

    ValidationException: One or more parameter values are not valid.
    The AttributeValue for a key attribute cannot contain an empty string
    value. Key: SK

E a chamada vivia dentro de um `except` que devolve 0, então a limpeza teria
relatado saúde e apagado nada, indefinidamente.

A LIÇÃO É SOBRE ONDE TESTAR. Nenhum teste do projeto olhava o pedido montado —
só o resultado, sempre vindo de um duplo. Um `begins_with` vazio é ilegal e
nenhuma quantidade de testes a montante mostra isso.
"""

from __future__ import annotations

from typing import Any

import pytest

from hearqa_ai.shared import dynamodb


class _FakeTable:
    """Captura o pedido e devolve uma página vazia."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    async def query(self, **kw: Any) -> dict[str, Any]:
        self.requests.append(kw)
        return {"Items": []}


@pytest.fixture
def tabela(monkeypatch) -> _FakeTable:
    t = _FakeTable()

    async def _table():
        return t

    monkeypatch.setattr(dynamodb, "_table", _table)
    return t


class TestAnEmptyPrefixMeansTheWholePartition:
    async def test_it_does_NOT_send_begins_with_on_an_empty_string(
        self, tabela
    ) -> None:
        """O bug exato. `begins_with(SK, "")` lê-se como "tudo" e é rejeitado
        pelo DynamoDB — um valor de chave não pode ser string vazia."""
        await dynamodb.query_by_pk_with_sk_prefix("HOME#STATION", "")
        req = tabela.requests[0]
        assert "begins_with" not in req["KeyConditionExpression"], (
            "mandou begins_with com string vazia — o DDB rejeita isso e a "
            "chamada levanta contra a tabela real"
        )
        assert "" not in req["ExpressionAttributeValues"].values()

    async def test_no_attribute_name_is_left_declared_and_unused(
        self, tabela
    ) -> None:
        """Tirar a condição deixa `#sk` órfão, e o DDB rejeita um nome
        declarado que nenhuma expressão usa — trocaria um ValidationException
        por outro."""
        await dynamodb.query_by_pk_with_sk_prefix("HOME#STATION", "")
        req = tabela.requests[0]
        usados = req["KeyConditionExpression"] + req.get("ProjectionExpression", "")
        for nome in req["ExpressionAttributeNames"]:
            assert nome in usados, f"{nome} declarado e não usado"

    async def test_the_partition_key_is_still_constrained(self, tabela) -> None:
        """O outro erro possível ao remover uma condição: remover demais. Sem
        `#pk = :pk` isto deixaria de ser uma query."""
        await dynamodb.query_by_pk_with_sk_prefix("HOME#STATION", "")
        req = tabela.requests[0]
        assert "#pk = :pk" in req["KeyConditionExpression"]
        assert req["ExpressionAttributeValues"][":pk"] == "HOME#STATION"


class TestANonEmptyPrefixIsUnchanged:
    async def test_it_still_sends_begins_with(self, tabela) -> None:
        """O caminho que todo o resto do produto usa. A correção não pode
        mudá-lo — dezenas de leituras dependem do filtro de prefixo, e
        silenciosamente lê-las por inteiro seria caro e errado."""
        await dynamodb.query_by_pk_with_sk_prefix("HOME#STATION", "s5|")
        req = tabela.requests[0]
        assert "begins_with(#sk, :sk_prefix)" in req["KeyConditionExpression"]
        assert req["ExpressionAttributeValues"][":sk_prefix"] == "s5|"
        assert req["ExpressionAttributeNames"]["#sk"] == "SK"

    async def test_a_projection_is_aliased_in_both_modes(self, tabela) -> None:
        """A projeção é o que torna a varredura barata. Ela tem de sobreviver
        aos dois caminhos, senão o modo "partição inteira" — justamente o que
        lê mais linhas — seria o único a puxar cada linha por completo."""
        for prefixo in ("", "s5|"):
            tabela.requests.clear()
            await dynamodb.query_by_pk_with_sk_prefix(
                "HOME#STATION", prefixo, attributes=["SK"]
            )
            req = tabela.requests[0]
            assert req["ProjectionExpression"] == "#p0"
            assert req["ExpressionAttributeNames"]["#p0"] == "SK"
