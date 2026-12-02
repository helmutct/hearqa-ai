"""PydanticAI agent that extracts text from an image into a structured OcrResponse.

Why PydanticAI here
===================

The Java side carried ~300 LOC of regex fallbacks for "the model
returned JSON-in-prose / JSON-in-markdown / no-JSON-at-all". PydanticAI
uses Anthropic's native `tool_use` protocol: the model is forced to call
a `report_extracted_text` tool whose arguments are validated against
``OcrResponse``. If Claude returns a missing field or a value that
doesn't fit the schema, PydanticAI raises before the response leaves
the agent — there is no JSON-from-prose path to drift away from.

Model
=====

Pinned to the Bedrock Haiku inference profile from the global settings.
Haiku 4.5's vision quality is sufficient for the photos HearQA sees
(screenshots of code, exam questions, slides, whiteboards). The
multi-model router (D3) can route to Sonnet later for high-stakes paths
without touching this agent.

Latency budget
==============

~600-900 ms p50 on a warm container for a typical 1-2 MB photo. The
vision input is the dominant cost; the tool_use protocol adds maybe
50 ms over a free-text completion of the same size. Caller (Java
CameraController) treats this as a synchronous wait — the user is
actively holding the phone up to a problem and the perceived latency
budget is "a few seconds, max".
"""

from __future__ import annotations

import base64
import binascii
from functools import lru_cache

from pydantic_ai import Agent, BinaryContent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.ocr.schemas import ContentType, OcrResponse
from hearqa_ai.shared.errors import UpstreamUnavailable, ValidationError

log = get_logger(__name__)


_SYSTEM_PROMPT = """\
You are HearQA's OCR vision system. You receive a single image and must
extract every readable character into structured fields.

Hard rules:

- Extract ALL readable text. Include code, numbers, math symbols, hand-
  writing, partial words, watermarks, captions, and edge text. Do NOT
  summarise; verbatim is the only acceptable output.
- Preserve line breaks and indentation exactly. Newlines in the source
  become newlines in the extracted_text field; leading spaces / tabs
  must be preserved when they carry meaning (code, math, tables).
- Choose ONE content_type from: code, text, math, question, diagram,
  unknown. Pick `code` when the dominant content is source code or
  command-line output. Pick `math` for formulas, equations, or numeric
  problems. Pick `question` for exam-style prompts. Pick `diagram` for
  flowcharts/UML/screenshots-of-diagrams where the text is incidental.
  Pick `unknown` only when nothing readable was extracted.
- Report confidence honestly. 1.0 means crisp, unambiguous extraction;
  0.5 means you had to guess at several characters; 0.1 means you can
  see something is there but cannot reliably read it. Confidence below
  0.3 is acceptable — the caller decides what to do with it.
- Detect the primary language as a BCP-47 code (`en`, `pt`, `ja`, etc.).
  Default to `en` if the image carries no natural-language tokens or
  the language is genuinely ambiguous.
- success: true when extracted_text contains at least one readable
  character; false when the image was blank, noise, or you genuinely
  could not extract anything. Do not flip success to false just because
  confidence is low.
- Output the result by calling the structured response tool. Do not
  add commentary, explanations, or reasoning around the call.
"""


@lru_cache(maxsize=1)
def _build_agent() -> Agent[None, OcrResponse]:
    """Lazily build the PydanticAI vision agent.

    Cached because building the agent constructs the underlying boto3
    bedrock-runtime client (PydanticAI uses sync boto3 internally for
    non-streaming calls). Reusing across requests reuses the HTTP
    connection pool inside boto3.
    """
    settings = get_settings()
    model = BedrockConverseModel(model_name=settings.bedrock_primary_model_id)
    return Agent(
        model=model,
        output_type=OcrResponse,
        system_prompt=_SYSTEM_PROMPT,
        # Low temperature — OCR is a deterministic extraction task. We
        # leave a tiny non-zero margin so the confidence values vary
        # meaningfully across images instead of always reporting 1.0.
        model_settings={"temperature": 0.1},
    )


def _strip_data_uri(payload: str) -> str:
    """Strip a `data:image/...;base64,` prefix if present.

    The Java caller strips this upstream, but defending against accidental
    re-introduction here keeps the contract robust to caller drift.
    """
    if payload.startswith("data:") and ";base64," in payload:
        return payload.split(";base64,", 1)[1]
    return payload


async def extract_text(image_base64: str, media_type: str) -> OcrResponse:
    """Run the OCR agent on a single base64-encoded image.

    Raises ``ValidationError`` if the base64 is malformed (which the
    Bedrock call would reject anyway, but we want a clean 422 from
    FastAPI rather than a confusing 503-from-upstream).
    """
    payload = _strip_data_uri(image_base64.strip())
    try:
        image_bytes = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(
            f"image_base64 is not valid base64: {exc}",
        ) from exc

    if not image_bytes:
        raise ValidationError("image_base64 decoded to zero bytes")

    log.debug(
        "ocr_invoke",
        image_kib=round(len(image_bytes) / 1024, 1),
        media_type=media_type,
    )

    agent = _build_agent()
    try:
        result = await agent.run(
            [
                "Extract all visible text from this image.",
                BinaryContent(data=image_bytes, media_type=media_type),
            ],
        )
    except Exception as exc:
        # PydanticAI raises on schema-violations; Bedrock raises on
        # transport / IAM / throttling. Both become an upstream-
        # unavailable from the endpoint's point of view; the global
        # handler turns it into the standard structured 503.
        log.exception("ocr_agent_failed")
        raise UpstreamUnavailable(
            f"OCR agent failed: {type(exc).__name__}",
        ) from exc

    out = result.output

    # Defence-in-depth: a blank extracted_text must surface as success=False
    # even if the model claimed success=True. Downstream code (Java photo-
    # quota accounting) is allowed to trust the flag.
    if not out.extracted_text or not out.extracted_text.strip():
        out = OcrResponse(
            extracted_text="",
            confidence=0.0,
            content_type=ContentType.UNKNOWN,
            language=out.language or "en",
            success=False,
        )

    log.info(
        "ocr_decided",
        text_chars=len(out.extracted_text),
        content_type=out.content_type.value,
        confidence=round(out.confidence, 3),
        language=out.language,
        success=out.success,
    )
    return out
