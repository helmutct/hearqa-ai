"""A sonda estava presa atrás do refresh, e o cron nunca a alcançava.

O DEFEITO, medido em produção
=============================
A sonda de reprodução (`source_probe`) aprende COMO uma fonte serve seus streams
— container, codec real, se redireciona, se precisa do relay. Sem ela o
serializer entrega URLs no escuro e o player descobre falhando: até 15 s por
canal na escada de recuperação.

Ela rodava dentro do laço de refresh, no MESMO `try`, e sobre a MESMA lista de
candidatos. Duas falhas compostas:

  1. Uma exceção em `_refresh_one_meta` — provedor instável, busca parcial,
     lista vazia — pulava a sonda daquela fonte na varredura inteira. E a fonte
     que mais precisa de perfil é justamente a instável.

  2. O candidato era `due`: quem tem CONTEÚDO velho. A elegibilidade da sonda
     (perfil ausente ou desatualizado) não tem relação com isso, nem com o
     portão de dormência de 30 dias — que existe para não pagar refresh de quem
     não abre o app.

Medido contra produção antes da correção::

    scan_due_sources(portão do refresh)   ->  0 fontes
    elegíveis à sonda                     ->  2 fontes

e uma delas, com 892 canais, estava SEM PERFIL HÁ 38 DIAS. O cron rodou a cada
3 h todo esse tempo e nunca a alcançou.

⚠️ O `probed < 2` FICA. É controle de custo real (a sonda faz até 12 amostras de
rede por fonte) e nada aqui justifica mexer nele.
"""

from __future__ import annotations

import pytest

from hearqa_ai.iptv import router as iptv_router


def _fonte(sid: str, *, probed_at: int | None = None, kind: str = "xtream") -> dict:
    m: dict = {"PK": f"IPTV#SRC#{sid}", "ownerUserId": "u1", "kind": kind,
               "access": "server", "country": "BR"}
    if probed_at is not None:
        m["playbackProfile"] = {"probedAt": probed_at, "schemaVersion": 99}
    return m


