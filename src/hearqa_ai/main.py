"""FastAPI application.

Local dev:
    uv run uvicorn hearqa_ai.main:app --reload --port 8080

Production:
    Container runs `python -m uvicorn hearqa_ai.main:app` directly. The AWS
    Lambda Web Adapter extension bridges Function URL events to HTTP requests
    against this uvicorn server and streams responses back per-chunk for SSE.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from hearqa_ai.alexa.router import router as alexa_router
from hearqa_ai.auth_bff.router import router as auth_bff_router
from hearqa_ai.chats.router import router as chats_router
from hearqa_ai.config import get_settings
from hearqa_ai.dialogue.router import router as dialogue_router
from hearqa_ai.embed.router import router as embed_router
from hearqa_ai.enrichment.router import catalog_router
from hearqa_ai.enrichment.router import router as enrich_router
from hearqa_ai.home.router import router as home_router
from hearqa_ai.home.stream_proxy import router as stream_proxy_router
from hearqa_ai.intent.router import router as intent_router
from hearqa_ai.intent_classify.router import router as intent_classify_router
from hearqa_ai.iptv.router import router as iptv_router
from hearqa_ai.library.router import router as library_router
from hearqa_ai.live_ai.router import router as live_ai_router
from hearqa_ai.live_ai.topic_classify import router as topic_classify_router
from hearqa_ai.logging_config import configure_logging, get_logger
from hearqa_ai.memory.router import router as user_memory_router
from hearqa_ai.multi_image.router import router as multi_image_router
from hearqa_ai.music.router import router as music_router
from hearqa_ai.mylist.router import router as mylist_router
from hearqa_ai.ocr.router import router as ocr_router
from hearqa_ai.party.router import router as party_router
from hearqa_ai.practice.router import router as practice_router
from hearqa_ai.prefs.router import router as prefs_router
from hearqa_ai.projects.router import router as projects_router
from hearqa_ai.rag.router import router as rag_router
from hearqa_ai.shared.compression import GzipJsonMiddleware
from hearqa_ai.shared.correlation import install_correlation_middleware
from hearqa_ai.shared.errors import register_exception_handlers
from hearqa_ai.shared.origin_verify import cloudfront_origin_middleware
from hearqa_ai.summary.router import router as summary_router
from hearqa_ai.tts.router import router as tts_router
from hearqa_ai.tv.router import router as tv_router
from hearqa_ai.users.router import router as users_router
from hearqa_ai.voice.router import router as voice_router
from hearqa_ai.warmup.router import router as warmup_router

# Configure logging at module import so Lambda's cold-start logs are
# structured from the first invocation.
configure_logging()
log = get_logger(__name__)


def _assert_required_env_vars(settings) -> None:
    """Fail-fast env-var validation (Track 4.2).

    Lambda containers degrade silently when critical env vars are
    missing — every per-request RAG / S3 / DDB call falls through to
    pydantic defaults (which may be invalid bucket names, localhost
    URLs, etc.) and emits cryptic 4xx/5xx errors deep in the call
    stack. Better to fail at cold-start with a clear CRITICAL log line
    than to look healthy and silently drop traffic.

    We check by inspecting the resolved ``settings`` rather than
    ``os.environ`` directly so the same gate works for prod (env vars
    set) and tests / local dev (pydantic ``Field(default=...)`` values
    that the test config flips into something sensible).

    Skipped in non-prod to keep ``uv run pytest`` and ``uv run uvicorn
    main:app`` working without a full env scaffold.
    """
    if settings.service_environment != "prod":
        return

    # Same image runs as both the API surface (`hearqa-ai`) and the
    # SQS-driven video worker (`hearqa-video-worker`). The two have
    # disjoint runtime requirements: only the video worker touches the
    # S3 buckets, and only the API touches Bedrock. Gate per-function
    # via AWS_LAMBDA_FUNCTION_NAME so a missing bucket on the API
    # doesn't fail-fast a function that never uses it.
    import os
    fn_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
    is_video_worker = "video-worker" in fn_name
    is_api = (fn_name == "" or "video-worker" not in fn_name)

    missing: list[str] = []

    if is_video_worker:
        if not settings.session_uploads_bucket:
            missing.append("SESSION_UPLOADS_BUCKET")
        if not settings.library_bucket:
            missing.append("LIBRARY_BUCKET")
    if is_api and not settings.bedrock_primary_model_id:
        missing.append("BEDROCK_PRIMARY_MODEL_ID")
    # Soft-required: log a warning rather than hard-fail when these are
    # missing. Older terraform configs may not set them; the service
    # still mostly works.
    soft_missing: list[str] = []
    if not getattr(settings, "cloudfront_origin_secret", ""):
        soft_missing.append("CLOUDFRONT_ORIGIN_SECRET")
    if not getattr(settings, "google_workload_identity_provider", ""):
        soft_missing.append("GOOGLE_WORKLOAD_IDENTITY_PROVIDER")

    if soft_missing:
        log.warning(
            "env_validation_soft_missing",
            variables=soft_missing,
            advice=(
                "Set these env vars in terraform for full production "
                "behaviour (origin verify + Vertex AI access)."
            ),
        )

    if missing:
        log.critical(
            "env_validation_failed",
            missing=missing,
            service=settings.service_name,
            environment=settings.service_environment,
        )
        raise RuntimeError(
            "Lambda startup blocked: missing required env vars in prod: "
            + ", ".join(missing)
        )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Startup/shutdown hook. Eagerly loads smart-turn-v3 so the first
    user request hits a primed inference session."""
    settings = get_settings()
    log.info(
        "service_starting",
        service=settings.service_name,
        environment=settings.service_environment,
        log_level=settings.log_level,
    )
    _assert_required_env_vars(settings)
    # Phase 3 of the audio pipeline migration: turn detection moved to
    # hearqa-asr (the WebSocket orchestrator owns smart-turn now).
    # hearqa-ai no longer loads any ONNX models — its responsibility
    # narrowed to LLM orchestration + RAG + memory.

    # D2/D8 — load the few-shot content registry, then register the
    # experiments that route % of sessions onto example-augmented
    # prompts. The content modules register their example sets at
    # import time; the experiments module registers the E3
    # variants. Both happen here at startup so the first cold-start
    # request finds the registry already populated.
    try:
        from hearqa_ai.few_shot import content  # noqa: F401 — side-effect import
        from hearqa_ai.few_shot.experiments import (
            register_few_shot_experiment,
        )
        from hearqa_ai.live_ai.schemas import TemplateType
        from hearqa_ai.live_ai.variants import (
            get_registered_experiments,
        )

        # Idempotency guard for tests + cold-start re-entries. The
        # variants registry rejects duplicate namespaces; we want
        # the lifespan hook to be safe to re-run.
        if not any(
            e.namespace == "d2.cert_en_us_v1"
            for e in get_registered_experiments()
        ):
            register_few_shot_experiment(
                namespace="d2.cert_en_us_v1",
                template=TemplateType.CERTIFICATION,
                sub_type=None,
                locale="en-US",
                allocation_pct=5,
            )
    except Exception as exc:
        # Defensive: a broken content module mustn't prevent the
        # service from starting. The experiment just won't fire.
        log.warning(
            "few_shot_bootstrap_failed",
            reason=str(exc),
        )
    yield
    log.info("service_stopping", service=settings.service_name)


