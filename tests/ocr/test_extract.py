"""Tests for hearqa_ai.ocr — structured OCR via PydanticAI.

The Bedrock call is mocked at the PydanticAI agent boundary so the
suite stays hermetic. We assert:

1. The base64 decoder rejects malformed input cleanly before any
   model call (so the failure shows up as 422, not a confusing 503).
2. Blank extractions are forced to success=False regardless of what
   the model claimed (defence against silent zero-length 'successes').
3. PydanticAI surfaces a typed OcrResponse to the caller (no JSON-from-
   prose path can reach the wire).
4. The data: URI prefix is stripped if a caller forgets to.
"""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.models.test import TestModel

from hearqa_ai.ocr.agent import _build_agent, _strip_data_uri, extract_text
from hearqa_ai.ocr.schemas import ContentType, OcrResponse
from hearqa_ai.shared.errors import ValidationError

# A 1x1 transparent PNG. Real bytes so the base64 round-trips through
# validation cleanly; the model never actually looks at it because we
# replace the agent with a TestModel.
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_TINY_PNG_B64 = base64.b64encode(_TINY_PNG).decode("ascii")


def setup_function() -> None:
    """Clear the lru_cache on the agent factory between tests so each
    test gets a fresh agent (preventing state bleed when one test
    swaps the underlying model for a TestModel)."""
    _build_agent.cache_clear()


# ---- Base64 decode + validation ---------------------------------------------


@pytest.mark.asyncio
async def test_malformed_base64_raises_validation_error() -> None:
    """A garbled base64 payload must surface as our ValidationError
    (which becomes a clean 422), NOT bubble up as a confusing 503
    from the Bedrock upstream."""
    with pytest.raises(ValidationError) as exc_info:
        await extract_text("not!!base64!!", media_type="image/jpeg")
    assert "base64" in str(exc_info.value).lower()


@pytest.mark.asyncio
async def test_empty_base64_raises_validation_error() -> None:
    """Empty payload — the schema's min_length=4 catches this at the
    router layer, but the agent function is also called directly
    by future internal callers so guard inside as well."""
    with pytest.raises(ValidationError):
        # Four padding chars decode to zero bytes — passes the schema
        # min_length but the agent must still reject.
        await extract_text("====", media_type="image/jpeg")


def test_strip_data_uri_removes_prefix() -> None:
    """Defensive: if a caller forgets to strip the data: URI prefix,
    the agent strips it before sending to Bedrock so the call still
    succeeds."""
    stripped = _strip_data_uri(f"data:image/png;base64,{_TINY_PNG_B64}")
    assert stripped == _TINY_PNG_B64


def test_strip_data_uri_passthrough_on_bare_base64() -> None:
    assert _strip_data_uri(_TINY_PNG_B64) == _TINY_PNG_B64


# ---- Agent output normalisation ---------------------------------------------


@pytest.mark.asyncio
async def test_agent_returns_typed_response_via_pydantic_ai() -> None:
    """Use PydanticAI's TestModel to assert structured output shape."""
    expected = OcrResponse(
        extracted_text="def hello():\n    print('world')",
        confidence=0.95,
        content_type=ContentType.CODE,
        language="en",
        success=True,
    )

    fake_agent = _build_agent().override(
        model=TestModel(custom_output_args=expected.model_dump()),
    )

    with fake_agent:
        result = await extract_text(_TINY_PNG_B64, media_type="image/png")

    assert isinstance(result, OcrResponse)
    assert result.extracted_text == "def hello():\n    print('world')"
    assert result.content_type is ContentType.CODE
    assert result.confidence == 0.95
    assert result.success is True


