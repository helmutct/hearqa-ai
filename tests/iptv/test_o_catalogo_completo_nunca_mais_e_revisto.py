"""Um catálogo "completo" nunca mais era reaberto — nem quando o provedor crescia.

O DEFEITO, e ele é CIRCULAR
===========================
`enrich_due` (o cron de 3 em 3 horas) pula toda fonte já coberta::

    if st.get("enrichComplete"):
        continue

E quem detecta que o provedor ganhou títulos novos é `index_catalog_chunk` —
que só roda **se o cron não pular**. Uma vez `enrichComplete=True`, a fonte
sai do ciclo para sempre:

    enrichComplete=True -> cron pula -> ninguém indexa -> nada reseta a flag

⚠️ O RESET EXISTE E ESTÁ CORRETO — ele apenas nunca é alcançado.
`catalog_index.py` faz `if matched > 0: enrichComplete = False`, ou seja, um
título novo reabre o trabalho. Mas essa linha vive DENTRO da função que o cron
deixou de chamar.

MEDIDO EM PRODUÇÃO (fonte real, 2026-08-31):

    status gravado em 31/07:  total=18786  enrichComplete=True
    provedor hoje:            total=19002
    -> 216 títulos que o app NUNCA viu, parado há um mês

Rodando o indexador à mão, a primeira passada já devolveu `matched: 353` e
`enrich_complete: false` — havia trabalho pendente o tempo todo, e o cron
rodava 8x/dia sem falhar uma vez (`FailedInvocations` vazio em 7 dias). Um
cron verde que não faz nada é pior que um vermelho.

⚠️ A CONFUSÃO DE CONCEITOS QUE CAUSOU ISSO: `enrichComplete` significa "todos
os títulos QUE EU CONHEÇO têm pôster" — é uma afirmação sobre ENRIQUECIMENTO.
A guarda a usa como se dissesse "não há nada novo no provedor", que é
DESCOBERTA. São perguntas diferentes, e a segunda nunca foi respondida.

⚠️ NÃO É SOBRE UMA FONTE. Todo provedor IPTV adiciona conteúdo — é o produto
que vendem. Qualquer usuário cujo catálogo termine de indexar entra neste
estado e congela ali.
"""

from __future__ import annotations

import time

import pytest

from hearqa_ai.iptv import router as iptv_router


class TestUmCatalogoCompletoVoltaASerVisitado:
    @pytest.mark.asyncio
    async def test_uma_fonte_completa_ha_muito_tempo_e_reindexada(
        self, monkeypatch
    ) -> None:
        """⚠️ O DEFEITO EXATO. `enrichComplete=True` + carimbo velho tem de
        voltar para a fila: é o único caminho que descobre título novo."""
        indexadas: list[str] = []

        await _rodar_cron(
            monkeypatch,
            status={
                "enrichComplete": True,
                "lastIndexedAt": int(time.time()) - 30 * 24 * 3600,  # 30 dias
            },
            indexadas=indexadas,
        )

        assert indexadas, (
            "a fonte foi pulada por estar 'completa' — mas 'completa' fala dos "
            "títulos JÁ CONHECIDOS, não do que o provedor adicionou desde então; "
            "medido em produção: 216 títulos novos invisíveis por um mês"
        )

    @pytest.mark.asyncio
    async def test_uma_fonte_recem_indexada_continua_sendo_pulada(
        self, monkeypatch
    ) -> None:
        """⚠️ A FRONTEIRA QUE PROTEGE O CUSTO, e é o motivo de a guarda existir.

        Reabrir tudo a cada 3 h faria toda fonte completa pagar uma varredura
        do provedor 8x/dia — exatamente o gasto que o comentário original
        ("$0-idle preserved") quer evitar. O que muda é só o CRITÉRIO: de
        "está completa" para "está completa E foi vista há pouco"."""
        indexadas: list[str] = []

        await _rodar_cron(
            monkeypatch,
            status={
                "enrichComplete": True,
                "lastIndexedAt": int(time.time()) - 3600,  # 1 hora
            },
            indexadas=indexadas,
        )

        assert not indexadas, (
            "uma fonte indexada há 1 hora foi reprocessada — isso devolve o "
            "gasto de varrer o provedor 8x/dia que a guarda existe para evitar"
        )

    @pytest.mark.asyncio
    async def test_status_sem_carimbo_e_tratado_como_antigo(
        self, monkeypatch
    ) -> None:
        """⚠️ FALHA PARA O LADO SEGURO. Um status legado sem `lastIndexedAt`
        (ou com 0) não pode ser lido como "recém-visto" — seria o defeito de
        volta, silencioso e só nas linhas mais antigas, que são justamente as
        mais desatualizadas."""
        indexadas: list[str] = []

        await _rodar_cron(
            monkeypatch,
            status={"enrichComplete": True},  # sem lastIndexedAt
            indexadas=indexadas,
        )

        assert indexadas, (
            "um status sem `lastIndexedAt` foi tratado como recém-indexado — "
            "as linhas legadas são as mais desatualizadas de todas"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_fonte_incompleta_continua_passando_direto(
        self, monkeypatch
    ) -> None:
        """O caso comum não pode ter regredido: quem ainda não terminou de
        indexar é processado sempre, sem olhar carimbo nenhum."""
        indexadas: list[str] = []

        await _rodar_cron(
            monkeypatch,
            status={"enrichComplete": False, "lastIndexedAt": int(time.time())},
            indexadas=indexadas,
        )

        assert indexadas, "uma fonte INCOMPLETA deixou de ser indexada"


async def _rodar_cron(monkeypatch, *, status: dict, indexadas: list[str]) -> None:
    """Roda `enrich_due` com uma única fonte candidata e o status dado.

    ⚠️ CADA ALVO É REMENDADO ONDE A REFERÊNCIA REALMENTE VIVE, e os dois casos
    aparecem nesta mesma função:

      * `scan_enrich_due_sources`, `catalog_store` e `get_creds` são importados
        POR NOME no topo do router — a referência é do router, então remendar o
        módulo de origem não faz efeito (o teste roda contra a AWS de verdade,
        que foi o que aconteceu na primeira tentativa aqui).
      * `index_catalog_chunk` é importado DENTRO de `enrich_due` — nunca existe
        como atributo do router, então tem de ser remendado na origem.

    Errar a direção não deixa o teste vermelho: deixa ele silenciosamente
    inútil, ou tocando produção.
    """
    from hearqa_ai.iptv import catalog_index

    async def _scan(**_k):
        return [{
            "PK": "IPTV#SRC#xteste", "ownerUserId": "u1",
            "kind": "xtream", "access": "server", "country": "BR",
        }]

    async def _get_status(_u, _s):
        return dict(status)

    async def _creds(_u, _s):
        return object()

    async def _index(user_id, source_id, _creds_, **_k):
        indexadas.append(source_id)
        return {"done": True, "enrich_complete": True, "enriched": 0, "matched": 0}

    class _Store:
        get_status = staticmethod(_get_status)

    # No ROUTER (importados por nome lá) …
    monkeypatch.setattr(iptv_router, "scan_enrich_due_sources", _scan)
    monkeypatch.setattr(iptv_router, "catalog_store", _Store)
    monkeypatch.setattr(iptv_router, "get_creds", _creds)
    # … e na ORIGEM (importado dentro da função).
    monkeypatch.setattr(catalog_index, "index_catalog_chunk", _index)

    await iptv_router.enrich_due(limit=5, source=None, x_internal_token=None)
