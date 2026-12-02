"""NENHUM veredito de qualidade jamais foi gravado — `ttl` é palavra reservada.

O DEFEITO
=========
`record_verdict` monta a expressão com o nome do atributo cru::

    sets = ["channelKey = :ck", ..., "ttl = :exp", "ttlSeconds = :exp"]

`ttl` é **palavra reservada no DynamoDB**. Toda chamada morria com::

    ValidationException: Invalid UpdateExpression:
    Attribute name is a reserved keyword; reserved keyword: ttl

⚠️ E FALHAVA EM SILÊNCIO. A rota devolve `204` porque o `record_verdict` tem um
`except` de "best-effort — telemetry must never break playback". A intenção é
certa (telemetria não pode derrubar reprodução), mas o efeito foi esconder um
recurso 100% quebrado por tempo indeterminado: o servidor respondia "ok" para
um cliente que tinha acabado de tocar, e nada era gravado.

MEDIDO em 2026-09-01: um Galaxy S23 FE tocou um canal com imagem perfeita, o
`POST /quality` respondeu **HTTP 204**, e a tabela seguiu com **0 linhas**.
Executar `record_verdict` diretamente revelou a exceção acima.

⚠️ A CONSEQUÊNCIA REAL É O PASSO 1 INTEIRO. `quality_store` é o que alimenta
`proven_feeds` — a "lição aprendida cross-user" que entrega o feed já provado
como primário para TODOS os aparelhos na PRIMEIRA sintonia. Com a escrita
quebrada não havia o que aprender: cada TV do mundo continuava re-descobrindo
a cadeia do zero, pagando `probeTimeoutMs` + `prepareTimeoutMs` por hop morto.
O `IPTV#QUALITY: 0 linhas` parecia "ninguém tocou ainda" e era "nada nunca
gravou".

⚠️ `ttlSeconds` NÃO é reservado — só `ttl`. Um teste que verificasse apenas
"existe alguma expressão de TTL" passaria com o bug intacto.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import quality_store


async def _capturado(monkeypatch, verdict: dict) -> dict:
    """Roda `record_verdict` de verdade e devolve o que ela mandaria ao DynamoDB."""
    got: dict = {}

    async def _update_item(_pk, _sk, **kw):
        got.update(kw)
        return {"Attributes": {}}

    monkeypatch.setattr(quality_store, "update_item", _update_item)
    await quality_store.record_verdict("src1", {"channel_key": "ch1", **verdict})
    return got


class TestAExpressaoENoMinimoVALIDA:
    @pytest.mark.asyncio
    async def test_nenhum_nome_reservado_aparece_cru_na_expressao(self, monkeypatch) -> None:
        """⚠️ O DEFEITO EXATO. A lista abaixo são as palavras reservadas do
        DynamoDB que este código realmente usa ou tende a usar. Um nome cru aqui
        NÃO dá erro de teste nem de tipo — dá `ValidationException` em runtime,
        engolida pelo `except` best-effort."""
        kw = await _capturado(monkeypatch, {"played": True})
        expr = kw.get("update_expression", "")
        nomes = kw.get("expression_attribute_names") or {}

        import re
        reservadas = {"ttl", "status", "timestamp", "name", "size", "value", "count", "source", "url", "data", "type", "year", "hour"}
        # tokens do lado ESQUERDO de cada `=` na expressão (o nome do atributo)
        crus = {
            m.group(1).lower()
            for m in re.finditer(r"(?:^|,|\s)([A-Za-z_][A-Za-z0-9_]*)\s*=", expr)
        }
        ofensores = sorted(crus & reservadas)
        assert not ofensores, (
            f"nome(s) reservado(s) crus na UpdateExpression: {ofensores} — o "
            f"DynamoDB rejeita a chamada INTEIRA com ValidationException, e o "
            f"`except` best-effort a esconde (a rota ainda devolve 204). "
            f"Use um placeholder em expression_attribute_names. expr={expr!r} "
            f"names={nomes!r}"
        )


    @pytest.mark.asyncio
    async def test_nenhum_valor_declarado_fica_sem_uso(self, monkeypatch) -> None:
        """⚠️ O SEGUNDO BUG, escondido atrás do primeiro. O DynamoDB também
        rejeita a chamada inteira quando um `:valor` é declarado e não aparece
        na expressão::

            ValidationException: Value provided in ExpressionAttributeValues
            unused in expressions: keys: {:one, :zero}

        `:one`/`:zero` existiam para um `if_not_exists` que o COMENTÁRIO na
        função descreve mas que nunca foi escrito — o mesmo padrão de "comentário
        descreve código que não está lá" que este repositório já registra.

        Só apareceu depois de consertar o `ttl`: dois defeitos fatais no mesmo
        caminho, e o primeiro escondia o segundo. É por isso que a verificação
        tem de ser contra o DynamoDB de verdade, não só contra o teste."""
        kw = await _capturado(monkeypatch, {"played": True})
        expr = kw.get("update_expression", "")
        declarados = set(kw.get("expression_attribute_values") or {})
        sem_uso = sorted(v for v in declarados if v not in expr)
        assert not sem_uso, (
            f"valores declarados e não usados: {sem_uso} — o DynamoDB rejeita a "
            f"chamada INTEIRA, e o `except` best-effort esconde. expr={expr!r}"
        )

    @pytest.mark.asyncio
    async def test_o_ttl_continua_sendo_gravado(self, monkeypatch) -> None:
        """⚠️ A FRONTEIRA: consertar não pode ser "apagar o campo". O `ttl` é o
        que faz o DynamoDB expirar vereditos velhos sozinho — sem ele a tabela
        cresce para sempre."""
        kw = await _capturado(monkeypatch, {"played": True})
        expr = kw.get("update_expression", "")
        nomes = kw.get("expression_attribute_names") or {}
        # Ou via placeholder (#ttl = :exp) ou por outro nome — o que importa é
        # que o atributo `ttl` continue sendo escrito.
        escreve_ttl = "ttl" in {v.lower() for v in nomes.values()} or "ttlSeconds" in expr
        assert escreve_ttl, "o TTL deixou de ser gravado — a tabela passa a crescer sem limite"

    @pytest.mark.asyncio
    async def test_os_contadores_continuam_intactos(self, monkeypatch) -> None:
        """`plays`/`fails`/`stalls` são o que `proven_feeds` lê (`plays > 0`)
        para promover o feed provado. Se a correção mexesse neles, o Passo 1
        continuaria sem funcionar por outro motivo."""
        kw = await _capturado(monkeypatch, {"played": True})
        expr = kw.get("update_expression", "")
        for c in ("plays", "fails", "stalls"):
            assert c in expr, f"o contador {c} sumiu da expressão"

    @pytest.mark.asyncio
    async def test_o_ttff_sobrevive_a_correcao(self, monkeypatch) -> None:
        kw = await _capturado(monkeypatch, {"played": True, "ttff_ms": 2400})
        assert kw["expression_attribute_values"][":tf"] == 2400
