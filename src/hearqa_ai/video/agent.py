"""Manda o clipe ao Gemini e devolve o texto.

Espelha `voice/agent.py`, que é o precedente de mídia inline no motor: mesma
construção de `Content` com `Part.from_bytes`, mesmo `asyncio.to_thread`
(o google-genai 2.x é síncrono e não pode bloquear o event loop), mesma
conversão de falha em `UpstreamUnavailable`.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import time

from google.genai.types import Content, GenerateContentConfig, Part

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable, ValidationError
from hearqa_ai.video.schemas import (
    ALLOWED_VIDEO_TYPES,
    VideoAnalyzeRequest,
    VideoAnalyzeResponse,
)
from hearqa_ai.video.vertex_client import get_vertex_client

log = get_logger(__name__)

_PROMPT_PADRAO = (
    "Describe what happens in this clip, in the language the user is most "
    "likely to understand from its content. Be specific and brief: what is "
    "shown, what changes, and anything readable on screen."
)


def _decode_video(payload: str) -> bytes:
    """Base64 → bytes, com 422 em vez de um 5xx confuso.

    ⚠️ O NOME É CITADO: `voice/agent.py::_decode_audio` diz, na sua docstring,
    que espelha esta função — incluindo a tolerância ao prefixo `data:`, que
    o `MediaRecorder` do navegador produz naturalmente e NÃO é erro. Se este
    nome ou esse comportamento mudar, aquele comentário passa a mentir.

    Base64 inválido é erro do CLIENTE: deixar o `binascii.Error` subir daria
    500 e esconderia um defeito do chamador atrás de um alerta de servidor.
    """
    cleaned = payload.strip()
    if cleaned.startswith("data:") and ";base64," in cleaned:
        cleaned = cleaned.split(";base64,", 1)[1]
    try:
        decoded = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(f"video_base64 is not valid base64: {exc}") from exc
    if not decoded:
        raise ValidationError("video_base64 decoded to zero bytes")
    return decoded


def _check_media_type(media_type: str) -> str:
    """O rótulo, normalizado — ou 422 antes de gastar a chamada.

    O Vertex responde 400 *"The provided file is malformed or corrupted"* quando
    o mime type não bate com os bytes (medido em 2026-12-03), e essa mensagem
    NÃO diz que o problema é o rótulo. Recusar aqui nomeia a causa; deixar
    passar transforma um erro de cliente em mistério de upstream.
    """
    normalizado = media_type.strip().lower()
    if normalizado not in ALLOWED_VIDEO_TYPES:
        raise ValidationError(
            f"media_type {media_type!r} is not supported; "
            f"expected one of {sorted(ALLOWED_VIDEO_TYPES)}",
        )
    return normalizado


async def analyze_video(req: VideoAnalyzeRequest) -> VideoAnalyzeResponse:
    """Um clipe entra, um texto sai."""
    settings = get_settings()

    # ⚠️ VALIDAR ANTES DE TOCAR NO UPSTREAM, e a ordem é o conserto de um
    # defeito real: o cliente do Vertex era construído primeiro, então numa
    # máquina SEM credencial um rótulo inválido respondia **503 "Vertex AI is
    # not configured"** em vez de **400 "video/... is not supported"** — o erro
    # de quem chamou, relatado como queda do servidor. Passou escondido no
    # desenvolvimento porque o `.env` local tem `GOOGLE_PROJECT_ID`; quem achou
    # foi a suíte rodando dentro do pacote, que não tem `.env`.
    #
    # Vale como regra, não só aqui: o que o pedido traz se julga com o pedido,
    # e nada do que o pedido traz depende de haver upstream.
    media_type = _check_media_type(req.media_type)
    video = _decode_video(req.video_base64)

    # ⚠️ A REGIÃO VEM JUNTO COM O MODELO, como na voz: os modelos 3.x só
    # respondem em `global` e dão 404 em `us-central1` (medido em
    # no projeto real). Sem esta location o cliente cairia em `google_region`.
    client = get_vertex_client(settings.vertex_video_location or None)

    content = Content(
        # O role explícito não é cerimônia: omiti-lo devolve 400. A mesma
        # pegadinha está anotada em `voice/agent.py`.
        role="user",
        parts=[
            Part.from_bytes(data=video, mime_type=media_type),
            Part.from_text(text=req.question.strip() or _PROMPT_PADRAO),
        ],
    )

    config = GenerateContentConfig(
        # Baixa, não zero: descrever um clipe é geração, não extração — o
        # oposto do caso da voz, onde temperatura 0 é o certo.
        temperature=0.2,
        max_output_tokens=1024,
    )

    start = time.monotonic()
    try:
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=settings.vertex_video_model_id,
            contents=content,
            config=config,
        )
    except Exception as exc:
        log.exception("video_analyze_failed", media_type=media_type)
        raise UpstreamUnavailable(
            f"Video analysis failed: {type(exc).__name__}",
        ) from exc

    latency_ms = int((time.monotonic() - start) * 1000)
    texto = (response.text or "").strip()

    log.info(
        "video_analyze",
        latency_ms=latency_ms,
        bytes=len(video),
        media_type=media_type,
        answered=bool(texto),
    )
    return VideoAnalyzeResponse(answer=texto, latency_ms=latency_ms)
