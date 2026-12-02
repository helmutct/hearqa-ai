"""A batch write must never lose rows silently.

WHAT WAS WRONG
==============
`_batch_put` and `_batch_delete` each retried `batch_write_item` up to four
times, feeding `UnprocessedItems` back in. After the fourth attempt the loop
simply ended — with `request` STILL holding whatever DynamoDB had refused. Those
rows were dropped: no log, no raise, no metric.

DynamoDB returns `UnprocessedItems` under throttling, which is exactly when a
large IPTV playlist import is most likely to hit it (10k channels = ~400 chunks
written concurrently). So the failure mode is: a user imports their provider,
the import reports success, and some channels are simply missing. The
troubleshooting path from there is hopeless — nothing anywhere says anything
went wrong.

`shared/dynamodb.py:put_items` already does this correctly via `batch_writer`.

These tests drive the real functions with a fake client, so they measure the
retry logic rather than restating it.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from hearqa_ai.iptv import cache


class _FakeClient:
    """A DynamoDB client that refuses some items, like a throttled table."""

    def __init__(self, *, always_unprocessed: int = 0, unprocessed_for: int = 0) -> None:
        # `always_unprocessed`: this many items are refused on EVERY attempt —
        # the case that used to silently drop them.
        self.always_unprocessed = always_unprocessed
        # `unprocessed_for`: refuse everything for this many attempts, then
        # accept — the case retrying is supposed to rescue.
        self.unprocessed_for = unprocessed_for
        self.attempts = 0
        self.written: list[dict[str, Any]] = []

    async def batch_write_item(self, RequestItems: dict[str, list]) -> dict[str, Any]:
        self.attempts += 1
        table, requests = next(iter(RequestItems.items()))

        if self.unprocessed_for >= self.attempts:
            return {"UnprocessedItems": {table: requests}}

        if self.always_unprocessed:
            keep = requests[: self.always_unprocessed]
            self.written.extend(requests[self.always_unprocessed :])
            return {"UnprocessedItems": {table: keep}}

        self.written.extend(requests)
        return {"UnprocessedItems": {}}


class _FakeDdb:
    def __init__(self, client: _FakeClient) -> None:
        self.meta = type("meta", (), {"client": client})()


def _patched(client: _FakeClient):
    """⚠️ ISOLA `shared.dynamodb._resource`, NÃO A SESSÃO.

    Estes testes remendavam `cache._session`, porque cada função de `cache`
    abria a sua própria conexão — e a PRIMEIRA chamada de cada conexão paga
    ~700 ms de handshake (medido: ler UMA linha de META custava 390 ms). Todo
    o resto do serviço já passava por `shared/dynamodb.py`, que mantém UM
    recurso por event loop exatamente por isso; `cache.py` era o único módulo
    fora desse caminho, e agora entrou nele.

    Isolar o nome antigo passou a levantar `AttributeError` — barulhento e
    correto: um remendo em nome inexistente é a forma silenciosa de um teste
    parar de testar.

    O `_FakeDdb` também perdeu `__aenter__`/`__aexit__`: não é mais um gerente
    de contexto em lugar nenhum, e mantê-los sugeriria um ciclo de vida que
    `_batch_put` não é mais dono.
    """
    fake = _FakeDdb(client)

    async def _resource():
        return fake

    return patch.object(cache.ddb_shared, "_resource", _resource)


class TestUnprocessedItemsAreNeverDroppedSilently:
    @pytest.mark.asyncio
    async def test_a_put_that_cannot_finish_RAISES(self) -> None:
        # THE BUG. Two items DynamoDB never accepts. The old code exhausted its
        # four attempts and returned normally — the caller saw success and the
        # rows were gone.
        client = _FakeClient(always_unprocessed=2)
        items = [{"PK": {"S": "X"}, "SK": {"S": f"c{i}"}} for i in range(5)]

        with _patched(client), pytest.raises(RuntimeError) as exc:
            await cache._batch_put(items)

        assert "unprocessed" in str(exc.value).lower() or "2" in str(exc.value), (
            "the failure must name what was lost, not just fail"
        )

    @pytest.mark.asyncio
    async def test_a_delete_that_cannot_finish_RAISES(self) -> None:
        client = _FakeClient(always_unprocessed=1)
        # RuntimeError specifically, not bare `Exception` — a blind assert would
        # also be satisfied by an AttributeError from a typo in this test, which
        # is how a guard silently stops guarding.
        with _patched(client), pytest.raises(RuntimeError):
            await cache._batch_delete("SRC#1", [f"c{i}" for i in range(4)])

    @pytest.mark.asyncio
    async def test_RETRYING_STILL_RESCUES_A_TRANSIENT_REFUSAL(self) -> None:
        # The other half, and the reason this is not just "raise on the first
        # UnprocessedItems": throttling is normal and transient. Two refusals
        # followed by acceptance must still succeed, or a busy table turns a
        # working import into an error.
        client = _FakeClient(unprocessed_for=2)
        items = [{"PK": {"S": "X"}, "SK": {"S": f"c{i}"}} for i in range(3)]

        with _patched(client):
            await cache._batch_put(items)

        assert client.attempts == 3, "should have retried twice, then succeeded"
        assert len(client.written) == 3, "every item must land"

    @pytest.mark.asyncio
    async def test_the_happy_path_writes_everything_in_one_attempt(self) -> None:
        client = _FakeClient()
        items = [{"PK": {"S": "X"}, "SK": {"S": f"c{i}"}} for i in range(30)]

        with _patched(client):
            await cache._batch_put(items)

        assert len(client.written) == 30