app = FastAPI(
    title="hearqa-ai",
    description="HearQA AI services: turn detection, live-AI streaming, future-home for OCR / RAG / vision / summaries.",
    version="0.1.0",
    lifespan=lifespan,
    # Hide /docs and /openapi.json in prod — they're useful in dev but the
    # service is internal-only behind API Gateway in production.
    docs_url="/docs" if get_settings().service_environment != "prod" else None,
    redoc_url=None,
    openapi_url="/openapi.json"
    if get_settings().service_environment != "prod"
    else None,
)

register_exception_handlers(app)

# Gzip para respostas JSON/texto COMPLETAS — nunca para streaming.
#
# A lista de canais de uma fonte IPTV real (2.207 canais) viajava sem
# compressão: 1.742 KB, ~700 ms de transferência. Com gzip: 278 KB (−84%).
#
# ⚠️ NÃO DÁ PARA LIGAR NO CLOUDFRONT: `ai-service/main.tf` mantém
# `compress = false` de propósito, porque a mesma distribuição serve o SSE do
# live-AI e gzip no CDN quebra o flush por chunk. E o `GZipMiddleware` do
# Starlette tem o mesmo problema — comprime streaming igual. Daí o middleware
# próprio, que decide pelo `content-type`. Ver `shared/compression.py`.
#
# ⚠️ REGISTRADO **ANTES** DO CORRELATION, E A ORDEM É O QUE FAZ ELE FUNCIONAR.
# O último `add_middleware` fica MAIS EXTERNO, então registrar este depois o
# colocaria POR FORA do `CorrelationIDMiddleware` — que é um
# `BaseHTTPMiddleware` e reempacota toda resposta como STREAMING, sem
# `content-length`. O gzip então via "resposta em pedaços" e recusava
# comprimir, exatamente como projetado: nada quebrava, e nada era comprimido.
#
# Medido no app REAL (não num app de teste isolado, que foi o erro que
# escondeu isto):
#
#     gzip DEPOIS do correlation   content-encoding: None    <- inerte
#     gzip ANTES  do correlation   content-encoding: gzip
#
# Por dentro do correlation, o gzip vê a resposta original (com
# `content-length`) e comprime; o `x-correlation-id` continua sendo posto por
# fora, e o SSE continua intacto — verificado nos dois.
app.add_middleware(GzipJsonMiddleware)

