"""O cliente KMS é compartilhado, e isso obriga a uma guarda de event loop.

O CUSTO QUE O COMPARTILHAMENTO CONSERTA, medido contra a us-east-1
==================================================================
`get_creds` decifra a senha do provedor em TODA requisição de lista de canais —
a rota que o fundador relatou lenta. Cada `_decrypt` abria a sua conexão KMS::

    conexão nova por chamada    623 / 338 / 339 ms
    conexão reutilizada         345 / 106 / 105 ms

~230 ms por requisição em aperto de mão. É a mesma forma (e a mesma correção)
do recurso DynamoDB de `shared/dynamodb.py`.

⚠️ E COMPARTILHAR CRIA UM PERIGO NOVO, que é o que este arquivo prende.
Um cliente guardado num módulo SOBREVIVE ao event loop que o criou. O pytest dá
um loop novo por teste e `asyncio.run` cria um a cada chamada — sem a guarda
`_kms_loop is loop`, o segundo loop recebe um cliente amarrado a um loop morto.
A falha aparece longe daqui, dentro do aiohttp, como "Event loop is closed".

⚠️ ESTE ARQUIVO EXISTE PORQUE A GUARDA SOBREVIVEU À MUTAÇÃO. Removendo
`and _kms_loop is loop`, os 27 testes de `tests/iptv` continuavam verdes: nada
exercitava dois loops. Um teste que não morre quando a proteção some não estava
protegendo nada.
"""

from __future__ import annotations

import asyncio

import pytest

from hearqa_ai.iptv import creds_store


class _ClienteFalso:
    """Conta aberturas e sabe dizer a que loop pertence — as duas únicas coisas
    que importam aqui. Uma chamada KMS real mediria a rede, não a guarda."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.fechado = False

    async def __aexit__(self, *_a: object) -> bool:
        self.fechado = True
        return False


class _CtxFalso:
    def __init__(self, contador: list[_ClienteFalso], *, falha_ao_fechar: bool = False) -> None:
        self._contador = contador
        self._falha_ao_fechar = falha_ao_fechar

    async def __aenter__(self) -> _ClienteFalso:
        # ⚠️ A CESSÃO DE CONTROLE É O QUE TORNA A CORRIDA OBSERVÁVEL. Sem ela o
        # `__aenter__` roda inteiro sem nunca suspender, duas tarefas nunca se
        # intercalam, e o teste do lock passa mesmo com o lock REMOVIDO — foi
        # exatamente o que a mutação mostrou. Uma abertura real (TLS, credenciais)
        # suspende aqui.
        await asyncio.sleep(0)
        c = _ClienteFalso()
        self._contador.append(c)
        return c

    async def __aexit__(self, *_a: object) -> bool:
        if self._falha_ao_fechar:
            # O caso real: o loop a que este cliente pertencia já fechou, e o
            # aiohttp levanta ao tentar liberar o conector.
            raise RuntimeError("Event loop is closed")
        return False


@pytest.fixture
def abertos(monkeypatch) -> list[_ClienteFalso]:
    criados: list[_ClienteFalso] = []
    sessao = type("s", (), {"client": lambda self, _n: _CtxFalso(criados)})()
    monkeypatch.setattr(creds_store, "_session", lambda: sessao)
    creds_store._kms_ctx = creds_store._kms_client = creds_store._kms_loop = None
    yield criados
    creds_store._kms_ctx = creds_store._kms_client = creds_store._kms_loop = None


class TestOClienteEReaproveitado:
    @pytest.mark.asyncio
    async def test_chamadas_seguidas_abrem_UMA_conexao(self, abertos) -> None:
        """⚠️ O CUSTO: cada abertura eram ~230 ms a mais na requisição."""
        for _ in range(5):
            await creds_store._kms()
        assert len(abertos) == 1, (
            f"abriu {len(abertos)} conexões KMS para 5 chamadas — cada uma paga "
            "resolução de credenciais + TLS que as seguintes deveriam amortizar"
        )

    @pytest.mark.asyncio
    async def test_tarefas_CONCORRENTES_nao_abrem_duas(self, abertos) -> None:
        """A corrida, e por que existe um lock: num loop frio duas tarefas
        chegam as duas ao teste de `None`, abrem duas conexões, e a excedente
        fica órfã — um aiohttp aberto que ninguém fecha."""
        clientes = await asyncio.gather(*[creds_store._kms() for _ in range(8)])
        assert len(abertos) == 1, (
            f"8 tarefas concorrentes abriram {len(abertos)} conexões"
        )
        assert all(c is clientes[0] for c in clientes)


class TestOQueNAOPodeQUEBRAR:
    def test_um_loop_NOVO_nao_recebe_o_cliente_do_ANTIGO(self, abertos) -> None:
        """⚠️ A GUARDA QUE A MUTAÇÃO MOSTROU NÃO ESTAR TESTADA.

        Sem `_kms_loop is loop`, o segundo `asyncio.run` — um loop NOVO —
        recebe o cliente do primeiro, que já morreu. Nada falha aqui: falha
        depois, dentro do aiohttp, com "Event loop is closed", num teste ou
        numa requisição que não tem relação com este código.
        """
        a = asyncio.run(creds_store._kms())
        b = asyncio.run(creds_store._kms())
        assert a is not b, (
            "dois event loops distintos receberam o MESMO cliente KMS — o "
            "segundo está preso a um loop que já morreu"
        )
        assert len(abertos) == 2, (
            "cada loop precisa do seu cliente; reaproveitar ENTRE loops é o "
            "defeito, não a otimização"
        )

    def test_close_kms_solta_a_referencia(self, abertos) -> None:
        """Sem soltar, o cliente do loop anterior é abandonado em vez de
        fechado e o aiohttp emite "Unclosed client session" — que o pytest
        escala para falha no teste SEGUINTE. É por isso que o `conftest.py`
        chama isto, ao lado do `close_resource` do DynamoDB."""
        async def _vida() -> None:
            await creds_store._kms()
            await creds_store.close_kms()

        asyncio.run(_vida())
        assert creds_store._kms_client is None
        assert creds_store._kms_loop is None

    @pytest.mark.asyncio
    async def test_close_kms_e_seguro_sem_nada_aberto(self, abertos) -> None:
        """O fixture do conftest roda depois de TODO teste, inclusive os que
        nunca tocaram em KMS. Levantar ali mascararia o resultado do teste que
        ele deveria manter limpo."""
        await creds_store.close_kms()
        await creds_store.close_kms()

    @pytest.mark.asyncio
    async def test_close_kms_NAO_propaga_erro_de_fechamento(self, monkeypatch) -> None:
        """⚠️ O CASO REAL, e a mutação mostrou que nada o exercitava.

        O cliente costuma estar preso a um loop JÁ FECHADO — é a situação
        normal quando o `conftest` limpa depois de um teste anterior — e o
        aiohttp levanta ao tentar liberar o conector. Propagar isso faria o
        fixture derrubar o teste SEGUINTE, com um erro que não tem nada a ver
        com ele: exatamente o mal que este `close_kms` existe para evitar.

        O que importa é ter SOLTADO a referência, e isso acontece antes da
        tentativa de fechar.
        """
        criados: list[_ClienteFalso] = []
        sessao = type(
            "s", (), {"client": lambda self, _n: _CtxFalso(criados, falha_ao_fechar=True)}
        )()
        monkeypatch.setattr(creds_store, "_session", lambda: sessao)
        creds_store._kms_ctx = creds_store._kms_client = creds_store._kms_loop = None

        await creds_store._kms()
        await creds_store.close_kms()  # não pode levantar
        assert creds_store._kms_client is None
