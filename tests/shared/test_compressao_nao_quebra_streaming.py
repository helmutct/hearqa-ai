"""Comprimir JSON grande sem quebrar o SSE.

O CUSTO QUE ISTO ATACA, medido contra produção
==============================================
Uma lista de 2.207 itens — a maior resposta JSON do serviço na época, de uma
superfície que saiu em 2026-12 — viajava sem compressão nenhuma::

    sem compressão   1.742 KB
    com gzip -6        278 KB   (−84%)

A superfície medida saiu; a propriedade não era dela. Catálogo, playlist e
busca continuam gerando JSON grande, e o SSE continua não podendo ser
comprimido — é isso que estes testes prendem.

⚠️ E O CAMINHO ÓBVIO ESTÁ FECHADO, DUAS VEZES:

  * `compress = true` no CDN quebraria o SSE do live-AI — a mesma
    distribuição servia os dois, e o comentário do Terraform dizia isso.
  * `GZipMiddleware` do Starlette comprime streaming também: lido o fonte,
    `apply_compression` recebe `more_body` e age igual.

Então este middleware decide pelo CONTENT-TYPE, e estes testes existem para
provar que ele não regride para "comprime tudo".
"""

from __future__ import annotations

import gzip

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from hearqa_ai.shared.compression import GzipJsonMiddleware

_GRANDE = {"channels": [{"name": f"Canal {i}", "url": f"http://x/{i}"} for i in range(400)]}


def _app() -> TestClient:
    async def lista(_req):
        return JSONResponse(_GRANDE)

    async def curta(_req):
        return JSONResponse({"ok": True})

    async def sse(_req):
        async def gen():
            for i in range(5):
                yield f"data: {i}\n\n".encode()

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def json_streaming(_req):
        # ⚠️ O CASO QUE O CONTENT-TYPE NÃO PEGA: streaming cujo tipo É
        # comprimível. Um export longo, um NDJSON. A guarda do
        # `content-length` é a ÚNICA que o barra — mutação testada: sem ela,
        # este caso passa e a resposta é bufferizada até o fim.
        async def gen():
            for i in range(300):
                yield b'{"n":%d}\n' % i

        return StreamingResponse(gen(), media_type="application/json")

    async def json_streaming_gordo(_req):
        # ⚠️ O PRIMEIRO PEDAÇO PASSA DO MÍNIMO. O teste com pedaços de 8 bytes
        # não distinguia nada: o `len(corpo) >= minimo` já barrava, então
        # remover as DUAS guardas de streaming deixava a suíte verde. Um
        # export real manda blocos grandes, e é esse o caso que importa.
        async def gen():
            yield b'[' + b'{"n":0},' * 400
            for i in range(20):
                yield b'{"n":%d},' % i
            yield b'{"n":999}]'

        return StreamingResponse(gen(), media_type="application/json")

    async def video(_req):
        return StreamingResponse(iter([b"\x47" * 4000]), media_type="video/mp2t")

    app = Starlette(routes=[
        Route("/lista", lista), Route("/curta", curta),
        Route("/sse", sse), Route("/video", video),
        Route("/ndjson", json_streaming),
        Route("/ndjson-gordo", json_streaming_gordo),
    ])
    app.add_middleware(GzipJsonMiddleware)
    return TestClient(app)


class TestOQueDEVEComprimir:
    def test_json_grande_e_comprimido(self) -> None:
        r = _app().get("/lista", headers={"Accept-Encoding": "gzip"})
        assert r.headers.get("content-encoding") == "gzip"
        # O TestClient descomprime sozinho, então o ganho se mede no header.
        assert int(r.headers["content-length"]) < len(r.content) / 3, (
            "comprimiu menos de 3x um JSON altamente repetitivo — algo está errado"
        )

    def test_o_conteudo_sobrevive_intacto(self) -> None:
        r = _app().get("/lista", headers={"Accept-Encoding": "gzip"})
        assert r.json() == _GRANDE

    def test_declara_Vary(self) -> None:
        """⚠️ Sem `Vary: Accept-Encoding` um cache intermediário serve bytes
        gzipados a um cliente que não os pediu — a mesma URL tem duas respostas
        possíveis."""
        r = _app().get("/lista", headers={"Accept-Encoding": "gzip"})
        assert "accept-encoding" in r.headers.get("vary", "").lower()


