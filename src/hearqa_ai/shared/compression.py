"""Comprimir JSON grande sem quebrar o streaming.

O QUE ISTO CONSERTA, medido contra produção
===========================================
Uma lista de 2.207 itens — a maior resposta JSON do serviço na época, de uma
superfície que já não existe — viajava **sem compressão nenhuma**::

    sem compressão   1.742 KB   ~700 ms de transferência
    com gzip -6        278 KB   −84%

O fundador relatou "o app é muito lento, especialmente na página inicial".
Essa transferência era uma das duas metades do custo; a outra era o aperto de
mão pago por conexão nova, consertado em `shared/dynamodb.py` (que já resolvia
isso para o resto do serviço). Medido: ~1.947 ms → 720 ms de trabalho no
servidor, mais esta transferência de 1.742 KB → 278 KB.

A superfície medida saiu; o middleware FICA, porque a propriedade que ele
garante não era dela: catálogo, playlist e busca continuam gerando JSON grande,
e o SSE continua não podendo ser comprimido.

⚠️ E NÃO DAVA PARA LIGAR NO CDN. A distribuição mantinha
``compress = false`` **de propósito**, e o comentário ao lado dizia por quê:
o SSE do live-AI era entregue por essa mesma distribuição, e gzip no CDN quebra
o flush por chunk — o navegador receberia todos os tokens de uma vez em vez de
progressivamente, que é exatamente o que a Function URL em ``RESPONSE_STREAM``
existe para evitar.

⚠️ E O `GZipMiddleware` DO STARLETTE TAMBÉM NÃO SERVE. Lido o fonte dele:
``apply_compression`` recebe ``more_body`` e comprime respostas de streaming
igualmente. Instalá-lo teria quebrado o live-AI e a TTS — e, na época, também
o relay de stream, que saiu em 2026-12. As que sobraram funcionam.

A DECISÃO É PELO CONTENT-TYPE, NÃO POR UMA LISTA DE ROTAS
=========================================================
Uma lista de caminhos a excluir envelhece: quem acrescentar a sexta rota de
streaming não vai lembrar de vir aqui, e o defeito volta silencioso (o
sintoma seria "os tokens chegam todos de uma vez", que ninguém liga a este
arquivo). O ``content-type`` é um FATO sobre a resposta, declarado por quem a
produz, e ``text/event-stream`` é o tipo que não pode ser bufferizado.

Só comprime quando TODAS valem:
  * o cliente anunciou ``gzip`` em ``Accept-Encoding``
  * o tipo é textual e NÃO é ``text/event-stream``
  * a resposta não é chunked (tem ``content-length``) — uma resposta em
    streaming é justamente a que não tem
  * o corpo passa de ``_MINIMO`` bytes (abaixo disso o gzip custa mais CPU do
    que economiza em rede)
  * nada já a comprimiu (``content-encoding`` ausente)
"""

from __future__ import annotations

import gzip

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: Abaixo disto o ganho não paga o custo. Um pacote TCP típico leva ~1,4 KB, e
#: comprimir algo que já cabe em poucos pacotes só adiciona latência de CPU nas
#: duas pontas. O número é o mesmo padrão do `GZipMiddleware` do Starlette.
_MINIMO = 500

#: Nível 6 é o padrão do gzip e o joelho da curva: medido neste payload, o 9
#: economiza ~2% a mais e custa várias vezes mais CPU — num Lambda isso é
#: dinheiro e latência.
_NIVEL = 6

#: O tipo que NUNCA pode ser bufferizado: comprimir um event-stream é o mesmo
#: que segurá-lo até o fim, e o fim de um stream ao vivo é quando o usuário
#: fecha a página.
_NUNCA = "text/event-stream"

#: Tipos que valem a pena. Binário já comprimido (jpeg, mp4, ts) só perderia
#: CPU — o gzip de um vídeo costuma sair MAIOR.
_COMPRIMIVEIS = (
    "application/json",
    "application/javascript",
    "application/xml",
    "text/",
)


def _vale_comprimir(content_type: str) -> bool:
    ct = content_type.split(";", 1)[0].strip().lower()
    if not ct or ct == _NUNCA:
        return False
    return any(ct.startswith(p) for p in _COMPRIMIVEIS)


class GzipJsonMiddleware:
    """Gzip para respostas JSON/texto completas; nunca toca em streaming."""

    def __init__(self, app: ASGIApp, *, minimo: int = _MINIMO) -> None:
        self.app = app
        self.minimo = minimo

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        aceita = any(
            b"gzip" in v.lower()
            for k, v in scope.get("headers", [])
            if k == b"accept-encoding"
        )
        if not aceita:
            await self.app(scope, receive, send)
            return

        inicio: Message | None = None
        comprimir = False

        async def envia(message: Message) -> None:
            nonlocal inicio, comprimir

            if message["type"] == "http.response.start":
                # SEGURA O CABEÇALHO. O tamanho comprimido só é conhecido depois
                # do corpo, e um `content-length` errado corrompe a resposta —
                # o cliente espera mais bytes do que virão e trava até o timeout.
                inicio = message
                headers = MutableHeaders(raw=message["headers"])
                comprimir = (
                    _vale_comprimir(headers.get("content-type", ""))
                    and "content-encoding" not in headers
                    # SEM content-length = resposta em streaming. É o segundo
                    # guarda, redundante com o content-type de propósito: um
                    # endpoint que faça streaming de JSON (um export longo,
                    # por exemplo) não declara `text/event-stream` e passaria
                    # pelo primeiro.
                    and headers.get("content-length") is not None
                )
                return

            if message["type"] != "http.response.body":
                await send(message)
                return

            corpo = message.get("body", b"")

            # Corpo em pedaços: nada foi comprimido, então libera o cabeçalho
            # retido e segue transparente daqui em diante.
            #
            # ⚠️ REDUNDANTE COM A GUARDA DO `content-length`, DE PROPÓSITO — e a
            # mutação prova: removida qualquer UMA das duas, a suíte continua
            # verde; removidas AS DUAS, ela falha. São a mesma pergunta feita
            # em dois momentos (no cabeçalho e no corpo), e comprimir um
            # streaming é o defeito mais caro deste arquivo: quebraria o
            # live-AI e a TTS de uma vez.
            if message.get("more_body"):
                comprimir = False

            if inicio is not None:
                if comprimir and len(corpo) >= self.minimo:
                    corpo = gzip.compress(corpo, _NIVEL)
                    headers = MutableHeaders(raw=inicio["headers"])
                    headers["content-encoding"] = "gzip"
                    headers["content-length"] = str(len(corpo))
                    # SEM ISTO UM CACHE INTERMEDIÁRIO SERVE O CORPO ERRADO:
                    # a mesma URL responde comprimida ou não conforme o
                    # `Accept-Encoding`, e sem o `Vary` um proxy pode entregar
                    # bytes gzipados a um cliente que não os pediu.
                    existente = headers.get("vary")
                    if existente and "accept-encoding" not in existente.lower():
                        headers["vary"] = f"{existente}, Accept-Encoding"
                    elif not existente:
                        headers["vary"] = "Accept-Encoding"
                    message = {**message, "body": corpo}
                await send(inicio)
                inicio = None

            await send(message)

        await self.app(scope, receive, envia)
