"""Uma fonte sem VOD fazia o cron girar 25 s para não fazer nada.

O DEFEITO, e ele castigava a fonte PEQUENA
==========================================
`index_catalog_chunk` tem dois atalhos — falha ao buscar, e catálogo vazio — que
devolviam::

    {"total": 0, "cursor": 0, "matched": 0, "done": True}

sem a chave `enrich_complete`. E o laço de `/internal/enrich-due` sai por::

    if res.get("done") and res.get("enrich_complete"):
        break

`.get` devolve `None`, o `break` nunca dispara, e o `while` roda até o
`src_deadline` de 25 s rebuscando a MESMA lista de VOD a cada volta.

⚠️ QUEM PAGAVA ERA A FONTE MENOR. Uma fonte live-only, ou sem VOD, é
exatamente a que cai nesses atalhos. Ela consumia 25 s dos 75 s da varredura
para não fazer nada — e em produção, das 5 fontes registradas, TRÊS têm zero
canais. Com três dessas, o orçamento inteiro acabava antes de alcançar as
fontes que realmente precisavam enriquecer.

⚠️ POR QUE ISTO É INVISÍVEL: o cron não falha. `FailedInvocations` fica em
zero, `Invocations` conta 56 em 7 dias, e a varredura devolve
`{"advanced": N}` como se tivesse trabalhado. O sintoma é só o enriquecimento
não avançar — que ninguém liga a este laço.

⚠️ ESTE TESTE EXERCITA O LAÇO, NÃO O FORMATO DO DICIONÁRIO. Uma asserção sobre
as chaves do retorno passaria com o laço ainda girando: o defeito é do
CONSUMIDOR. O que se conta aqui é quantas vezes `index_catalog_chunk` é
chamada.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import catalog_index, router as iptv_router


class TestOLacoSaiQuandoNaoHaNadaAEnriquecer:
    @pytest.mark.asyncio
    async def test_fonte_sem_VOD_nao_e_reprocessada_em_laco(
        self, monkeypatch
    ) -> None:
        """⚠️ O CASO EXATO: catálogo vazio. Antes, 25 s de voltas."""
        chamadas = _instrumenta(monkeypatch, catalogo_vazio=True)

        await iptv_router.enrich_due(
            limit=1, source="s1", x_internal_token=None,
        )

        assert chamadas["n"] == 1, (
            f"`index_catalog_chunk` foi chamada {chamadas['n']}x para uma fonte "
            "sem catálogo — o laço está girando até o prazo de 25 s, gastando o "
            "orçamento da varredura e rebuscando a mesma lista a cada volta"
        )

    @pytest.mark.asyncio
    async def test_falha_ao_buscar_tambem_encerra(self, monkeypatch) -> None:
        """O outro atalho. Insistir agora não muda nada — a próxima varredura
        (3 h) tenta de novo de qualquer forma."""
        chamadas = _instrumenta(monkeypatch, catalogo_vazio=False, falha=True)

        await iptv_router.enrich_due(
            limit=1, source="s1", x_internal_token=None,
        )

        assert chamadas["n"] == 1


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_uma_fonte_INCOMPLETA_continua_sendo_processada(
        self, monkeypatch
    ) -> None:
        """⚠️ A FRONTEIRA, e o que uma correção preguiçosa quebraria.

        Sair sempre no primeiro chunk consertaria o giro e destruiria o
        enriquecimento: uma fonte com catálogo grande PRECISA de várias voltas,
        e é assim que a cobertura de pôsteres avança. O laço só pode encerrar
        quando não há mais o que fazer.
        """
        chamadas = _instrumenta(monkeypatch, catalogo_vazio=False, voltas_ate_completar=3)

        await iptv_router.enrich_due(
            limit=1, source="s1", x_internal_token=None,
        )

        assert chamadas["n"] == 3, (
            f"o laço parou em {chamadas['n']} volta(s) — uma fonte com catálogo "
            "precisa de várias para o enriquecimento avançar"
        )


def _instrumenta(
    monkeypatch,
    *,
    catalogo_vazio: bool,
    falha: bool = False,
    voltas_ate_completar: int = 1,
):
    """Isola tudo que sai do processo e conta as chamadas ao chunk."""
    chamadas = {"n": 0}

    async def _meta(_sid: str):
        return {"PK": "IPTV#SRC#s1", "ownerUserId": "u1", "kind": "xtream",
                "access": "server", "country": "BR"}

    async def _creds(_owner: str, _sid: str):
        return object()   # basta ser verdadeiro

    async def _status(_owner: str, _sid: str):
        return {}

    async def _chunk(*_a, **_k):
        chamadas["n"] += 1
        if catalogo_vazio or falha:
            # O que a função REAL devolve nesses atalhos, com a correção.
            return {"total": 0, "cursor": 0, "matched": 0, "done": True,
                    "enrich_complete": True}
        completo = chamadas["n"] >= voltas_ate_completar
        return {"total": 500, "cursor": 0 if completo else 150, "matched": 10,
                "enriched": 10, "done": completo, "enrich_complete": completo}

    monkeypatch.setattr(iptv_router, "get_source_meta", _meta)
    monkeypatch.setattr(iptv_router, "get_creds", _creds)
    monkeypatch.setattr(iptv_router.catalog_store, "get_status", _status)
    # ⚠️ ISOLAR EM `catalog_index`, NÃO NO ROUTER. `enrich_due` importa
    # `index_catalog_chunk` DENTRO da função (router.py:1398), então o nome
    # nunca existe como atributo do módulo do router e remendá-lo lá levanta
    # `AttributeError` — barulhento e correto. Fosse um remendo silencioso, o
    # teste chamaria a função REAL e bateria na rede.
    monkeypatch.setattr(catalog_index, "index_catalog_chunk", _chunk)
    return chamadas


class TestAFuncaoREAL:
    """⚠️ OS TESTES ACIMA USAM UM DUBLÊ, E A MUTAÇÃO PROVOU QUE ISSO NÃO BASTA.

    Revertendo a correção em `catalog_index.py`, os três testes de laço
    continuavam VERDES — o dublê seguia devolvendo a chave que a função real
    tinha deixado de devolver. Um teste que não morre quando o defeito volta
    não está protegendo nada.

    Aqui a função REAL é chamada, com só as saídas de processo isoladas.
    """

    @pytest.mark.asyncio
    async def test_catalogo_vazio_devolve_enrich_complete(self, monkeypatch) -> None:
        async def _vazio(_creds):
            return []

        async def _meta(_sid: str):
            return {"country": "BR"}

        monkeypatch.setattr(catalog_index, "_owned_titles", _vazio)
        monkeypatch.setattr(catalog_index, "get_source_meta", _meta)

        res = await catalog_index.index_catalog_chunk("u1", "s1", object())

        assert res.get("enrich_complete") is True, (
            "`index_catalog_chunk` não declarou `enrich_complete` num catálogo "
            "vazio — o laço do cron gira 25 s nessa fonte"
        )
        assert res.get("done") is True

    @pytest.mark.asyncio
    async def test_falha_ao_buscar_devolve_enrich_complete(self, monkeypatch) -> None:
        async def _explode(_creds):
            raise RuntimeError("provedor fora do ar")

        async def _meta(_sid: str):
            return {"country": "BR"}

        monkeypatch.setattr(catalog_index, "_owned_titles", _explode)
        monkeypatch.setattr(catalog_index, "get_source_meta", _meta)

        res = await catalog_index.index_catalog_chunk("u1", "s1", object())

        assert res.get("enrich_complete") is True, (
            "o atalho de falha não declarou `enrich_complete` — insistir agora "
            "não muda nada, e o laço gastaria 25 s do orçamento da varredura"
        )