@pytest.mark.asyncio
async def test_blank_extraction_forced_to_success_false() -> None:
    """If the model claims success=True but extracted_text is blank,
    the agent overrides — downstream code (photo-quota accounting) is
    allowed to trust the flag."""
    misleading = OcrResponse(
        extracted_text="   \n\t  ",
        confidence=0.9,
        content_type=ContentType.TEXT,
        language="en",
        success=True,  # the model lied
    )

    fake_agent = _build_agent().override(
        model=TestModel(custom_output_args=misleading.model_dump()),
    )

    with fake_agent:
        result = await extract_text(_TINY_PNG_B64, media_type="image/png")

    assert result.success is False
    assert result.extracted_text == ""
    assert result.confidence == 0.0
    assert result.content_type is ContentType.UNKNOWN


# ---- HTTP endpoint ----------------------------------------------------------


def test_router_returns_structured_response(client: TestClient) -> None:
    """End-to-end HTTP test with the agent layer mocked. The wire shape
    is what the Java CameraController will deserialise; pin it here."""
    canned = OcrResponse(
        extracted_text="What is the time complexity of quicksort?",
        confidence=0.88,
        content_type=ContentType.QUESTION,
        language="en",
        success=True,
    )

    with patch(
        "hearqa_ai.ocr.router.extract_text",
        new=AsyncMock(return_value=canned),
    ):
        response = client.post(
            "/v1/extract-text",
            json={
                "image_base64": _TINY_PNG_B64,
                "media_type": "image/png",
            },
        )

    assert response.status_code == 200
    body = response.json()
    # Wire shape contract — snake_case keys, exact field set.
    assert body == {
        "extracted_text": "What is the time complexity of quicksort?",
        "confidence": 0.88,
        "content_type": "question",
        "language": "en",
        "success": True,
    }


def test_router_uses_default_media_type_when_omitted(client: TestClient) -> None:
    """media_type is optional; defaults to image/jpeg matching the
    website's photo-capture pipeline."""
    canned = OcrResponse(
        extracted_text="ok",
        confidence=0.5,
        content_type=ContentType.TEXT,
        language="en",
        success=True,
    )

    with patch(
        "hearqa_ai.ocr.router.extract_text",
        new=AsyncMock(return_value=canned),
    ) as mock_extract:
        response = client.post(
            "/v1/extract-text",
            json={"image_base64": _TINY_PNG_B64},
        )

    assert response.status_code == 200
    mock_extract.assert_awaited_once()
    # Second positional arg is media_type — confirms the default fired.
    args, kwargs = mock_extract.call_args
    assert args[1] == "image/jpeg" or kwargs.get("media_type") == "image/jpeg"


def test_router_rejects_undersized_payload(client: TestClient) -> None:
    """Schema min_length=4 catches obvious junk (single char etc.) at
    the router layer, no Bedrock call burned."""
    response = client.post(
        "/v1/extract-text",
        json={"image_base64": "x"},
    )
    assert response.status_code == 422


def test_router_rejects_oversized_payload(client: TestClient) -> None:
    """A 13M-char base64 string blows MAX_IMAGE_BASE64_LEN — guard
    against accidental file dumps before any work happens."""
    huge = "A" * 13_000_000
    response = client.post(
        "/v1/extract-text",
        json={"image_base64": huge},
    )
    assert response.status_code == 422


# ---- Schema invariants ------------------------------------------------------


def test_content_type_enum_includes_unknown_sink() -> None:
    """The agent normaliser sets content_type=UNKNOWN on blank
    extractions; that path requires the enum to carry the value."""
    assert ContentType.UNKNOWN.value == "unknown"
    assert {c.value for c in ContentType} == {
        "code",
        "text",
        "math",
        "question",
        "diagram",
        "unknown",
    }


def test_confidence_bounded_in_schema() -> None:
    """Pydantic enforces 0.0-1.0 on confidence; a malformed response
    from the model violating this is rejected at schema time, not
    after the data reaches the caller."""
    with pytest.raises(ValueError):
        OcrResponse(
            extracted_text="hi",
            confidence=1.5,
            content_type=ContentType.TEXT,
            language="en",
            success=True,
        )
