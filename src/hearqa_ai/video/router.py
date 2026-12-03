"""POST /v1/video/analyze — um clipe, uma resposta, no mesmo turno.

UMA ROTA ONDE HAVIA QUATRO. O caminho antigo era
`prepare-upload → PUT no S3 → analyze (202) → poll /video/jobs/<id>`, e cada
degrau existia por uma razão que ACABOU:

| degrau | existia porque | hoje |
|---|---|---|
| presigned PUT no S3 | o clipe não cabia no corpo da requisição do API Gateway | o motor roda uvicorn direto, sem o limite de 10 MB |
| 202 + fila (SQS) | a Lambda morria em 15 min | não há teto; o worker já não estava na árvore quando o Java saiu |
| polling | consequência do 202 | sem fila, não há o que esperar |
| `sessionId` | a cota de vídeo era POR SESSÃO, cobrada | a cobrança saiu em 2026-12 com o resto do comércio |

Reconstruir isso seria portar a solução de um problema que não existe mais.
Um clipe de 25 s descrito pelo Gemini volta em segundos — menos tempo do que
o primeiro `sleep(2000)` do poll antigo levava para fazer a primeira pergunta.

AUTH: o bearer do próprio usuário, como `/v1/voice/*` — o cliente é o portal,
que chama por `userPost`. NÃO é a rota serviço-a-serviço que guarda os
endpoints de Bedrock: aquelas não têm ninguém a quem atribuir o gasto, esta
tem. `get_user_sub_or_anon` nunca levanta: assinado devolve o sub, anônimo
devolve `anon:<uuid>`.

⚠️ SEM TETO DE GASTO NO SERVIDOR, e isto é declaração, não esquecimento — a
mesma situação de `/v1/voice/*`, pela mesma razão (a guarda de cota vivia no
Java). O teto que existe é o `MAX_VIDEO_BASE64_LEN` do pedido, que limita o
TAMANHO de cada chamada, não a quantidade delas. Se um teto real for preciso,
o lugar é aqui, contado contra algo durável.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from hearqa_ai.chats.router import get_user_sub_or_anon
from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.telemetry import AICallTelemetry
from hearqa_ai.video.agent import analyze_video
from hearqa_ai.video.schemas import VideoAnalyzeRequest, VideoAnalyzeResponse

router = APIRouter(prefix="/v1/video", tags=["video"])
log = get_logger(__name__)


@router.post(
    "/analyze",
    status_code=status.HTTP_200_OK,
    response_model=VideoAnalyzeResponse,
    response_model_by_alias=True,
)
async def analyze(
    req: VideoAnalyzeRequest,
    request: Request,
    user_sub: str = Depends(get_user_sub_or_anon),
) -> VideoAnalyzeResponse:
    """Descreve o clipe, ou responde a pergunta feita sobre ele."""
    async with AICallTelemetry(
        endpoint="/v1/video/analyze",
        correlation_id=get_correlation_id(request),
        user_id=user_sub,
    ) as t:
        t.model_id = get_settings().vertex_video_model_id
        # Registrado para que um clipe grande repetido apareça na primeira
        # semana, em vez de ser descoberto numa fatura.
        t.custom["base64_chars"] = len(req.video_base64)
        t.custom["media_type"] = req.media_type
        t.custom["has_question"] = bool(req.question.strip())
        result = await analyze_video(req)
        t.custom["answer_chars"] = len(result.answer)
        t.custom["gemini_latency_ms"] = result.latency_ms
        return result


__all__ = ["router"]
