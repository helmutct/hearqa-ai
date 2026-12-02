"""Async S3 client for video download + extracted-text writes.

Used by the video SQS handler (A4 redo) to:
  - Validate uploaded video object size via HEAD before pulling bytes
    (defence in depth — the presigned URL signature binds content-
    length so S3 should already reject oversized uploads, but the HEAD
    check prevents OOM if anything slips past).
  - Download inline video bytes (≤15 MB cap — within Gemini's 50 MB
    inline-content limit).
  - Write the extracted text alongside the video in S3 so the RAG path
    can pull it via the standard ``library/{userId}/{docId}/extracted.txt``
    key shape, identical to the Java `UserDocumentService` writer.

All operations are tightly scoped to the buckets the worker needs;
broad list / delete are deliberately not exposed.
"""

from __future__ import annotations

import aioboto3

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable, ValidationError

log = get_logger(__name__)


# Mirror the Java-side cap. Set to 15 MB; presigned-URL signatures bind
# content-length so anything past this is already rejected at upload
# time — the HEAD check below is defence in depth.
MAX_VIDEO_BYTES = 15 * 1024 * 1024


def _session() -> aioboto3.Session:
    return aioboto3.Session(region_name=get_settings().aws_region)


async def head_object_size(bucket: str, key: str) -> int:
    """HEAD an S3 object and return ``ContentLength``. Raises
    ``UpstreamUnavailable`` on any S3 error so callers can surface a
    consistent failure shape on the SQS retry path."""
    async with _session().client("s3") as s3:  # type: ignore[reportGeneralTypeIssues]
        try:
            response = await s3.head_object(Bucket=bucket, Key=key)
        except Exception as exc:
            log.exception("s3_head_failed", bucket=bucket, key=key)
            raise UpstreamUnavailable(
                f"S3 HEAD failed: {type(exc).__name__}",
            ) from exc
    size = int(response.get("ContentLength", 0))
    log.debug("s3_head_ok", bucket=bucket, key=key, size_bytes=size)
    return size


async def download_object(bucket: str, key: str, max_bytes: int = MAX_VIDEO_BYTES) -> bytes:
    """Stream an S3 object into memory, capped at ``max_bytes``.

    Raises:
      - ``ValidationError`` when the object exceeds the cap (the
        presigned-URL signature should already reject these at upload,
        but we re-check on read).
      - ``UpstreamUnavailable`` on any other S3 failure.
    """
    size = await head_object_size(bucket, key)
    if size > max_bytes:
        raise ValidationError(
            f"S3 object {key} is {size} bytes — exceeds the {max_bytes}-byte cap",
        )

    async with _session().client("s3") as s3:  # type: ignore[reportGeneralTypeIssues]
        try:
            response = await s3.get_object(Bucket=bucket, Key=key)
            body = response["Body"]
            data = await body.read()
        except Exception as exc:
            log.exception("s3_get_failed", bucket=bucket, key=key)
            raise UpstreamUnavailable(
                f"S3 GetObject failed: {type(exc).__name__}",
            ) from exc

    log.info(
        "s3_get_ok",
        bucket=bucket,
        key=key,
        size_bytes=len(data),
    )
    return data


async def get_object_bytes(bucket: str, key: str) -> bytes | None:
    """Read a raw S3 object. Returns ``None`` (not an exception) on a missing
    key — callers treat "no object yet" as a normal cache-miss, not an error."""
    async with _session().client("s3") as s3:  # type: ignore[reportGeneralTypeIssues]
        try:
            response = await s3.get_object(Bucket=bucket, Key=key)
            body = response["Body"]
            return await body.read()
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if code in ("NoSuchKey", "404"):
                return None
            log.exception("s3_get_bytes_failed", bucket=bucket, key=key)
            raise UpstreamUnavailable(
                f"S3 GetObject failed: {type(exc).__name__}",
            ) from exc


async def put_bytes_object(bucket: str, key: str, body: bytes, content_type: str) -> None:
    """Write a raw byte payload (e.g. gzipped JSON) to S3."""
    async with _session().client("s3") as s3:  # type: ignore[reportGeneralTypeIssues]
        try:
            await s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType=content_type)
        except Exception as exc:
            log.exception("s3_put_bytes_failed", bucket=bucket, key=key)
            raise UpstreamUnavailable(
                f"S3 PutObject failed: {type(exc).__name__}",
            ) from exc
    log.debug("s3_put_bytes_ok", bucket=bucket, key=key, size_bytes=len(body))


async def put_text_object(bucket: str, key: str, body: str, content_type: str = "text/plain") -> None:
    """Write a plain-text object to S3. Used by the video worker to land
    extracted text under ``library/{userId}/{docId}/extracted.txt`` so
    the live-AI RAG path picks it up — same shape Java's
    UserDocumentService.writeVideoExtractedTextToS3 produced."""
    async with _session().client("s3") as s3:  # type: ignore[reportGeneralTypeIssues]
        try:
            await s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=body.encode("utf-8"),
                ContentType=content_type,
            )
        except Exception as exc:
            log.exception("s3_put_failed", bucket=bucket, key=key)
            raise UpstreamUnavailable(
                f"S3 PutObject failed: {type(exc).__name__}",
            ) from exc

    log.debug(
        "s3_put_ok",
        bucket=bucket,
        key=key,
        size_bytes=len(body.encode("utf-8")),
    )


__all__ = [
    "MAX_VIDEO_BYTES",
    "download_object",
    "get_object_bytes",
    "head_object_size",
    "put_bytes_object",
    "put_text_object",
]
