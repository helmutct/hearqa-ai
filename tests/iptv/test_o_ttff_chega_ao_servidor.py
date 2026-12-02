"""O tempo até o primeiro quadro é medido no aparelho e nunca chegava aqui.

POR QUE ESTE CAMPO EXISTE
=========================
`avplay.ts` já calculava o TTFF com precisão (`Date.now() - this.openStartAt`
na transição para o primeiro quadro) e o emitia como evento `PlayerPerf`. Esse
número morria no aparelho: `PlayQuality` — o objeto que de fato VIAJA — não
tinha campo de tempo.

⚠️ NUMA TV SAMSUNG DE VAREJO ISSO O TORNA INOBSERVÁVEL. Verificado na
UE32T4305AKXXC (Tizen 5.5): `sdb capability` devolve `secure_protocol:enabled`
e, com ele, o firmware bloqueia `sdb shell` (nem `echo` responde), `dlog`
(vazio) e o inspector remoto (nenhuma porta abre). `tizen install`/`run`
continuam funcionando, o que engana — parece conexão boa. Esta rota é o ÚNICO
canal de observação que sobra.

E o TTFF é justamente a métrica da queixa que originou o trabalho: "quando o
usuário clica em reproduzir, sempre demora muito". Sem ele aqui, não há como
provar que as correções de reprodução melhoraram algo — só impressão.

⚠️ TELEMETRIA, NUNCA REPRODUÇÃO. Um campo a mais num POST que já acontece;
nada aqui pode influenciar o que toca ou a ordem da cadeia de feeds.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv.router import QualityVerdict


class TestOCampoEAceito:
    def test_um_veredito_com_ttff_e_aceito(self) -> None:
        v = QualityVerdict(channel_key="ch1", played=True, ttff_ms=2400)
        assert v.ttff_ms == 2400

    def test_o_campo_continua_OPCIONAL(self) -> None:
        """⚠️ A FRONTEIRA DE COMPATIBILIDADE. Uma TV com o app ANTIGO instalado
        continua postando sem `ttff_ms` — e há uma versão do app em cada
        aparelho do mundo, atualizadas em momentos diferentes. Torná-lo
        obrigatório rejeitaria (422) a telemetria de todos eles, derrubando
        junto a lição aprendida (`used_proxy`) que já funciona."""
        v = QualityVerdict(channel_key="ch1", played=True)
        assert v.ttff_ms is None

    @pytest.mark.parametrize("mau", [-1, 600_001])
    def test_valores_absurdos_sao_rejeitados(self, mau: int) -> None:
        """Negativo é relógio andando para trás; acima de 10 min é relógio
        errado, não sintonia lenta. Um outlier desses envenena qualquer média."""
        with pytest.raises(Exception):
            QualityVerdict(channel_key="ch1", played=True, ttff_ms=mau)


class TestSoGravaQuandoTocou:
    """⚠️ O PONTO SUTIL, e o que uma média errada custaria.

    Sem primeiro quadro não existe "tempo até o primeiro quadro". Gravar 0
    numa falha o faria entrar nas estatísticas como INSTANTÂNEO — e justamente
    nos casos mais lentos, porque a escada de heal roda inteira (probe 2 s +
    prepare até 13 s por hop) ANTES de desistir. A métrica mentiria a favor
    exatamente onde o app é pior.
    """

    async def _gravado(self, monkeypatch, verdict: dict) -> dict:
        """Roda `record_verdict` DE VERDADE e devolve os `:values` que ela
        mandaria ao DynamoDB.

        ⚠️ NÃO REIMPLEMENTA O `if`. Uma versão anterior deste teste copiava a
        condição de produção para dentro do helper — o que o deixaria verde com
        o código real deletado. Este repositório já registra exatamente esse
        erro; aqui o único jeito de passar é a produção montar a expressão.
        """
        from hearqa_ai.iptv import quality_store

        capturado: dict = {}

        async def _update_item(_pk, _sk, **kw):
            capturado.update(kw)
            return {"Attributes": {}}

        # ⚠️ NO `quality_store`, não em `shared.dynamodb`: `update_item` é
        # importado POR NOME lá (linha 31), então a referência é do módulo que
        # o usa. Remendar a origem não teria efeito — e o teste iria à AWS real.
        monkeypatch.setattr(quality_store, "update_item", _update_item)
        await quality_store.record_verdict("src1", {"channel_key": "ch1", **verdict})
        return capturado

    @pytest.mark.asyncio
    async def test_tocou_com_tempo_grava(self, monkeypatch) -> None:
        kw = await self._gravado(monkeypatch, {"played": True, "ttff_ms": 1800})
        assert "ttffMs = :tf" in kw.get("update_expression", "")
        assert kw["expression_attribute_values"][":tf"] == 1800

    @pytest.mark.asyncio
    async def test_falhou_NAO_grava_mesmo_com_tempo(self, monkeypatch) -> None:
        kw = await self._gravado(monkeypatch, {"played": False, "ttff_ms": 1800})
        assert ":tf" not in kw.get("expression_attribute_values", {}), (
            "uma sintonia que FALHOU gravou TTFF — entra na média como se tivesse "
            "tocado, e some justamente o caso lento que queremos enxergar"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("v", [{}, {"ttff_ms": 0}, {"ttff_ms": None}])
    async def test_ausente_ou_zero_nao_grava(self, monkeypatch, v: dict) -> None:
        """`androidExo.ts` não emite perf nenhum hoje — ausente tem de continuar
        ausente, nunca virar 0."""
        kw = await self._gravado(monkeypatch, {"played": True, **v})
        assert ":tf" not in kw.get("expression_attribute_values", {})


class TestQuantosPalpitesAteAcertar:
    """⚠️ A MÉTRICA DA QUEIXA ORIGINAL, e ela NÃO é a velocidade quando acerta.

    O custo de um palpite errado é um timeout inteiro: Tizen paga probe 2 s +
    prepare 13 s (`LIVE_POLICY`), Android paga connectTimeout de 15 s (ou até
    20 s travado em buffering). Com 3 candidatos o pior caso passa de 40 s, e
    `totalBudgetMs` é `null` no modo ao vivo — não há teto.

    `used_proxy` NÃO responde isso: o proxy é sempre o ÚLTIMO candidato, então
    `false` significa apenas "não chegou ao fim da cadeia". Nos 12 canais
    medidos em 2026-09-01, TODOS deram `used_proxy: false` — e por isso a
    varredura mediu só o caminho feliz e não reproduziu a demora relatada.
    """

    @pytest.mark.asyncio
    async def test_acertou_de_primeira_grava_ZERO(self, monkeypatch) -> None:
        """⚠️ O CASO QUE UM TESTE DE TRUTHINESS QUEBRARIA. 0 é o valor MAIS
        informativo ("acertou de primeira"); descartá-lo enviesaria a
        estatística inteira para "o app erra sempre"."""
        kw = await self._gravado(monkeypatch, {"played": True, "feed_idx": 0})
        assert kw["expression_attribute_values"][":fi"] == 0, (
            "feed_idx=0 não foi gravado — some justamente o caso BOM, e a "
            "métrica passa a dizer que o app erra sempre"
        )

    @pytest.mark.asyncio
    async def test_errou_o_primeiro_grava_UM(self, monkeypatch) -> None:
        kw = await self._gravado(monkeypatch, {"played": True, "feed_idx": 1})
        assert kw["expression_attribute_values"][":fi"] == 1

    @pytest.mark.asyncio
    async def test_ausente_nao_grava(self, monkeypatch) -> None:
        """Um motor que não informa (Tizen/web hoje) não pode virar 0 — seria
        inventar a melhor notícia possível."""
        kw = await self._gravado(monkeypatch, {"played": True})
        assert ":fi" not in kw.get("expression_attribute_values", {})

    def test_valores_absurdos_sao_rejeitados(self) -> None:
        """Uma cadeia real tem 3-6 feeds; 99 é dado corrompido, e um outlier
        desses envenena qualquer média."""
        for mau in (-1, 16):
            with pytest.raises(Exception):
                QualityVerdict(channel_key="ch1", played=True, feed_idx=mau)

    async def _gravado(self, monkeypatch, verdict: dict) -> dict:
        from hearqa_ai.iptv import quality_store

        capturado: dict = {}

        async def _update_item(_pk, _sk, **kw):
            capturado.update(kw)
            return {"Attributes": {}}

        monkeypatch.setattr(quality_store, "update_item", _update_item)
        await quality_store.record_verdict("src1", {"channel_key": "ch1", **verdict})
        return capturado
