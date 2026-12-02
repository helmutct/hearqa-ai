#!/usr/bin/env python3
"""Consolidate a user's per-user data from a SECONDARY Cognito sub onto their
CANONICAL sub (PrimaryCognitoUserId).

Background: one human can have several Cognito identities (email/password +
Google) sharing one email, each with a distinct `sub`. The pre-token-generation
Lambda emits a `canonical_sub` claim and the backend now keys every per-user
partition by it. Data written before that fix (or under a secondary identity)
sits at the wrong PK and becomes invisible after the fix. This script moves it.

It rewrites the PK of every row under the secondary prefixes onto the canonical
prefixes, using a CONDITIONAL put (attribute_not_exists(PK)) so it never
overwrites a row the canonical identity already owns — collisions are reported
and the source row is left in place for manual review. Source rows are deleted
only after a successful move.

Partitions handled:
    USER#{sub}          → chats, messages, memory, projects, RAG chunks,
                          documents, sessions, usage, …
    TVDEVICE#*          → boundSub attribute is rewritten in place

⚠️ O prefixo `IPTV#USER#{sub}` saiu desta lista em 2026-12 com as fontes de
vídeo do usuário: não existe mais linha para mover ali.

Usage:
    python migrate_canonical_identity.py --from-sub <SECONDARY> --to-sub <CANON> [--apply]
Without --apply it is a DRY RUN (prints what it would do, changes nothing).
"""

from __future__ import annotations

import argparse
import sys

import boto3
from botocore.exceptions import ClientError

TABLE = "HearQA"
REGION = "us-east-1"
USER_PREFIXES = ("USER#",)


def query_pk(table, pk: str) -> list[dict]:
    items: list[dict] = []
    kwargs = {
        "KeyConditionExpression": "PK = :pk",
        "ExpressionAttributeValues": {":pk": pk},
    }
    while True:
        resp = table.query(**kwargs)
        items.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return items


def move_partition(table, from_pk: str, to_pk: str, apply: bool) -> tuple[int, int, int]:
    moved = skipped = 0
    items = query_pk(table, from_pk)
    for it in items:
        sk = it["SK"]
        new = dict(it)
        new["PK"] = to_pk
        if not apply:
            print(f"    DRY would move  {from_pk} | {sk}  ->  {to_pk}")
            moved += 1
            continue
        try:
            table.put_item(Item=new, ConditionExpression="attribute_not_exists(PK)")
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                print(f"    SKIP (target exists)  {to_pk} | {sk}")
                skipped += 1
                continue
            raise
        table.delete_item(Key={"PK": from_pk, "SK": sk})
        print(f"    moved  {sk}")
        moved += 1
    return len(items), moved, skipped


def fix_tv_devices(table, from_sub: str, to_sub: str, apply: bool) -> int:
    """Rewrite boundSub on any TV device durably bound to the secondary sub."""
    fixed = 0
    resp = table.scan(
        FilterExpression="begins_with(PK, :p) AND boundSub = :s",
        ExpressionAttributeValues={":p": "TVDEVICE#", ":s": from_sub},
    )
    for it in resp.get("Items", []):
        pk = it["PK"]
        if not apply:
            print(f"    DRY would rebind  {pk}  boundSub {from_sub} -> {to_sub}")
            fixed += 1
            continue
        table.update_item(
            Key={"PK": pk, "SK": it["SK"]},
            UpdateExpression="SET boundSub = :to",
            ExpressionAttributeValues={":to": to_sub},
        )
        print(f"    rebound  {pk}")
        fixed += 1
    return fixed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-sub", required=True, help="secondary sub to drain")
    ap.add_argument("--to-sub", required=True, help="canonical sub to consolidate onto")
    ap.add_argument("--apply", action="store_true", help="perform writes (default: dry run)")
    args = ap.parse_args()

    if args.from_sub == args.to_sub:
        print("from-sub and to-sub are identical — nothing to do.")
        return 1

    table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"=== Canonical-identity migration [{mode}] ===")
    print(f"  from (secondary): {args.from_sub}")
    print(f"  to   (canonical): {args.to_sub}\n")

    total_seen = total_moved = total_skipped = 0
    for prefix in USER_PREFIXES:
        from_pk, to_pk = prefix + args.from_sub, prefix + args.to_sub
        print(f"-- partition {from_pk}")
        seen, moved, skipped = move_partition(table, from_pk, to_pk, args.apply)
        print(f"   seen={seen} moved={moved} skipped(collision)={skipped}")
        total_seen += seen
        total_moved += moved
        total_skipped += skipped

    print("-- TV device bindings")
    rebound = fix_tv_devices(table, args.from_sub, args.to_sub, args.apply)

    print(f"\n=== {mode} done: seen={total_seen} moved={total_moved} "
          f"skipped={total_skipped} tv_rebound={rebound} ===")
    if not args.apply:
        print("Re-run with --apply to perform the migration.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
