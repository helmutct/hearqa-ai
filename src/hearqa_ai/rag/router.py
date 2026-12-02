"""POST /v1/rag/* — RAG indexing + retrieval endpoints.

  - POST   /v1/rag/index                            chunk + embed + store
  - POST   /v1/rag/search                           cosine top-K
  - DELETE /v1/rag/documents/{user_id}/{doc_id}     purge a doc

All endpoints sit behind the CloudFront origin-verify middleware (C3).
JWT auth happens upstream (Java validates Cognito + forwards user_id
in the body) — same pattern as A2's session-summary endpoint.
"""

from __future__ import annotations

from fastapi import Depends, APIRouter, Header, Path, Query, Request, status

from hearqa_ai.shared.service_auth import require_service_token

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.rag.schemas import (
    RagDeleteResponse,
    RagIndexRequest,
    RagIndexResponse,
    RagSearchRequest,
    RagSearchResponse,
    RetrievedChunk,
    WhisperPromptSeedResponse,
)
from hearqa_ai.rag.service import (
    build_whisper_prompt_seed,
    delete_document,
    extract_top_entities,
    index_document,
    search_chunks,
)
from hearqa_ai.shared.auth import AuthError, validate_jwt
from hearqa_ai.shared.correlation import get_correlation_id
from hearqa_ai.shared.telemetry import AICallTelemetry

log = get_logger(__name__)

# SERVICE-TO-SERVICE ONLY.
#
# These routes spend Bedrock/Titan inference and have NO per-user budget behind
# them (`cached_budget_precheck` is per-user and needs auth, so it cannot
# apply). They were written as internal calls and carried no auth dependency at
# all, on the assumption that `X-Origin-Verify` was the perimeter — but that is
# a CloudFront ORIGIN custom header, added by the CDN to every request from
# anyone, so it proves the request came via our CDN and says nothing about who
# sent it. Anyone could POST here and spend inference.
#
# The dependency is declared on the ROUTER, not per route: a route added to
# this file later inherits the guard instead of silently shipping open.
router = APIRouter(prefix="/v1/rag", tags=["rag"], dependencies=[Depends(require_service_token)])


