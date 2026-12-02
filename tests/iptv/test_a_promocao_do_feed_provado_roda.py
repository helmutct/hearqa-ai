"""A promoção do feed provado nunca executou — e derrubou a lista de canais.

O DEFEITO
=========
O bloco do Passo 1 (entregar o feed já provado como primário) referencia uma
variável que NÃO EXISTE nesta função::

    if provados and proxied_url and display_url != proxied_url:
                    ^^^^^^^^^^^^ NameError — o nome real é `proxied`

Resultado em produção: **HTTP 500 em `GET /channels`**, e o app mostrando
"Nenhum canal nesta fonte — adicione ou troque a fonte no seu celular" para uma
fonte com 2.228 canais perfeitamente saudáveis.

⚠️ POR QUE FICOU ESCONDIDO ATÉ AGORA, e esta é a parte que importa:
`provados` vem de `quality_store.proven_feeds()`, que devolvia SEMPRE `{}`
porque a escrita de vereditos estava quebrada (`ttl` é palavra reservada no
DynamoDB — ver `test_ttl_e_palavra_reservada.py`). Com `provados` vazio, o
`and` fazia curto-circuito ANTES de avaliar `proxied_url`, e o `NameError`
nunca acontecia.

Ou seja: **consertar a telemetria ATIVOU um caminho de código que nunca tinha
rodado, e ele estava quebrado.** Dois bugs que se escondiam mutuamente — o
segundo só ficou alcançável quando o primeiro foi corrigido.

⚠️ E A FALHA É TOTAL, NÃO PARCIAL. Não é "a promoção não acontece": a rota
INTEIRA levanta 500 e o usuário perde o acesso a todos os canais. Um caminho
que só executa sob uma condição rara precisa ser exercitado por teste, senão
o primeiro usuário a satisfazer a condição é quem descobre.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import router as iptv_router


class TestARotaSobreviveAoFeedProvado:
    @pytest.mark.asyncio
    async def test_com_vereditos_gravados_a_lista_ainda_responde(self, monkeypatch) -> None:
        """⚠️ O DEFEITO EXATO. Com `provados` NÃO-VAZIO o bloco de promoção
        finalmente executa — e era aí que a rota morria com NameError.

        Este teste falharia (500) contra o código publicado como v489."""
        async def _provados(_sid):
            # Um canal provado — é isto que "liga" o caminho nunca exercitado.
            return {"src1:ch1": True}

        monkeypatch.setattr(iptv_router.quality_store, "proven_feeds", _provados)

        canais = await _rodar_list_channels(monkeypatch)
        assert canais, (
            "a rota não devolveu canais com vereditos presentes — em produção "
            "isto foi HTTP 500 e o app disse 'Nenhum canal nesta fonte' para uma "
            "fonte com 2.228 canais saudáveis"
        )

    @pytest.mark.asyncio
    async def test_sem_vereditos_continua_funcionando(self, monkeypatch) -> None:
        """⚠️ A FRONTEIRA que mascarava tudo: com `provados` vazio o `and` faz
        curto-circuito e o bug fica invisível. Este caso passava ANTES e depois
        — ele existe para provar que o teste acima é o que pega o defeito."""
        async def _vazio(_sid):
            return {}

        monkeypatch.setattr(iptv_router.quality_store, "proven_feeds", _vazio)
        assert await _rodar_list_channels(monkeypatch)


class TestOInvarianteDoPasso1:
    @pytest.mark.asyncio
    async def test_promover_o_proxy_NUNCA_remove_um_feed(self, monkeypatch) -> None:
        """⚠️ A CATRACA DO PASSO 1, do plano original: *"ORDENAR, NUNCA
        REMOVER"*. Um veredito errado pode custar alguns segundos; jamais pode
        tornar um canal inatingível. A cadeia tem de continuar com todos os
        feeds, com o antigo primário virando o primeiro alternativo."""
        async def _provados(_sid):
            return {"src1:ch1": True}

        monkeypatch.setattr(iptv_router.quality_store, "proven_feeds", _provados)
        canais = await _rodar_list_channels(monkeypatch)

        c = canais[0]
        todos = [c.url, *(c.alt_urls or [])]
        assert len(set(todos)) == len(todos), f"URL duplicada na cadeia: {todos}"
        assert len(todos) >= 2, (
            "a cadeia ficou com um único feed após a promoção — se ele falhar "
            "não há para onde ir, e o canal fica inatingível"
        )


async def _rodar_list_channels(monkeypatch):
    """Exercita `list_channels` de verdade com uma fonte mínima em memória.

    ⚠️ REMENDA NO `router` (importados por nome lá), não nos módulos de origem —
    ver `test_o_catalogo_completo_nunca_mais_e_revisto.py` para a armadilha
    inversa e o custo dela (um teste tocando a AWS real).
    """
    async def _meta(_u, _s):
        return {"PK": "IPTV#SRC#src1", "kind": "m3u", "ownerUserId": "u1",
                "access": "server", "country": "BR", "bodyHash": "h1"}

    async def _canais(_sid):
        return [{
            "tvgId": "ch1", "name": "Canal 1", "group": "G",
            "url": "http://origem.exemplo/live/ch1.m3u8",
            "altUrls": ["http://alt.exemplo/ch1.m3u8"],
        }]

    async def _touch(*_a, **_k):
        return None

    monkeypatch.setattr(iptv_router, "_require_owned_source", _meta)
    monkeypatch.setattr(iptv_router, "load_channels", _canais)
    monkeypatch.setattr(iptv_router, "touch_source_seen", _touch)

    resp = await iptv_router.list_channels(
        "src1", user_sub="u1", prefer="ts", platform=None,
    )
    return resp.channels
