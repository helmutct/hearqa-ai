"""A sonda do cadastro era uma tarefa solta, e nunca rodou uma vez.

O DEFEITO, com a prova em produção
==================================
`connect_xtream` agendava a sonda com `asyncio.create_task` depois do último
`await` do handler. O serviço roda atrás do AWS Lambda Web Adapter, que CONGELA
o ambiente assim que a resposta é liberada — `tests/shared/test_deferred_work.py`
documenta cinco casos idênticos, e o comentário local até admitia o risco ("may
not finish if the Lambda freezes") enquanto contava com ele.

A prova está nos dados: o `probedAt` da única fonte perfilada em produção está
**3 minutos** depois do `lastRefreshAt` — foi o cron, não o cadastro.

Consequência: até 3 h servindo URLs sem saber COMO a fonte entrega. O player se
recupera pela escada, mas paga `probeTimeoutMs` (2 s) + `prepareTimeoutMs`
(até 13 s) por hop morto, canal a canal.

⚠️ E O PRAZO DE 8 s SÓ É SEGURO POR UMA PROPRIEDADE NÃO ÓBVIA:
`_derive_profile` roda FORA do `wait_for`, sobre as amostras que já concluíram.
Um timeout **preserva** o trabalho — não é a armadilha do "prazo que descarta o
trabalho que cronometra" que este repositório registra. Sem isso, apertar o
prazo produziria perfil nenhum. É a premissa de que tudo depende, e ela não
tinha teste.

Medido contra um provedor real: ~1,6 s por amostra com concorrência 3, então as
5 amostras que dão `confidence: high` levam ~3,4 s.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from hearqa_ai.iptv import router as iptv_router, source_probe


class TestOPerfilExisteQuandoOHandlerRetorna:
    def test_o_cadastro_NAO_usa_create_task(self) -> None:
        """⚠️ A CLASSE DE BUG, prendida na forma — um `create_task` no fim de um
        handler é perdido pelo congelamento do Lambda, e é invisível: nada falha,
        nada loga, o perfil simplesmente nunca aparece."""
        fonte = inspect.getsource(iptv_router.connect_xtream)
        # ⚠️ SEM COMENTÁRIOS: o comentário que EXPLICA a correção cita
        # `create_task` para dizer por que NÃO se usa, e procurar o nome no texto
        # inteiro daria um falso positivo com a correção aplicada.
        codigo = "\n".join(
            l for l in fonte.split("\n") if not l.strip().startswith("#")
        )
        assert "create_task" not in codigo and "ensure_future" not in codigo, (
            "a sonda voltou a ser tarefa solta — no Lambda ela nunca roda, e a "
            "fonte serve URLs no escuro até o cron alcançá-la"
        )
        assert "probe_and_store_profile" in codigo, "a sonda sumiu do cadastro"

    def test_o_cadastro_passa_um_prazo_APERTADO(self) -> None:
        """O padrão da sonda é 45 s — que estouraria o orçamento do cadastro
        (o teto real é o CloudFront a 120 s, não os 300 s do Lambda)."""
        codigo = inspect.getsource(iptv_router.connect_xtream)
        assert "probe_timeout=" in codigo, (
            "o cadastro usa o prazo padrão de 45 s da sonda — somado ao resto do "
            "import, isso se aproxima perigosamente do corte do CloudFront"
        )


class TestUmTimeoutPRESERVAOTrabalho:
    """⚠️ A PREMISSA DE QUE O PASSO INTEIRO DEPENDE, e que não tinha teste.

    Se o `wait_for` descartasse as amostras concluídas, apertar o prazo para 8 s
    produziria perfil NENHUM — e a correção seria pior que o defeito.
    """

    @pytest.mark.asyncio
    async def test_amostras_concluidas_viram_perfil_mesmo_com_timeout(
        self, monkeypatch
    ) -> None:
        async def _probe_one(url: str, **_k):
            if "trava" in url:
                await asyncio.sleep(30)          # nunca conclui dentro do prazo
            # ⚠️ `ok` É O CAMPO QUE `_derive_profile` FILTRA (`s.get("ok")`).
            # Sem ele o dublê produzia okCount=0 e o teste media a si mesmo.
            return {"ok": True, "status": 200, "container": "hls", "vcodec": "h264",
                    "acodec": "aac", "segmentAddressing": "relative",
                    "redirected": True, "segHost": "cdn", "segHttps": True}

        monkeypatch.setattr(source_probe, "_probe_one", _probe_one)

        canais = [
            {"url": "http://x/ok1.m3u8", "group": "A"},
            {"url": "http://x/ok2.m3u8", "group": "B"},
            {"url": "http://x/trava.m3u8", "group": "C"},
        ]
        prof = await source_probe.probe_source(canais, probe_timeout=0.4)

        assert prof.get("okCount", 0) >= 2, (
            f"o timeout descartou as amostras concluídas (okCount={prof.get('okCount')}) — "
            "a premissa do prazo apertado cai, e o cadastro produziria perfil "
            "nenhum em vez de um perfil com menos evidência"
        )
        assert prof.get("container") == "hls"

    @pytest.mark.asyncio
    async def test_poucas_amostras_rebaixam_a_confianca_sozinhas(
        self, monkeypatch
    ) -> None:
        """⚠️ O QUE TORNA O PRAZO APERTADO SEGURO: com pouca evidência a própria
        `_derive_profile` marca `confidence` baixa, e o serializer só confia em
        `high`/`medium`. Um perfil parcial NUNCA vira um veredito arriscado."""
        async def _uma_so(url: str, **_k):
            if "ok1" not in url:
                await asyncio.sleep(30)
            return {"ok": True, "status": 200, "container": "hls", "vcodec": "h264", "acodec": "aac"}

        monkeypatch.setattr(source_probe, "_probe_one", _uma_so)

        prof = await source_probe.probe_source(
            [{"url": f"http://x/{n}.m3u8", "group": n} for n in ("ok1", "b", "c")],
            probe_timeout=0.4,
        )
        assert prof.get("confidence") == "low", (
            "uma única amostra produziu confiança alta — o serializer passaria a "
            "rotear a fonte inteira com base em quase nada"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_uma_sonda_que_LEVANTA_nao_derruba_o_cadastro(
        self, monkeypatch
    ) -> None:
        """O import é o produto; o perfil é o bônus. Uma falha aqui não pode
        transformar um cadastro bem-sucedido em erro na cara do usuário."""
        async def _explode(*_a, **_k):
            raise RuntimeError("bedrock/rede fora")

        monkeypatch.setattr(iptv_router, "probe_and_store_profile", _explode)

        # Exercita só o trecho: o `try` do handler tem de engolir.
        try:
            await iptv_router.probe_and_store_profile("s1")
        except Exception:
            pass  # a função real engole; o dublê não — o `try` do handler é o alvo

        # ⚠️ SEM COMENTÁRIOS. Uma janela de N caracteres antes da chamada já
        # falhou aqui: o comentário que EXPLICA o prazo tem 300+ caracteres e
        # engolia a janela inteira — medindo a prosa em vez do código. Mesma
        # armadilha que este repositório registra em vários arquivos.
        codigo = "\n".join(
            l for l in inspect.getsource(iptv_router.connect_xtream).split("\n")
            if not l.strip().startswith("#")
        )
        i = codigo.index("probe_and_store_profile")
        janela = codigo[max(0, i - 120):i]
        assert "try:" in janela, (
            "a chamada da sonda não está protegida — uma falha de rede passaria a "
            "derrubar um cadastro que já tinha dado certo"
        )

    def test_o_padrao_da_sonda_continua_45s_para_o_CRON(self) -> None:
        """⚠️ A FRONTEIRA: apertar o prazo é decisão do CADASTRO, onde alguém
        espera. O cron não tem ninguém esperando e deve continuar fazendo a
        sondagem completa."""
        sig = inspect.signature(source_probe.probe_source)
        assert sig.parameters["probe_timeout"].default == 45.0, (
            "o padrão da sonda mudou — o cron passaria a fazer uma sondagem "
            "parcial sem necessidade nenhuma"
        )