@router.post(
    "/index",
    status_code=status.HTTP_200_OK,
    response_model=RagIndexResponse,
)
async def rag_index(req: RagIndexRequest, request: Request) -> RagIndexResponse:
    """Chunk + embed + store a document. Idempotent on
    (user_id, doc_id) — re-indexing replaces prior chunks."""
    async with AICallTelemetry(
        endpoint="/v1/rag/index",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.user_id = req.user_id
        t.model_id = get_settings().bedrock_embed_model_id
        t.custom["doc_id"] = req.doc_id
        t.custom["content_chars"] = len(req.content or "")
        t.custom["chunk_size_tokens"] = req.chunk_size_tokens
        t.custom["overlap_tokens"] = req.overlap_tokens
        result = await index_document(
            user_id=req.user_id,
            doc_id=req.doc_id,
            content=req.content,
            chunk_size_tokens=req.chunk_size_tokens,
            overlap_tokens=req.overlap_tokens,
        )
        chunks_written = int(result["chunks_written"])
        chunks_deleted = int(result["chunks_deleted"])
        embed_tokens = int(result["embed_token_count"])
        t.custom["chunks_written"] = chunks_written
        t.custom["chunks_deleted"] = chunks_deleted
        t.input_tokens = embed_tokens
        return RagIndexResponse(
            user_id=req.user_id,
            doc_id=req.doc_id,
            chunks_written=chunks_written,
            chunks_deleted=chunks_deleted,
            embed_token_count=embed_tokens,
        )


@router.post(
    "/search",
    status_code=status.HTTP_200_OK,
    response_model=RagSearchResponse,
)
async def rag_search(
    req: RagSearchRequest,
    request: Request,
) -> RagSearchResponse:
    """Cosine-rank the user's chunks against ``query`` and return the
    top-K above ``min_score``."""
    async with AICallTelemetry(
        endpoint="/v1/rag/search",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.user_id = req.user_id
        t.model_id = get_settings().bedrock_embed_model_id
        t.used_rag = True
        t.used_rerank = req.rerank
        t.custom["doc_ids"] = len(req.doc_ids or [])
        t.custom["query_chars"] = len(req.query or "")
        t.custom["top_k"] = req.top_k
        t.custom["min_score"] = req.min_score
        result = await search_chunks(
            user_id=req.user_id,
            query=req.query,
            doc_ids=req.doc_ids,
            top_k=req.top_k,
            min_score=req.min_score,
            rerank=req.rerank,
        )
        raw_chunks = result.get("chunks", [])
        assert isinstance(raw_chunks, list)
        chunks = [RetrievedChunk(**c) for c in raw_chunks]  # type: ignore[arg-type]
        embed_tokens = int(result["embed_token_count"])  # type: ignore[arg-type]
        total_searched = int(result["total_chunks_searched"])  # type: ignore[arg-type]
        t.input_tokens = embed_tokens
        t.rag_chunk_count = len(chunks)
        t.custom["total_chunks_searched"] = total_searched
        return RagSearchResponse(
            chunks=chunks,
            embed_token_count=embed_tokens,
            total_chunks_searched=total_searched,
        )


@router.get(
    "/whisper-prompt-seed",
    status_code=status.HTTP_200_OK,
    response_model=WhisperPromptSeedResponse,
)
async def rag_whisper_prompt_seed(
    request: Request,
    doc_ids: str | None = Query(
        default=None,
        description=(
            "Comma-separated list of document IDs to scope the entity "
            "extraction. Omitted = all of the user's indexed docs."
        ),
    ),
    top_k: int = Query(default=30, ge=1, le=100),
    authorization: str | None = Header(default=None),
) -> WhisperPromptSeedResponse:
    """PR 11 — return the top-K most-frequent proper-noun entities
    from the user's indexed RAG corpus, formatted as a Whisper
    ``prompt`` seed. The CF Worker forwards it on every transcribe()
    call so Whisper biases its output toward correctly capitalising
    and spelling user-uploaded names + technical terms.

    Auth: requires a valid Cognito JWT; the user_id is read from the
    token's ``sub`` claim. There is NO request body — the seed is
    purely a function of the user's indexed corpus. On JWT-invalid
    we return an empty prompt rather than a 401 so a transient auth
    blip doesn't kill the session-start flow (the CF Worker keeps
    its existing user-typed prompt fallback when the seed is empty).
    """
    async with AICallTelemetry(
        endpoint="/v1/rag/whisper-prompt-seed",
        correlation_id=get_correlation_id(request),
    ) as t:
        # Best-effort auth — degrade to empty seed on failure so the
        # session-start flow never blocks on a JWT hiccup. The CF
        # Worker's prompt fallback (user-typed topic + reference) is
        # the safety net.
        if not authorization:
            t.custom["whisper_seed_outcome"] = "no_auth"
            return WhisperPromptSeedResponse(prompt="", entity_count=0)
        try:
            claims = validate_jwt(authorization)
        except AuthError:
            t.custom["whisper_seed_outcome"] = "jwt_invalid"
            return WhisperPromptSeedResponse(prompt="", entity_count=0)
        user_id = claims.sub
        t.user_id = user_id

        scoped_ids: list[str] | None = None
        if doc_ids:
            scoped_ids = [d for d in doc_ids.split(",") if d.strip()]
        t.custom["scoped_doc_ids"] = len(scoped_ids) if scoped_ids else 0

        entities = await extract_top_entities(
            user_id=user_id,
            doc_ids=scoped_ids,
            k=top_k,
        )
        prompt = build_whisper_prompt_seed(entities)
        t.custom["entity_count_total"] = len(entities)
        t.custom["prompt_chars"] = len(prompt)
        return WhisperPromptSeedResponse(
            prompt=prompt,
            entity_count=len(entities),
        )


@router.delete(
    "/documents/{user_id}/{doc_id}",
    status_code=status.HTTP_200_OK,
    response_model=RagDeleteResponse,
)
async def rag_delete_document(
    request: Request,
    user_id: str = Path(min_length=1, max_length=256),
    doc_id: str = Path(min_length=1, max_length=256),
) -> RagDeleteResponse:
    """Remove all indexed chunks for a (user_id, doc_id). Idempotent
    — returns 0 deleted if nothing was indexed."""
    async with AICallTelemetry(
        endpoint="/v1/rag/documents/delete",
        correlation_id=get_correlation_id(request),
    ) as t:
        t.user_id = user_id
        t.custom["doc_id"] = doc_id
        deleted = await delete_document(user_id=user_id, doc_id=doc_id)
        t.custom["chunks_deleted"] = deleted
        return RagDeleteResponse(
            user_id=user_id, doc_id=doc_id, chunks_deleted=deleted,
        )
