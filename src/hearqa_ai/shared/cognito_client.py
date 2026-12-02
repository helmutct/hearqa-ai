"""Lazy, process-wide `cognito-idp` boto3 client — shared by the BFF auth
router (`auth_bff/router.py`). A Lambda warm container reuses this across
invocations, same pattern as the JWKS cache in `shared/auth.py`.
"""

from __future__ import annotations

import boto3

from hearqa_ai.config import get_settings

_client = None


def get_cognito_idp_client():
    global _client
    if _client is None:
        _client = boto3.client("cognito-idp", region_name=get_settings().aws_region)
    return _client
