"""Colar `https://` num painel que só serve HTTP matava o cadastro.

O DEFEITO, com a prova em produção
==================================
Três fontes estão gravadas com `status=error` desde 2026-07-24, todas do mesmo
dono, todas no mesmo minuto. MEDIDO com `nc` contra os hosts reais:

    jt0x.com:80      ABERTA     <- a fonte que FUNCIONA (892 canais)
    jt0x.com:443     fechada    <- fonte com status=error
    trelx11.com:80   ABERTA
    trelx11.com:443  fechada    <- fonte com status=error

O MESMO painel funciona em HTTP e falha em HTTPS. Não é credencial, não é
assinatura vencida, não é geografia: **a porta 443 não existe nesses
servidores**. Painel IPTV servindo só HTTP é o caso comum do ecossistema, não a
exceção.

`parse_host_port_scheme` respeita o que o usuário digitou — se ele cola
`https://painel.com`, o cadastro usa 443 e NUNCA tenta HTTP. E o usuário digita
https por hábito, porque é o que se aprende a fazer em qualquer outro site.

⚠️ E A MENSAGEM DE ERRO MANDA ELE OLHAR O LUGAR CERTO PELO MOTIVO ERRADO:
"We couldn't reach that server. Check the address and try again." — mas o
endereço ESTÁ correto. Ele relê, não vê erro nenhum, e desiste. Três vezes
seguidas, no mesmo minuto, foi exatamente isso.

⚠️ POR QUE `ACCESS_CLIENT` NÃO SALVA ESTE CASO. O app já tem um caminho honesto
para "bloqueado a partir do datacenter": adia a validação para o app na rede de
casa (`egress.py`, *"Honest, not an error"*). Mas ele depende de uma RESPOSTA
HTTP para classificar. Em HTTPS contra uma porta fechada não há conexão alguma
— vira `ACCESS_ERROR` antes de qualquer classificação. O usuário nem chega ao
caminho generoso.

⚠️ ISTO NÃO É SOBRE UM PROVEDOR. A regra "tentar HTTP quando HTTPS não conecta"
vale para qualquer painel do mundo; o que varia é só quantos deles servem TLS.
E a direção é deliberadamente ASSIMÉTRICA — ver o teste de fronteira.
"""

from __future__ import annotations

import httpx
import pytest

from hearqa_ai.iptv import xtream


class TestOEsquemaCaiParaHTTP:
    @pytest.mark.asyncio
    async def test_https_que_nao_conecta_tenta_http(self, monkeypatch) -> None:
        """⚠️ O DEFEITO EXATO. A porta 443 recusa; a 80 responde. O cadastro tem
        de chegar ao painel, não morrer no primeiro esquema."""
        tentados: list[str] = []

        async def _fetch(url: str, *_a, **_k):
            tentados.append(url)
            if url.startswith("https://"):
                raise httpx.ConnectError("connection refused")
            return (
                b'{"user_info":{"auth":1,"status":"Active"}}',
                xtream.egress.ACCESS_SERVER,
            )

        monkeypatch.setattr(xtream.egress, "fetch_classified", _fetch)

        creds = xtream.XtreamCreds(
            host="painel.exemplo", port=443, scheme="https",
            username="u", password="p",
        )
        await xtream.validate_login(creds, country=None)

        assert any(u.startswith("http://") for u in tentados), (
            "só o esquema digitado foi tentado — um painel que serve apenas HTTP "
            "fica inatingível, e a mensagem manda o usuário conferir um endereço "
            "que está correto (3 fontes assim em produção desde julho)"
        )

    @pytest.mark.asyncio
    async def test_o_esquema_que_funcionou_e_o_que_fica_gravado(
        self, monkeypatch
    ) -> None:
        """⚠️ SEM ISTO A CORREÇÃO É INÚTIL. Se o cadastro toca via HTTP mas grava
        `https://` na fonte, todo refresh e toda sondagem futura voltam a bater
        na porta fechada — o cadastro "funciona" uma vez e a fonte apodrece."""

        async def _fetch(url: str, *_a, **_k):
            if url.startswith("https://"):
                raise httpx.ConnectError("connection refused")
            return (
                b'{"user_info":{"auth":1,"status":"Active"}}',
                xtream.egress.ACCESS_SERVER,
            )

        monkeypatch.setattr(xtream.egress, "fetch_classified", _fetch)

        creds = xtream.XtreamCreds(
            host="painel.exemplo", port=443, scheme="https",
            username="u", password="p",
        )
        await xtream.validate_login(creds, country=None)

        assert creds.scheme == "http", (
            f"o cadastro validou por HTTP mas a fonte ficou com scheme={creds.scheme!r} "
            "— o refresh e a sonda voltam à porta fechada, e a fonte morre depois "
            "de um cadastro aparentemente bem-sucedido"
        )
        assert creds.port == 80, (
            f"port={creds.port} — trocar o esquema sem trocar a porta continua "
            "batendo em 443"
        )