class TestASondaNaoDependeMaisDoRefresh:
    @pytest.mark.asyncio
    async def test_uma_fonte_cujo_refresh_FALHA_ainda_e_sondada(
        self, monkeypatch
    ) -> None:
        """⚠️ O DEFEITO EXATO. A fonte instável é a que mais precisa de perfil,
        e era justamente a que o `try` compartilhado pulava."""
        sondadas = _instrumenta(monkeypatch, fontes=[_fonte("s1")], refresh_explode=True)

        await iptv_router.refresh_due(limit=5, source=None, x_internal_token=None)

        assert sondadas == ["s1"], (
            "o refresh levantou e a sonda foi pulada — a fonte instável fica sem "
            "perfil para sempre, e o player descobre tudo falhando"
        )

    @pytest.mark.asyncio
    async def test_a_NUNCA_perfilada_vem_antes_da_desatualizada(
        self, monkeypatch
    ) -> None:
        """`probedAt` ausente vira 0, então a ordenação crescente já a coloca na
        frente — de graça, sem índice novo."""
        antiga = _fonte("velha", probed_at=1)          # perfilada há muito tempo
        nova = _fonte("nunca")                          # sem perfil nenhum
        outra = _fonte("outra", probed_at=2)
        sondadas = _instrumenta(monkeypatch, fontes=[antiga, outra, nova])

        await iptv_router.refresh_due(limit=5, source=None, x_internal_token=None)

        assert "nunca" in sondadas, (
            f"a fonte nunca perfilada ficou de fora ({sondadas}) — ela é a que "
            "serve URLs no escuro hoje"
        )

    @pytest.mark.asyncio
    async def test_o_candidato_NAO_e_mais_o_do_refresh(self, monkeypatch) -> None:
        """⚠️ A SEGUNDA METADE. Em produção o portão do refresh devolvia ZERO
        fontes enquanto duas precisavam de perfil."""
        vistos: dict[str, dict] = {}

        async def _scan(**kw):
            # Duas chamadas distintas: a do refresh e a da sonda.
            vistos["refresh" if kw.get("max_age_seconds") else "sonda"] = kw
            return []

        _instrumenta(monkeypatch, fontes=[], scan=_scan)
        await iptv_router.refresh_due(limit=5, source=None, x_internal_token=None)

        assert "sonda" in vistos, "a sonda não faz mais o próprio scan"
        assert vistos["sonda"].get("active_within_seconds") is None, (
            "a sonda ainda aplica o portão de dormência de 30 dias, que existe "
            "para o REFRESH — uma fonte dormente sem perfil continua invisível"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_o_teto_de_2_sondas_por_varredura_e_respeitado(
        self, monkeypatch
    ) -> None:
        """A sonda faz até 12 amostras de rede por fonte. O teto é custo real."""
        sondadas = _instrumenta(
            monkeypatch, fontes=[_fonte(f"s{i}") for i in range(6)],
        )
        await iptv_router.refresh_due(limit=5, source=None, x_internal_token=None)
        assert len(sondadas) == 2, f"sondou {len(sondadas)} fontes; o teto é 2"

    @pytest.mark.asyncio
    async def test_uma_fonte_JA_perfilada_e_recente_nao_e_resondada(
        self, monkeypatch
    ) -> None:
        """⚠️ A FRONTEIRA: soltar a sonda do refresh não pode virar sondar todo
        mundo toda vez — seriam 12 amostras de rede por fonte, a cada 3 h."""
        import time as _t
        recente = _fonte("fresca", probed_at=int(_t.time()))
        recente["playbackProfile"]["schemaVersion"] = iptv_router.PROBE_SCHEMA_VERSION
        sondadas = _instrumenta(monkeypatch, fontes=[recente])

        await iptv_router.refresh_due(limit=5, source=None, x_internal_token=None)

        assert sondadas == [], (
            "re-sondou uma fonte com perfil fresco e no schema atual — puro "
            "desperdício de rede contra o provedor do usuário"
        )

    @pytest.mark.asyncio
    async def test_uma_sonda_que_LEVANTA_nao_aborta_a_varredura(
        self, monkeypatch
    ) -> None:
        """Mesmo contrato do refresh: uma fonte problemática não pode impedir as
        outras."""
        async def _probe(sid, **_k):
            if sid == "ruim":
                raise RuntimeError("provedor fora")
            return {"ok": True}

        sondadas = _instrumenta(
            monkeypatch, fontes=[_fonte("ruim"), _fonte("boa")], probe=_probe,
        )
        await iptv_router.refresh_due(limit=5, source=None, x_internal_token=None)

        assert "boa" in sondadas, "uma sonda que levantou derrubou a varredura"

    @pytest.mark.asyncio
    async def test_com_source_explicito_nao_ha_scan(self, monkeypatch) -> None:
        """`?source=<id>` é o caminho de 1 GetItem — não pode passar a varrer."""
        chamou = {"v": False}

        async def _scan(**_kw):
            chamou["v"] = True
            return []

        _instrumenta(monkeypatch, fontes=[_fonte("s1")], scan=_scan, com_source=True)
        await iptv_router.refresh_due(limit=5, source="s1", x_internal_token=None)
        assert chamou["v"] is False, "o caminho de fonte única passou a varrer a tabela"


def _instrumenta(monkeypatch, *, fontes: list[dict], refresh_explode: bool = False,
                 probe=None, scan=None, com_source: bool = False) -> list[str]:
    """Isola tudo que sai do processo; devolve a lista de fontes sondadas."""
    sondadas: list[str] = []

    async def _scan_padrao(**_kw):
        return fontes

    async def _refresh(_meta):
        if refresh_explode:
            raise RuntimeError("provedor instável")
        return True

    async def _probe_padrao(sid, **_k):
        sondadas.append(sid)
        return {"ok": True}

    async def _probe_envolvido(sid, **k):
        r = await probe(sid, **k)
        sondadas.append(sid)
        return r

    async def _creds(_owner, _sid):
        return type("c", (), {"password": "x"})()

    async def _meta(sid):
        return fontes[0] if fontes else None

    monkeypatch.setattr(iptv_router, "scan_due_sources", scan or _scan_padrao)
    monkeypatch.setattr(iptv_router, "_refresh_one_meta", _refresh)
    monkeypatch.setattr(
        iptv_router, "probe_and_store_profile",
        _probe_padrao if probe is None else _probe_envolvido,
    )
    monkeypatch.setattr(iptv_router, "get_creds", _creds)
    monkeypatch.setattr(iptv_router, "get_source_meta", _meta)
    return sondadas
