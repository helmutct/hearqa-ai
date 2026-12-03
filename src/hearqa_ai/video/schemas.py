"""Contrato de `POST /v1/video/analyze`.

UM CLIPE ENTRA, UM TEXTO SAI — e nada mais. Até 2026-12 o caminho do vídeo
era `prepare-upload → PUT no S3 → analyze (202) → poll`, quatro idas e voltas
porque o backend Java rodava em Lambda: havia teto de 15 minutos, então o
trabalho longo ia para uma fila (SQS) com um worker à parte.

Nada disso existe mais. O motor roda uvicorn direto, sem teto, e o worker já
não estava na árvore quando o Java saiu. Reconstruir a fila seria portar a
solução de um problema que acabou.

O molde é o `multi_image/`: síncrono, mídia inline, resposta no mesmo turno.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

#: O teto do clipe, em BYTES, do lado do cliente. É o mesmo 15 MB que
#: `useVideoCaptureChat.ts` anuncia como `MAX_SIZE_MB` e checa antes de gastar
#: o upload.
MAX_VIDEO_BYTES = 15 * 1024 * 1024

#: O MESMO teto, em caracteres de base64 — DERIVADO, não digitado.
#:
#: ⚠️ AS DUAS PONTAS MEDEM COISAS DIFERENTES: o cliente mede o arquivo em bytes,
#: o servidor mede a string codificada, e base64 infla 4/3. Escrever "20 MB"
#: aqui por parecer redondo punha o teto do servidor ABAIXO do do cliente
#: (15 MiB → 20.971.520 caracteres > 20.000.000), então os clipes que o cliente
#: julgou válidos eram recusados — e recusados DEPOIS de subirem inteiros. Foi
#: `test_o_teto_cobre_o_limite_que_o_cliente_anuncia` que pegou isso.
#:
#: ⚠️ Acima disto NÃO basta subir o número: inline deixa de servir e o clipe
#: precisa de armazenamento intermediário — o mesmo que a `library/` vai
#: construir. Por isso o vídeo vem DEPOIS dela, não antes.
MAX_VIDEO_BASE64_LEN = (MAX_VIDEO_BYTES + 2) // 3 * 4

#: Os tipos que o Vertex decodifica e que o navegador grava. `webm` é o que o
#: MediaRecorder do Chrome produz por padrão; `mp4` é o que o Safari grava.
ALLOWED_VIDEO_TYPES = frozenset({
    "video/mp4",
    "video/webm",
    "video/quicktime",
})


class VideoAnalyzeRequest(BaseModel):
    """Um clipe e uma pergunta sobre ele.

    ⚠️ `alias` + `populate_by_name`, NUNCA `serialization_alias`, e isto foi
    medido: com `serialization_alias` a rota devolvia **422** para o
    `{videoBase64, mediaType}` que o cliente manda — `serialization_alias` só
    vale na SAÍDA, e na entrada o único nome aceito voltava a ser o
    snake_case. Um 422 na primeira chamada real, invisível para o typecheck
    das duas pontas. É o mesmo padrão de `multi_image/schemas.py`: o pedido
    aceita as duas grafias, o construtor do servidor segue em snake_case.
    """

    model_config = ConfigDict(populate_by_name=True)

    video_base64: str = Field(
        ...,
        min_length=1,
        max_length=MAX_VIDEO_BASE64_LEN,
        alias="videoBase64",
        description="O clipe, em base64, SEM o prefixo `data:`.",
    )
    media_type: str = Field(
        default="video/mp4",
        alias="mediaType",
        description=(
            "O mime type do clipe. Tem de bater com os bytes: o Vertex "
            "devolve 400 'malformed or corrupted' quando não bate, e essa "
            "mensagem não diz que o problema é o rótulo."
        ),
    )
    question: str = Field(
        default="",
        max_length=500,
        description=(
            "O que perguntar sobre o clipe. Vazio = descrever o que acontece."
        ),
    )


class VideoAnalyzeResponse(BaseModel):
    """O texto que o modelo devolveu, e quanto custou de relógio."""

    answer: str
    latency_ms: int = Field(serialization_alias="latencyMs")