class TestOQueNAOPodeSerComprimido:
    """⚠️ A razão de este arquivo existir."""

    def test_SSE_nunca_e_comprimido(self) -> None:
        """Comprimir um event-stream é segurá-lo até o fim — e o fim de um
        stream ao vivo é quando o usuário fecha a página. Quebraria o live-AI,
        que é a razão de a Function URL rodar em RESPONSE_STREAM."""
        r = _app().get("/sse", headers={"Accept-Encoding": "gzip"})
        assert r.headers.get("content-encoding") != "gzip", (
            "o SSE foi comprimido — os tokens do live-AI chegariam todos de "
            "uma vez em vez de progressivamente"
        )
        assert r.text.count("data:") == 5

    def test_video_nao_e_comprimido(self) -> None:
        """MPEG-TS já é binário: gzip gastaria CPU nas duas pontas e o
        resultado costuma sair MAIOR."""
        r = _app().get("/video", headers={"Accept-Encoding": "gzip"})
        assert r.headers.get("content-encoding") != "gzip"

    def test_streaming_de_JSON_nao_e_comprimido(self) -> None:
        """⚠️ A GUARDA QUE O CONTENT-TYPE NÃO COBRE, e que sobreviveu à
        primeira rodada de mutação.

        `application/json` é comprimível, então o primeiro filtro deixa passar.
        Só a ausência de `content-length` denuncia que a resposta é chunked —
        e comprimi-la a seguraria inteira na memória do Lambda antes de enviar
        o primeiro byte, que é o oposto de streaming.
        """
        r = _app().get("/ndjson", headers={"Accept-Encoding": "gzip"})
        assert r.headers.get("content-encoding") != "gzip", (
            "um StreamingResponse de JSON foi comprimido — a resposta deixa "
            "de ser incremental e passa a ser bufferizada inteira"
        )
        assert r.text.count("\n") == 300

    def test_streaming_com_primeiro_pedaco_GRANDE_nao_e_comprimido(self) -> None:
        """⚠️ O TESTE QUE FALTAVA, achado por mutação.

        Com pedaços de 8 bytes, remover AS DUAS guardas de streaming deixava a
        suíte verde — o piso de tamanho barrava por acidente. Aqui o primeiro
        pedaço passa do mínimo, então só as guardas reais impedem que o
        middleware comprima o começo e mande um `content-length` que descreve
        um corpo que ainda vai crescer.
        """
        r = _app().get("/ndjson-gordo", headers={"Accept-Encoding": "gzip"})
        assert r.headers.get("content-encoding") != "gzip", (
            "um streaming com primeiro pedaço grande foi comprimido — o "
            "content-length descreve só o começo e o cliente trava"
        )
        assert r.text.endswith('{"n":999}]')

    def test_resposta_curta_nao_e_comprimida(self) -> None:
        """Abaixo do mínimo o gzip custa mais CPU do que economiza em rede."""
        r = _app().get("/curta", headers={"Accept-Encoding": "gzip"})
        assert r.headers.get("content-encoding") != "gzip"

    def test_cliente_que_NAO_pede_gzip_recebe_texto(self) -> None:
        r = _app().get("/lista", headers={"Accept-Encoding": "identity"})
        assert r.headers.get("content-encoding") != "gzip"
        assert r.json() == _GRANDE


