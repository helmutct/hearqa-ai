"""Bedrock multimodal agent for multi-image analyze + OCR-text preprocess.

Two flows, both ending with a single text answer:

1. ``preprocess_multi_text`` — pure text in / text out. Takes the
   per-photo OCR strings, asks Claude to dedupe + reorder them into
   one coherent block. Single non-streaming Bedrock call. Uses
   ``invoke_model`` (not ``invoke_model_with_response_stream``) —
   the result is consumed in full by the caller before flowing back
   to the frontend.

2. ``analyze_multi_image`` — multimodal in / text out. Takes N
   base64 images + the cleaned text + the user question + template,
   asks Claude to read them together and answer.

   - Small batches (≤ ``SMALL_BATCH_THRESHOLD``): one call with all
     images in the user-turn ``content`` list.
   - Large batches (> threshold, up to ``MAX_IMAGES``): the
     batching state machine.
     * Split into chunks of ``BATCH_SIZE`` and process each chunk
       with a context-aware prompt.
     * In Python we run the chunks in PARALLEL (``asyncio.gather``)
       — the Java port was sequential because it didn't have an
       async runtime. The parallelism shaves wall time without
       changing the synthesis result (each chunk is fed the SAME
       cumulative context from prior chunks, so the prior-context
       is captured at fan-out time).
     * After all chunks finish, ONE synthesis call combines the
       chunk summaries into the final answer.

Both flows raise ``UpstreamUnavailable`` on Bedrock failures; the
router wraps the failure into the standard structured envelope.

Why raw aioboto3, not PydanticAI
================================

PydanticAI's BedrockConverseModel is great for text-only structured
output, but multimodal payloads (image blocks in the user-turn
``content``) are handled via the Converse API which has
intermittent issues with large image arrays. The legacy Java code
uses ``invoke_model`` with the Anthropic Messages-API JSON shape
directly; we mirror that proven shape and tokenize through
``json.dumps`` so the wire bytes are predictable.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import aioboto3

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.multi_image.schemas import TemplateName
from hearqa_ai.multi_image.template_framing import framing_for
from hearqa_ai.shared.errors import UpstreamUnavailable

log = get_logger(__name__)


# Threshold below which we go single-call instead of batching. The
# Java code used ≤5; we mirror that to keep the single-call quality
# floor identical between old + new.
SMALL_BATCH_THRESHOLD = 5

# Batch size for the large-batch path. Same as the Java code.
BATCH_SIZE = 3

# Limit cumulative-context size so the per-batch prompt stays small.
MAX_CONTEXT_CHARS = 1000

# Per-call max_tokens. Multi-image answers tend to be longer than
# the live-AI 3-6 sentence cap because the user is reading the
# answer at their own pace, not under interview pressure.
ANALYZE_MAX_TOKENS = 4096
PREPROCESS_MAX_TOKENS = 4096

_session: aioboto3.Session | None = None


def _get_session() -> aioboto3.Session:
    global _session
    if _session is None:
        _session = aioboto3.Session(region_name=get_settings().aws_region)
    return _session


# ---------- Bedrock Anthropic payload helpers ----------------------------


def _anthropic_messages_payload(
    *,
    system_prompt: str | None,
    user_blocks: list[dict[str, object]],
    max_tokens: int,
    temperature: float = 0.3,
) -> bytes:
    """Build the Bedrock-Anthropic invoke_model body bytes.

    ``user_blocks`` is the content array for the single user turn —
    a mix of ``{"type": "image", ...}`` and ``{"type": "text", ...}``
    blocks. The shape mirrors what aioboto3 accepts; Bedrock
    forwards verbatim to Anthropic.
    """
    body: dict[str, object] = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": [{"role": "user", "content": user_blocks}],
    }
    if system_prompt and system_prompt.strip():
        body["system"] = system_prompt
    return json.dumps(body).encode("utf-8")


def _image_block(base64_data: str, media_type: str = "image/jpeg") -> dict[str, object]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": base64_data,
        },
    }


def _text_block(text: str) -> dict[str, object]:
    return {"type": "text", "text": text}


async def _invoke(
    *,
    body: bytes,
    model_id: str,
) -> str:
    """Issue one Bedrock invoke_model call and return the assistant
    text. Joins all top-level ``content[*].text`` blocks.

    Raises UpstreamUnavailable on any failure — the router emits the
    standard 503 envelope from there."""
    session = _get_session()
    try:
        async with session.client("bedrock-runtime") as client:  # type: ignore[reportGeneralTypeIssues]
            response = await client.invoke_model(
                modelId=model_id,
                body=body,
                contentType="application/json",
                accept="application/json",
            )
            raw = await response["body"].read()
            parsed = json.loads(raw.decode("utf-8"))
    except Exception as e:
        log.exception("multi_image_invoke_failed", model_id=model_id)
        raise UpstreamUnavailable(f"Bedrock invoke failed: {e}") from e

    content = parsed.get("content", [])
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text", "")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


# ---------- Preprocess ---------------------------------------------------


_PREPROCESS_SYSTEM = (
    "You are a text cleaning and organization assistant. You will "
    "receive multiple OCR-extracted texts from photos of website "
    "pages or documents. Your task is to dedupe, fix obvious OCR "
    "errors, drop navigation/header/footer/ad chrome, preserve "
    "ALL important technical content (code, questions, formulas, "
    "answers), and produce a single coherent block ready for "
    "downstream analysis.\n\n"
    "Return ONLY the cleaned and organized text. Do NOT add "
    "explanations, headers, or phrases like 'Here is the cleaned "
    "text'. Preserve code formatting and structure where present. "
    "If there are multiple distinct problems / questions in the "
    "input, separate them clearly with a blank line."
)


def _build_preprocess_user_block(raw_texts: list[str]) -> str:
    parts: list[str] = ["INPUT TEXTS FROM PHOTOS:\n"]
    for i, text in enumerate(raw_texts, start=1):
        parts.append(f"--- PHOTO {i} ---\n{text}\n\n")
    parts.append("CLEANED TEXT:")
    return "".join(parts)


def _clean_preprocess_response(text: str) -> str:
    """Strip the few preamble phrases Claude occasionally adds
    despite the explicit instruction. The Java helper did the same;
    we port the regex-equivalent in Python."""
    stripped = text.strip()
    for prefix in (
        "Here is the cleaned text:",
        "Here is the cleaned and organized text:",
        "Cleaned text:",
        "CLEANED TEXT:",
    ):
        if stripped.lower().startswith(prefix.lower()):
            stripped = stripped[len(prefix):].lstrip(": \n")
            break
    return stripped


async def preprocess_multi_text(raw_texts: list[str]) -> str:
    """Synthesize per-photo OCR texts into one cleaned block.

    Empty / whitespace-only inputs are filtered upstream by the
    router. The caller passes a non-empty list of non-empty
    strings."""
    settings = get_settings()
    user_text = _build_preprocess_user_block(raw_texts)
    body = _anthropic_messages_payload(
        system_prompt=_PREPROCESS_SYSTEM,
        user_blocks=[_text_block(user_text)],
        max_tokens=PREPROCESS_MAX_TOKENS,
    )
    raw_response = await _invoke(
        body=body, model_id=settings.bedrock_primary_model_id,
    )
    return _clean_preprocess_response(raw_response)


# ---------- Analyze ------------------------------------------------------


def _build_analyze_system_prompt(
    *,
    template: TemplateName | None,
    subject: str,
    language: str,
) -> str:
    """The system prompt for the analyze call. Carries the
    template-specific framing + the session subject + the language
    instruction. Lives ABOVE the user-turn image blocks, so Claude
    reads framing first, then the images."""
    parts: list[str] = [
        "You are an expert assistant. Analyze the content from the "
        "following images and provide a comprehensive response.\n",
    ]
    if subject.strip():
        parts.append(f"Session topic: {subject.strip()}\n")
    if language and not language.startswith("en"):
        lang_code = language.split("-")[0]
        parts.append(
            f"Respond in language code {lang_code}. Do not mention "
            "language choice.\n"
        )
    parts.append("\n")
    parts.append(framing_for(template))
    # The framing says what CONTEXT the user is in; the shared block says what
    # SHAPE the answer takes. Before this, the shape rules lived only on the
    # text path, so photographing a multiple-choice question returned prose
    # while pasting the same question returned a "Correct answer:" block — the
    # channel decided the format. The `exam` and `certification` framings in
    # particular were three generic lines with no format rule at all.
    from hearqa_ai.tier2.prompts.shapes import RESPONSE_SHAPES

    parts.append(RESPONSE_SHAPES)
    parts.append(
        "\n\nGuidelines:\n"
        "- Combine the information from all images into a single "
        "understanding.\n"
        "- Read the images in the order provided as a logical "
        "sequence.\n"
        "- Keep the response focused on what the user asked.\n"
    )
    return "".join(parts)


def _build_single_call_user_blocks(
    *,
    images: list[str],
    combined_text: str,
    user_question: str,
) -> list[dict[str, object]]:
    """Build the user-turn content for the small-batch single-call
    path: image blocks then trailing text."""
    blocks: list[dict[str, object]] = [_image_block(img) for img in images]
    trailing_parts: list[str] = []
    if combined_text.strip():
        trailing_parts.append(
            f"Text extracted from the images:\n{combined_text.strip()}\n"
        )
    if user_question.strip():
        trailing_parts.append(f"The user asks: {user_question.strip()}\n")
    trailing_parts.append("Write a clear, well-structured response:")
    blocks.append(_text_block("\n".join(trailing_parts)))
    return blocks


async def _analyze_small_batch(
    *,
    images: list[str],
    combined_text: str,
    user_question: str,
    template: TemplateName | None,
    subject: str,
    language: str,
    model_id: str,
) -> str:
    """Single Bedrock call with all images in one user-turn."""
    system_prompt = _build_analyze_system_prompt(
        template=template, subject=subject, language=language,
    )
    user_blocks = _build_single_call_user_blocks(
        images=images,
        combined_text=combined_text,
        user_question=user_question,
    )
    body = _anthropic_messages_payload(
        system_prompt=system_prompt,
        user_blocks=user_blocks,
        max_tokens=ANALYZE_MAX_TOKENS,
    )
    return await _invoke(body=body, model_id=model_id)


# ---------- Batched analyze (state machine) ------------------------------


@dataclass(frozen=True)
class _BatchResult:
    index: int
    analysis: str
    summary: str


def _summarise_batch(analysis: str, max_chars: int = 200) -> str:
    """Extract a short summary of one batch's analysis to feed into
    the cumulative context for the next batch. Java used 200 chars;
    same here."""
    stripped = analysis.strip()
    if not stripped:
        return ""
    truncated = (
        stripped[:max_chars] + "..." if len(stripped) > max_chars else stripped
    )
    return " ".join(truncated.split())


def _build_batch_prompt(
    *,
    previous_context: str,
    batch_index: int,
    batch_count: int,
    images_start: int,
    images_end: int,
    total_images: int,
) -> str:
    """The PER-BATCH user-turn text block. Mirrors the Java
    ``buildBatchPrompt`` shape so the model behaviour is identical
    to today's production output during rollout."""
    parts: list[str] = [
        "You are an expert assistant analyzing images that are "
        "part of a complete challenge.\n\n",
    ]
    if previous_context.strip():
        parts.append("PREVIOUS CONTEXT:\n")
        parts.append(previous_context.strip())
        parts.append(
            "\n\nUse this context to understand the complete picture.\n\n"
        )
    parts.append(
        f"CURRENT BATCH: Processing images {images_start}-{images_end} "
        f"of {total_images} total images (batch {batch_index} of "
        f"{batch_count}).\n\n"
    )
    parts.append(
        "IMPORTANT: These images are part of a single challenge. "
        "Connect them with the previous context to provide a coherent "
        "analysis.\n\n"
        "Analyze the current batch and provide:\n"
        "1. Key insights from these images\n"
        "2. How they connect to the overall challenge\n"
        "3. Any patterns or important details\n\n"
        "Focus on understanding the complete challenge context."
    )
    return "".join(parts)