# E1 — per-request correlation ID. Must be FIRST in the middleware
# stack so subsequent middleware + handlers can read it from
# request.state. The error envelope (errors.py), the ai_call_complete
# telemetry event (shared/telemetry.py) and the x-correlation-id
# response header all read this value, so events about one request can
# be joined after the fact.
install_correlation_middleware(app)

# CORS — o navegador fala com este serviço DIRETO.
#
# Não havia nada disto até 2026-12 porque o CDN na frente do Lambda punha os
# cabeçalhos. Sem o CDN, o preflight `OPTIONS` batia no roteador e voltava 405:
# o login funcionava no curl e falhava no browser com "Network error".
#
# `allow_credentials=True` porque o refresh é um cookie httpOnly — e é também
# por isso que a lista de origens é explícita, nunca `*`.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        o.strip() for o in get_settings().cors_allowed_origins.split(",") if o.strip()
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Session-ID", "X-Correlation-ID"],
    expose_headers=["X-Correlation-ID"],
)

# C3 — CloudFront origin secret check. Registered BEFORE the route
# handlers so a bypass attempt against the raw Function URL UUID is
# rejected before any per-route auth (JWT) or business logic runs.
# The middleware short-circuits to "allow" when the env var is empty
# so the test suite + local dev work without faking CloudFront.
app.middleware("http")(cloudfront_origin_middleware)


# ---------- Health check (used by API Gateway + ALB + local smoke tests) -----


@app.get("/v1/health", tags=["health"])
async def health() -> dict[str, str]:
    """Lightweight liveness probe. Does not touch upstream services."""
    return {"status": "ok", "service": get_settings().service_name}


# ---------- Route registration -----------------------------------------------

app.include_router(warmup_router)
app.include_router(live_ai_router)
app.include_router(topic_classify_router)
app.include_router(ocr_router)
app.include_router(multi_image_router)
app.include_router(dialogue_router)
app.include_router(intent_classify_router)
app.include_router(summary_router)
app.include_router(tts_router)
app.include_router(home_router)
app.include_router(voice_router)
app.include_router(alexa_router)
app.include_router(stream_proxy_router)
app.include_router(iptv_router)
app.include_router(music_router)
app.include_router(mylist_router)
app.include_router(tv_router)
app.include_router(party_router)
app.include_router(auth_bff_router)
app.include_router(enrich_router)
app.include_router(catalog_router)
app.include_router(prefs_router)
# Track 5.2: /v1/video-analyze HTTP endpoint deleted — only the
# SQS-driven worker path (hearqa_ai/video/sqs_handler.py) is in
# production use. The Java VideoController enqueues to SQS; the worker
# calls analyze_video(...) directly. No HTTP caller remains for the
# synchronous variant, so the route + Java HearqaAiClient.analyzeVideo
# helper were removed.
app.include_router(embed_router)
app.include_router(rag_router)
# Phase 3 of the audio-pipeline migration: transcribe / turn_detection
# / diarization routers DELETED. Their responsibilities moved to the
# hearqa-asr WebSocket orchestrator. No fallback shim, no compat route.

# Adi-first portal refactor — Adi chat surface +
# Projects + Library + Memory + Intent extraction. Coexist with the
# legacy live_ai router during the cutover window; the legacy paths
# are removed once the migration script runs and the website's
# session pages are deleted.
app.include_router(chats_router)
app.include_router(intent_router)
app.include_router(projects_router)
app.include_router(library_router)
app.include_router(user_memory_router)
app.include_router(users_router)
app.include_router(practice_router)