class TestAFronteira:
    @pytest.mark.parametrize(
        ("tipo", "comprime"),
        [
            ("application/json", True),
            ("application/json; charset=utf-8", True),
            ("text/plain", True),
            ("text/event-stream", False),
            ("text/event-stream; charset=utf-8", False),
            ("video/mp2t", False),
            ("image/jpeg", False),
            ("", False),
        ],
    )
    def test_a_decisao_e_do_content_type(self, tipo: str, comprime: bool) -> None:
        """⚠️ NÃO É UMA LISTA DE ROTAS. Uma lista envelhece: quem acrescentar a
        sexta rota de streaming não viria aqui, e o defeito voltaria calado.
        O content-type é um fato declarado por quem produz a resposta."""
        from hearqa_ai.shared.compression import _vale_comprimir

        assert _vale_comprimir(tipo) is comprime

    def test_o_content_length_bate_com_o_corpo_enviado(self) -> None:
        """⚠️ Um `content-length` do tamanho ORIGINAL com corpo comprimido faz
        o cliente esperar bytes que nunca chegam — trava até o timeout, sem
        erro. É por isso que o cabeçalho é retido até o corpo existir."""
        r = _app().get("/lista", headers={"Accept-Encoding": "gzip"})
        declarado = int(r.headers["content-length"])
        assert declarado == len(gzip.compress(r.content, 6)) or declarado < len(r.content)


class TestNoAppREAL:
    """⚠️ OS TESTES ACIMA USAM UM APP ISOLADO, E ISSO ESCONDEU O DEFEITO.

    Montado sozinho, o middleware comprimia. No `hearqa_ai.main:app` de
    verdade, não comprimia NADA — e nada falhava, porque "não comprimir" é uma
    degradação silenciosa.

    A causa era a ORDEM: registrado depois de `install_correlation_middleware`,
    o gzip ficava POR FORA do `CorrelationIDMiddleware`, que é um
    `BaseHTTPMiddleware` e reempacota toda resposta como streaming, sem
    `content-length`. O gzip via "resposta em pedaços" e recusava comprimir —
    exatamente como projetado, pelo motivo errado.

    Medido:

        gzip DEPOIS do correlation   content-encoding: None
        gzip ANTES  do correlation   content-encoding: gzip

    Um middleware global só pode ser testado no app global.
    """

    def test_um_JSON_grande_e_comprimido_no_app_real(self) -> None:
        from fastapi.responses import JSONResponse
        from hearqa_ai.main import app

        grande = {"channels": [{"name": f"C{i}", "url": f"http://x/{i}"} for i in range(2000)]}

        @app.get("/__teste_gzip_json")
        async def _sonda():
            return JSONResponse(grande)

        r = TestClient(app).get("/__teste_gzip_json", headers={"Accept-Encoding": "gzip"})

        assert r.headers.get("content-encoding") == "gzip", (
            "o middleware está INERTE no app real — provavelmente registrado "
            "por fora do CorrelationIDMiddleware, que remove o content-length"
        )
        assert len(r.json()["channels"]) == 2000, "o corpo não sobreviveu"

    def test_o_SSE_continua_intacto_no_app_real(self) -> None:
        from fastapi.responses import StreamingResponse
        from hearqa_ai.main import app

        @app.get("/__teste_gzip_sse")
        async def _sse():
            async def gen():
                for i in range(5):
                    yield f"data: {i}\n\n".encode()

            return StreamingResponse(gen(), media_type="text/event-stream")

        r = TestClient(app).get("/__teste_gzip_sse", headers={"Accept-Encoding": "gzip"})

        assert r.headers.get("content-encoding") != "gzip", (
            "o SSE foi comprimido no app real — os tokens do live-AI chegariam "
            "todos de uma vez"
        )
        assert r.text.count("data:") == 5

    def test_o_correlation_id_sobrevive(self) -> None:
        """⚠️ O que a reordenação poderia ter quebrado. A telemetria, o
        envelope de erro e o cliente juntam-se por este header."""
        from hearqa_ai.main import app

        r = TestClient(app).get("/v1/health")
        assert r.headers.get("x-correlation-id"), (
            "a reordenação removeu o x-correlation-id — a telemetria e o "
            "envelope de erro perdem a junção com o relato do cliente"
        )
