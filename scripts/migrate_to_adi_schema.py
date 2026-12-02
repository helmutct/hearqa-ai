"""One-time migration script — Adi-first DDB + S3 cleanup
(user-confirmed clean-slate posture).

Operator step. Run ONCE in prod after the operator confirms "no real
user data needs preservation":

  uv run python scripts/migrate_to_adi_schema.py \
    --table $HEARQA_DDB_TABLE \
    --library-bucket $HEARQA_LIBRARY_BUCKET \
    --session-bucket $HEARQA_SESSION_UPLOADS_BUCKET \
    --dry-run            # default — prints what would change
    --confirm-drop       # actually executes

What it does, per doc 11 + the no-orphans directive:

  Pre-launch + maintenance gate ON means we don't preserve legacy
  rows. Every legacy SK prefix is DROPPED, AND every S3 file referenced
  by those rows is deleted alongside — no DB row left without its file,
  no S3 file left without its row.

  DROP from DDB:
    - SESSION#, TURN#, FEED_ITEM#, CONV_SUMMARY# — session-coupled rows
    - DOCUMENT# — legacy library-file rows
    - CHUNK# — RAG chunks (file-keyed; orphaned once DOCUMENT# rows drop)

  DROP from S3 (the row's own bucket+s3Prefix, if present):
    - For each DOCUMENT# row, the `bucket` + `s3Prefix` attributes name
      the S3 location; we list + delete every object under that prefix.
    - Default to ``--library-bucket`` when the row's bucket field is
      blank (legacy library uploads pre-date the per-row bucket field).

  KEEP untouched:
    - SESSION_PACK_CREDIT#, SUBSCRIPTION#, VOICE_PROFILE#, USER#PROFILE

Reversibility: none. A snapshot export of the table + S3 prefix should
run BEFORE this script — recommended via the AWS console's
point-in-time recovery and an `aws s3 sync` of the relevant prefixes
to a backup bucket before execution.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from collections.abc import Iterable

try:
    import boto3
    from botocore.exceptions import ClientError
except ImportError:  # pragma: no cover — script is a one-off operator tool
    print("boto3 is required to run this migration; install before executing.")
    sys.exit(1)


LEGACY_SK_PREFIXES = (
    "SESSION#",
    "TURN#",
    "FEED_ITEM#",
    "CONV_SUMMARY#",
    # DOCUMENT# rows were the legacy library-file storage. Per the
    # clean-slate posture we drop them too — users re-upload after
    # cutover. No rename, no migration of test data.
    "DOCUMENT#",
    # CHUNK# rows are RAG embeddings for documents we're dropping;
    # orphaned the moment DOCUMENT# rows go. Drop in the same pass so
    # the table doesn't carry chunks pointing at deleted documents.
    "CHUNK#",
)

# Per-row attribute names mapping the legacy LibraryFile entity to S3.
# DDB items are returned by boto3's resource interface as plain dicts.
S3_PREFIX_ATTR = "s3Prefix"
S3_BUCKET_ATTR = "bucket"


def iter_table_items(table) -> Iterable[dict]:
    """Yield every item via paginated scan. For prod-sized tables prefer
    a parallel scan; this single-process scan is fine while the
    maintenance gate is ON and the table is small."""
    last_key = None
    while True:
        kwargs = {}
        if last_key is not None:
            kwargs["ExclusiveStartKey"] = last_key
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            yield item
        last_key = page.get("LastEvaluatedKey")
        if last_key is None:
            return


def classify(sk: str) -> str:
    for prefix in LEGACY_SK_PREFIXES:
        if sk.startswith(prefix):
            return "DROP"
    return "KEEP"


def collect_s3_targets(item: dict, default_bucket: str) -> tuple[str, str] | None:
    """For a row about to be dropped, extract (bucket, s3_prefix) of any
    S3 files it owns. Returns ``None`` when the row references no S3
    object (CHUNK#, SESSION#, TURN#, FEED_ITEM# — those are pure DDB).
    """
    prefix = item.get(S3_PREFIX_ATTR)
    if not prefix or not isinstance(prefix, str):
        return None
    bucket = item.get(S3_BUCKET_ATTR)
    if not bucket or not isinstance(bucket, str) or not bucket.strip():
        bucket = default_bucket
    if not bucket:
        return None
    return bucket, prefix


def delete_s3_prefix(s3, bucket: str, prefix: str) -> int:
    """List + delete every object under ``s3://bucket/prefix``.
    Returns the count of objects deleted. Logs and continues on per-
    object errors so a single permission glitch doesn't stop the
    cleanup of the rest of the table."""
    deleted = 0
    continuation = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": prefix}
        if continuation is not None:
            kwargs["ContinuationToken"] = continuation
        try:
            response = s3.list_objects_v2(**kwargs)
        except ClientError as exc:
            print(f"  ! list_objects_v2 failed bucket={bucket} prefix={prefix}: {exc}")
            return deleted

        keys = [{"Key": obj["Key"]} for obj in response.get("Contents", [])]
        if keys:
            try:
                s3.delete_objects(Bucket=bucket, Delete={"Objects": keys, "Quiet": True})
                deleted += len(keys)
            except ClientError as exc:
                print(f"  ! delete_objects failed bucket={bucket} prefix={prefix}: {exc}")
                return deleted

        if not response.get("IsTruncated"):
            break
        continuation = response.get("NextContinuationToken")
    return deleted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--table", required=True, help="DynamoDB table name")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument(
        "--library-bucket",
        default="",
        help="Default S3 bucket for DOCUMENT# rows whose `bucket` attr is blank.",
    )
    parser.add_argument(
        "--session-bucket",
        default="",
        help=(
            "Session-uploads bucket. We additionally wipe the prefix `videos/` "
            "+ `photos/` here once everything else is done, in case rows that "
            "owned those objects were already gone before this run."
        ),
    )
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument(
        "--confirm-drop",
        action="store_true",
        help="Execute the deletes. Without this, the script only prints.",
    )
    args = parser.parse_args()

    ddb = boto3.resource("dynamodb", region_name=args.region)
    table = ddb.Table(args.table)
    s3 = boto3.client("s3", region_name=args.region)

    drop_count = 0
    keep_count = 0
    s3_targets: list[tuple[str, str]] = []

    for item in iter_table_items(table):
        pk = item["PK"]
        sk = item["SK"]
        action = classify(sk)
        if action == "DROP":
            drop_count += 1
            # Capture S3 targets BEFORE the DDB delete so we don't lose
            # the bucket+prefix on rows we still need to find.
            target = collect_s3_targets(item, args.library_bucket)
            if target is not None:
                s3_targets.append(target)
            if args.confirm_drop:
                table.delete_item(Key={"PK": pk, "SK": sk})
        else:
            keep_count += 1

    # Dedup S3 targets — multiple rows often share a prefix (e.g.
    # several chunks under the same library/{userId}/{docId}/).
    unique_targets: dict[str, set[str]] = defaultdict(set)
    for bucket, prefix in s3_targets:
        unique_targets[bucket].add(prefix)

    print(f"DROP   : {drop_count} legacy DDB rows")
    print(f"KEEP   : {keep_count} DDB rows untouched")
    print(
        "S3     : "
        f"{sum(len(v) for v in unique_targets.values())} unique prefixes across "
        f"{len(unique_targets)} buckets"
    )

    s3_deleted = 0
    if args.confirm_drop:
        for bucket, prefixes in unique_targets.items():
            for prefix in prefixes:
                count = delete_s3_prefix(s3, bucket, prefix)
                s3_deleted += count
                print(f"  s3://{bucket}/{prefix} — {count} objects deleted")

        # Belt-and-braces sweep of the session-uploads bucket. Captures
        # files that were referenced by rows already gone before this
        # run (e.g. session captures from earlier test cycles). Skipped
        # when --session-bucket is empty.
        if args.session_bucket:
            for prefix in ("videos/", "photos/"):
                count = delete_s3_prefix(s3, args.session_bucket, prefix)
                s3_deleted += count
                print(f"  s3://{args.session_bucket}/{prefix} — {count} objects deleted (sweep)")

        print(f"S3 objects deleted: {s3_deleted}")
        print("Migration complete.")
    else:
        print()
        print("Dry-run mode (default). Re-run with --confirm-drop to execute.")
        if unique_targets:
            print("Sample S3 targets (up to 10):")
            shown = 0
            for bucket, prefixes in unique_targets.items():
                for prefix in sorted(prefixes):
                    print(f"  s3://{bucket}/{prefix}")
                    shown += 1
                    if shown >= 10:
                        break
                if shown >= 10:
                    break

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