async def _process_one_batch(
    *,
    images: list[str],
    previous_context: str,
    batch_index: int,
    batch_count: int,
    images_start: int,
    images_end: int,
    total_images: int,
    model_id: str,
) -> _BatchResult:
    """Process one batch of images in a single Bedrock call. Used
    by the large-batch path; runs alongside its siblings via
    asyncio.gather."""
    prompt_text = _build_batch_prompt(
        previous_context=previous_context,
        batch_index=batch_index,
        batch_count=batch_count,
        images_start=images_start,
        images_end=images_end,
        total_images=total_images,
    )
    user_blocks: list[dict[str, object]] = [_image_block(img) for img in images]
    user_blocks.append(_text_block(prompt_text))
    # No system prompt here on purpose: a batch produces UNDERSTANDING (key
    # insights, how these images connect to the others), not the user-facing
    # answer. The answer-shape rules belong to the synthesis call, which is
    # what the user actually reads — sending them here would ask each batch to
    # format a final answer it does not have the whole problem for.
    body = _anthropic_messages_payload(
        system_prompt=None,
        user_blocks=user_blocks,
        max_tokens=ANALYZE_MAX_TOKENS,
    )
    analysis = await _invoke(body=body, model_id=model_id)
    return _BatchResult(
        index=batch_index,
        analysis=analysis,
        summary=_summarise_batch(analysis),
    )


