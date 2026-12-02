"""POST /v1/embed — text embeddings via Bedrock Titan Embed v2.

Single + batch shape on the same endpoint. Stateless — produces
vectors and returns them; storage is the caller's responsibility.

D6 in the plan. Foundation for B5 / B7 / D5.
"""

from __future__ import annotations

from fastapi import Depends, APIRouter, HTTPException, Request, status

from hearqa_ai.shared.service_auth import require_service_token

from hearqa_ai.config import get_settings
from hearqa_ai.embed.agent import embed_batch, embed_one
from hearqa_ai.embed.schemas import EmbedRequest, EmbedResponse
from hearqa_ai.logging_config import get_logger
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
router = APIRouter(prefix="/v1", tags=["embed"], dependencies=[Depends(require_service_token)])


@router.post(
    "/embed",
    status_code=status.HTTP_200_OK,
    response_model=EmbedResponse,
)
async def embed_endpoint(req: EmbedRequest, request: Request) -> EmbedResponse:
    """Embed text(s) with Titan v2.

    Exactly one of ``text`` (single) or ``texts`` (batch) must be
    supplied. The response carries ``embedding`` for the single shape
    and ``embeddings`` for the batch shape — the contract is
    deliberately not "always return embeddings array of length 1" so
    the typical single-message-insert path doesn't pay an unwrap step
    on every call.
    """
    async with AICallTelemetry(
        endpoint="/v1/embed",
        correlation_id=get_correlation_id(request),
    ) as t:
        model_id = get_settings().bedrock_embed_model_id
        t.model_id = model_id
        t.custom["dimensions"] = req.dimensions
        t.custom["normalize"] = req.normalize

        has_text = req.text is not None and req.text.strip() != ""
        has_texts = req.texts is not None and len(req.texts) > 0
        if has_text == has_texts:
            # Both or neither — 422 with a clear message.
            t.error_code = "VALIDATION_422"
            raise HTTPException(
                status_code=422,
                detail=(
                    "Provide exactly one of `text` (single) or `texts` (batch)."
                ),
            )

        if has_text:
            assert req.text is not None
            t.custom["shape"] = "single"
            t.custom["batch_size"] = 1
            vector, tokens = await embed_one(
                req.text,
                dimensions=req.dimensions,
                normalize=req.normalize,
            )
            t.input_tokens = tokens
            return EmbedResponse(
                embedding=vector,
                dimensions=req.dimensions,
                model_id=model_id,
                input_token_count=tokens,
            )

        assert req.texts is not None
        t.custom["shape"] = "batch"
        t.custom["batch_size"] = len(req.texts)
        vectors, tokens = await embed_batch(
            req.texts,
            dimensions=req.dimensions,
            normalize=req.normalize,
        )
        t.input_tokens = tokens
        return EmbedResponse(
            embeddings=vectors,
            dimensions=req.dimensions,
            model_id=model_id,
            input_token_count=tokens,
        )
