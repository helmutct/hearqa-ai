"""One-shot RAG backfill (Track 1.5).

Indexes every pre-existing user document whose chunks were not
populated by the live indexing path (Track 1.1 / 1.2 / 1.4).
Run this once after deploying the live indexing wiring; it scans
every UserDocument row in the table, reads the persisted
``library/{userId}/{docId}/extracted.txt`` from S3, and fires
``index_document`` for each — sequential with a small pause so the
embedding model + DDB writes stay well within throughput limits.

Idempotent: the underlying ``index_document`` does atomic delete-
then-insert keyed on ``(user_id, doc_id)``, so re-running the
script is safe — it simply replaces the chunks it produced last
time.

Run modes
=========

    # Dry-run: print exactly what WOULD happen, do nothing.
    uv run python scripts/backfill_rag_index.py --dry-run

    # Real run; default pacing 500 ms / doc.
    uv run python scripts/backfill_rag_index.py

    # Limit to a single user (helpful for spot checks).
    uv run python scripts/backfill_rag_index.py --user-id <sub-do-cognito>

    # Speed it up if the embedding + DDB metrics show plenty of room.
    uv run python scripts/backfill_rag_index.py --pause-ms 200

Auth
====

This script runs against the live AWS account (DDB + S3 + Bedrock).
Run from a developer laptop with credentials that can
read+write on the HearQA table, read the library-bucket extracted
text, and invoke the Titan embed model. The Lambda IAM does not
need to grant this script anything — it's not a Lambda.

Environment
===========

DYNAMODB_TABLE_NAME (default: HearQA)
LIBRARY_BUCKET      (default: hearqa-user-documents-180294194516)
BEDROCK_PRIMARY_MODEL_ID etc. picked up by the existing ``embed_one``
    / ``index_document`` stack via the Pydantic settings object.

Cap
===

Skips:
- archived UserDocument rows
- docs whose ``extractedTextLength`` is missing or < 50 chars
  (matches the live-path threshold from Track 1.4 — session-
  capture photos with junk OCR are not worth indexing)
- docs whose S3 ``extracted.txt`` object is missing (logged + counted
  in the final report, but not retried)

Report
======

At the end, prints:
- total scanned
- skipped (archived, threshold, missing S3)
- indexed (with chunk-count distribution)
- failures (with per-failure error type)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

# Add the package root so ``from hearqa_ai....`` imports work when this
# script runs from the repo root (not from inside the package).
sys.path.insert(
    0,
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")),
)

import aioboto3
from botocore.exceptions import ClientError

from hearqa_ai.rag.service import index_document

_DEFAULT_TABLE = os.environ.get("DYNAMODB_TABLE_NAME", "HearQA")
_DEFAULT_BUCKET = os.environ.get(
    "LIBRARY_BUCKET",
    "hearqa-user-documents-180294194516",
)

# Match the Track 1.4 threshold so the backfill produces an index
# distribution indistinguishable from the live indexing path.
_OCR_THRESHOLD_CHARS = 50


@dataclass
class DocRow:
    user_id: str
    doc_id: str
    source: str
    extracted_text_length: int
    archived_at: int | None
    s3_prefix: str | None


def _scan_user_documents(
    table_name: str,
    user_id_filter: str | None,
) -> Iterator[DocRow]:
    """Yield every UserDocument row. Optionally narrow to one user."""
    import boto3  # sync boto3 for scan; aioboto3 only inside async helpers

    ddb = boto3.client("dynamodb")
    paginator = ddb.get_paginator("scan")

    # SK begins_with DOCUMENT# is the cheapest filter for the single-
    # table layout; the scan still pays full RCU on the table but at
    # least we don't filter client-side on every row's existence.
    expr_attrs = {":sk_prefix": {"S": "DOCUMENT#"}}
    filter_expr = "begins_with(SK, :sk_prefix)"

    if user_id_filter:
        expr_attrs[":pk"] = {"S": f"USER#{user_id_filter}"}
        filter_expr += " AND PK = :pk"

    for page in paginator.paginate(
        TableName=table_name,
        FilterExpression=filter_expr,
        ExpressionAttributeValues=expr_attrs,
    ):
        for item in page.get("Items", []):
            user_id = item.get("userId", {}).get("S")
            doc_id = item.get("docId", {}).get("S")
            if not user_id or not doc_id:
                continue
            source = item.get("source", {}).get("S", "library")
            extracted_raw = item.get("extractedTextLength", {}).get("N", "0")
            try:
                extracted_text_length = int(extracted_raw)
            except (TypeError, ValueError):
                extracted_text_length = 0
            archived_raw = item.get("archivedAt", {}).get("N")
            archived_at = int(archived_raw) if archived_raw else None
            s3_prefix = item.get("s3Prefix", {}).get("S")
            yield DocRow(
                user_id=user_id,
                doc_id=doc_id,
                source=source,
                extracted_text_length=extracted_text_length,
                archived_at=archived_at,
                s3_prefix=s3_prefix,
            )


async def _read_extracted_text(
    bucket: str,
    user_id: str,
    doc_id: str,
) -> str | None:
    """Read the persisted extracted.txt; None if missing."""
    key = f"library/{user_id}/{doc_id}/extracted.txt"
    session = aioboto3.Session()
    async with session.client("s3") as s3:
        try:
            resp = await s3.get_object(Bucket=bucket, Key=key)
            body = await resp["Body"].read()
            return body.decode("utf-8", errors="replace")
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404"):
                return None
            raise


def _should_skip(doc: DocRow) -> tuple[bool, str]:
    if doc.archived_at is not None:
        return True, "archived"
    if doc.extracted_text_length < _OCR_THRESHOLD_CHARS:
        return True, f"below-threshold ({doc.extracted_text_length} < {_OCR_THRESHOLD_CHARS})"
    return False, ""


async def _backfill_one(
    bucket: str,
    doc: DocRow,
    dry_run: bool,
) -> tuple[str, str]:
    """Index one doc. Returns (outcome, detail)."""
    text = await _read_extracted_text(bucket, doc.user_id, doc.doc_id)
    if text is None:
        return ("missing-s3", "extracted.txt absent")
    if len(text) < _OCR_THRESHOLD_CHARS:
        # Defense in depth — extractedTextLength on the row claimed
        # ≥ 50 but the actual S3 body is shorter. Skip; don't crash.
        return (
            "below-threshold-s3",
            f"s3 body {len(text)} chars (row claimed {doc.extracted_text_length})",
        )

    if dry_run:
        return ("dry-run", f"would index {len(text)} chars")

    result = await index_document(
        user_id=doc.user_id,
        doc_id=doc.doc_id,
        content=text,
        chunk_size_tokens=1000,
        overlap_tokens=200,
    )
    return (
        "indexed",
        (
            f"chunks_written={result['chunks_written']}, "
            f"chunks_deleted={result['chunks_deleted']}, "
            f"embed_tokens={result['embed_token_count']}"
        ),
    )


async def _run(
    table_name: str,
    bucket: str,
    user_id_filter: str | None,
    dry_run: bool,
    pause_ms: int,
) -> None:
    print(f"[backfill] table={table_name} bucket={bucket} dry_run={dry_run} pause_ms={pause_ms}")
    if user_id_filter:
        print(f"[backfill] user_id_filter={user_id_filter}")

    outcomes: Counter[str] = Counter()
    failures: list[str] = []
    chunks_per_doc: list[int] = []
    started = time.monotonic()

    docs = list(_scan_user_documents(table_name, user_id_filter))
    total = len(docs)
    print(f"[backfill] scanned {total} UserDocument row(s)")

    for i, doc in enumerate(docs, start=1):
        skip, why = _should_skip(doc)
        if skip:
            outcomes[f"skipped/{why.split(' ')[0]}"] += 1
            continue
        try:
            outcome, detail = await _backfill_one(bucket, doc, dry_run)
            outcomes[outcome] += 1
            if outcome == "indexed":
                # Pull chunk count out of detail for the histogram
                if "chunks_written=" in detail:
                    try:
                        chunks_per_doc.append(
                            int(detail.split("chunks_written=")[1].split(",")[0])
                        )
                    except (IndexError, ValueError):
                        pass
            print(
                f"[backfill] {i}/{total} user={doc.user_id[:8]}... doc={doc.doc_id[:8]}... "
                f"src={doc.source} -> {outcome} ({detail})"
            )
        except Exception as exc:
            outcomes["failed"] += 1
            failures.append(
                f"{doc.user_id[:8]}/{doc.doc_id[:8]} ({doc.source}): "
                f"{type(exc).__name__}: {exc}"
            )
            print(
                f"[backfill] {i}/{total} user={doc.user_id[:8]}... doc={doc.doc_id[:8]}... "
                f"src={doc.source} -> FAILED ({type(exc).__name__}: {exc})"
            )
        if pause_ms > 0 and not dry_run:
            await asyncio.sleep(pause_ms / 1000.0)

    elapsed = time.monotonic() - started
    print("")
    print("=" * 60)
    print(f"[backfill] DONE in {elapsed:.1f}s")
    print(f"[backfill] total scanned: {total}")
    print("[backfill] outcomes:")
    for outcome, n in outcomes.most_common():
        print(f"           {outcome}: {n}")
    if chunks_per_doc:
        chunks_per_doc.sort()
        median = chunks_per_doc[len(chunks_per_doc) // 2]
        print(
            f"[backfill] chunks/doc — min={chunks_per_doc[0]} "
            f"p50={median} p95={chunks_per_doc[int(len(chunks_per_doc) * 0.95)]} "
            f"max={chunks_per_doc[-1]}"
        )
    if failures:
        print("")
        print(f"[backfill] FAILURES ({len(failures)}):")
        for line in failures[:50]:
            print(f"           {line}")
        if len(failures) > 50:
            print(f"           ... + {len(failures) - 50} more")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions without invoking Bedrock or DDB writes",
    )
    parser.add_argument(
        "--user-id",
        default=None,
        help="Restrict backfill to one user_id (the canonical Cognito sub)",
    )
    parser.add_argument(
        "--pause-ms",
        type=int,
        default=500,
        help="Milliseconds to sleep between docs (default 500)",
    )
    parser.add_argument(
        "--table",
        default=_DEFAULT_TABLE,
        help="DDB table name (default: env DYNAMODB_TABLE_NAME or HearQA)",
    )
    parser.add_argument(
        "--bucket",
        default=_DEFAULT_BUCKET,
        help="Library S3 bucket (default: env LIBRARY_BUCKET or "
             "hearqa-user-documents-180294194516)",
    )
    args = parser.parse_args()

    asyncio.run(
        _run(
            table_name=args.table,
            bucket=args.bucket,
            user_id_filter=args.user_id,
            dry_run=args.dry_run,
            pause_ms=args.pause_ms,
        )
    )


if __name__ == "__main__":
    main()