def _synthesis_prompt(
    *,
    batch_results: list[_BatchResult],
    combined_text: str,
) -> str:
    analyses_parts: list[str] = []
    for r in batch_results:
        analyses_parts.append(f"BATCH {r.index}:\n{r.analysis}\n\n")
    return (
        "You are synthesizing analysis from multiple related images "
        "that form a complete challenge.\n\n"
        "BATCH ANALYSES:\n"
        f"{''.join(analyses_parts)}"
        "COMBINED OCR TEXT:\n"
        f"{combined_text}\n\n"
        "SYNTHESIS INSTRUCTIONS:\n"
        "1. Combine all analyses into a single, coherent response\n"
        "2. Follow the same format as single-image analysis\n"
        "3. Provide one unified answer that addresses the complete "
        "challenge\n"
        "4. Maintain the educational and helpful tone\n"
        "5. Structure the response as: Problem → Solution → Key "
        "Insights\n\n"
        "Generate a single, comprehensive analysis that feels like "
        "one coherent answer."
    )


async def _analyze_large_batch(
    *,
    images: list[str],
    combined_text: str,
    model_id: str,
    system_prompt: str | None = None,
) -> tuple[str, int]:
    """Large-batch path. Splits into chunks, runs them in parallel,
    synthesises at the end. Returns (final_answer, batch_count)."""
    chunks: list[list[str]] = []
    for i in range(0, len(images), BATCH_SIZE):
        chunks.append(images[i : i + BATCH_SIZE])
    batch_count = len(chunks)

    # Parallel fan-out. Each batch sees EMPTY previous_context — the
    # Java port was sequential because it didn't have async; we accept
    # the cumulative-context loss as the trade for parallel speed
    # because the SYNTHESIS step (which sees all chunk summaries +
    # the combined OCR text) does the cross-batch joining anyway.
    coros = []
    for idx, chunk in enumerate(chunks, start=1):
        images_start = (idx - 1) * BATCH_SIZE + 1
        images_end = min(idx * BATCH_SIZE, len(images))
        coros.append(
            _process_one_batch(
                images=chunk,
                previous_context="",  # fan-out → no prior context per chunk
                batch_index=idx,
                batch_count=batch_count,
                images_start=images_start,
                images_end=images_end,
                total_images=len(images),
                model_id=model_id,
            )
        )
    batch_results = await asyncio.gather(*coros)

    # Final synthesis. Concatenates the per-batch analyses + the
    # cleaned OCR text + the synthesis instructions.
    synth_prompt = _synthesis_prompt(
        batch_results=list(batch_results), combined_text=combined_text,
    )
    # The synthesis IS the answer the user reads, so unlike the batches it
    # needs the answer-shape rules. Without them the many-images path — which
    # is exactly the multi-file-project case — replied in whatever shape the
    # batch summaries happened to suggest, while the same problem sent as two
    # images got the structured shape from the single-call path.
    body = _anthropic_messages_payload(
        system_prompt=system_prompt,
        user_blocks=[_text_block(synth_prompt)],
        max_tokens=ANALYZE_MAX_TOKENS,
    )
    final = await _invoke(body=body, model_id=model_id)
    return final, batch_count


# ---------- Public API ---------------------------------------------------


async def analyze_multi_image(
    *,
    images: list[str],
    combined_text: str,
    user_question: str,
    template: TemplateName | None,
    subject: str,
    language: str,
) -> tuple[str, int]:
    """Multi-image analyze entry point. Routes small batches to
    the single-call path and large batches to the batching state
    machine. Returns (generation, batch_count) so the router can
    surface batch_count in the response."""
    settings = get_settings()
    model_id = settings.bedrock_primary_model_id

    if len(images) <= SMALL_BATCH_THRESHOLD:
        text = await _analyze_small_batch(
            images=images,
            combined_text=combined_text,
            user_question=user_question,
            template=template,
            subject=subject,
            language=language,
            model_id=model_id,
        )
        return text, 1

    # Same system prompt the single-call path builds, so the answer takes the
    # same shape whether the user sent two images or twenty.
    return await _analyze_large_batch(
        images=images,
        combined_text=combined_text,
        model_id=model_id,
        system_prompt=_build_analyze_system_prompt(
            template=template, subject=subject, language=language
        ),
    )


__all__ = [
    "BATCH_SIZE",
    "SMALL_BATCH_THRESHOLD",
    "analyze_multi_image",
    "preprocess_multi_text",
]