class TestOQueNAOPodeQUEBRAR:
    @pytest.mark.asyncio
    async def test_http_NAO_e_promovido_para_https(self, monkeypatch) -> None:
        """⚠️ A FRONTEIRA, E ELA É DELIBERADAMENTE ASSIMÉTRICA.

        Descer de HTTPS para HTTP é recuperar um painel inatingível. SUBIR de
        HTTP para HTTPS seria mandar credenciais para uma porta que o usuário
        não escolheu, possivelmente com certificado inválido — e no Tizen um
        cert ruim é insalvável (não há bypass de TLS). Se o usuário digitou
        HTTP, HTTP é o que se tenta."""
        tentados: list[str] = []

        async def _fetch(url: str, *_a, **_k):
            tentados.append(url)
            raise httpx.ConnectError("connection refused")

        monkeypatch.setattr(xtream.egress, "fetch_classified", _fetch)

        creds = xtream.XtreamCreds(
            host="painel.exemplo", port=80, scheme="http",
            username="u", password="p",
        )
        with pytest.raises(xtream.XtreamError):
            await xtream.validate_login(creds, country=None)

        assert not any(u.startswith("https://") for u in tentados), (
            "um cadastro HTTP foi promovido a HTTPS — manda credenciais por uma "
            "porta que o usuário não pediu"
        )
        # ⚠️ ESTA SEGUNDA ASSERÇÃO EXISTE PORQUE UMA MUTAÇÃO SOBREVIVEU.
        # Removi a guarda `creds.scheme == "https"` e os 5 testes continuaram
        # verdes: o `alt` é construído com `scheme="http"` fixo, então um creds
        # HTTP só retentava HTTP — nunca virava HTTPS, e a asserção acima não
        # tinha como falhar. Ela estava certa sobre o comportamento e cega
        # quanto à guarda.
        #
        # O que a guarda REALMENTE compra é não repetir a MESMA requisição: sem
        # ela, todo painel HTTP fora do ar é consultado duas vezes, dobrando a
        # espera de quem cadastra exatamente no caminho mais lento que existe
        # (o timeout).
        assert len(tentados) == 1, (
            f"{len(tentados)} tentativas idênticas para o mesmo esquema — o "
            "retry só faz sentido quando MUDA alguma coisa; repetido, ele apenas "
            "dobra o tempo de espera num cadastro que já vai falhar"
        )

    @pytest.mark.asyncio
    async def test_credencial_errada_continua_sendo_credencial_errada(
        self, monkeypatch
    ) -> None:
        """⚠️ A REGRESSÃO MAIS PROVÁVEL: transformar todo erro em 'tenta o outro
        esquema'. Um painel que RESPONDE e rejeita a senha é uma resposta
        definitiva — repetir em HTTP só dobra a latência e esconde a causa."""
        tentados: list[str] = []

        async def _fetch(url: str, *_a, **_k):
            tentados.append(url)
            return (
                b'{"user_info":{"auth":0}}',
                xtream.egress.ACCESS_SERVER,
            )

        monkeypatch.setattr(xtream.egress, "fetch_classified", _fetch)

        creds = xtream.XtreamCreds(
            host="painel.exemplo", port=443, scheme="https",
            username="u", password="errada",
        )
        with pytest.raises(xtream.XtreamError, match="[Ww]rong username or password"):
            await xtream.validate_login(creds, country=None)

        assert len(tentados) == 1, (
            f"{len(tentados)} tentativas para uma senha errada — o painel já "
            "respondeu, e repetir esconde a causa real atrás de latência"
        )

    @pytest.mark.asyncio
    async def test_bloqueio_de_borda_continua_indo_para_o_cliente(
        self, monkeypatch
    ) -> None:
        """⚠️ NÃO PODE CANIBALIZAR O CAMINHO GENEROSO. `ACCESS_CLIENT` significa
        "só a rede de casa alcança" e devolve `None` SEM erro — é o desenho
        honesto que já existe. O retry de esquema não pode transformá-lo em
        falha."""

        async def _fetch(_url: str, *_a, **_k):
            return None, xtream.egress.ACCESS_CLIENT

        monkeypatch.setattr(xtream.egress, "fetch_classified", _fetch)

        creds = xtream.XtreamCreds(
            host="painel.exemplo", port=443, scheme="https",
            username="u", password="p",
        )
        info, access = await xtream.validate_login(creds, country=None)
        assert access == xtream.egress.ACCESS_CLIENT and info is None, (
            "o bloqueio de borda deixou de adiar para o app de casa — o usuário "
            "passa a ver um erro onde antes o cadastro seguia"
        )
