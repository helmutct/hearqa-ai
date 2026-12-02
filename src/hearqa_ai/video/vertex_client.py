"""Vertex AI Gen AI client builder for the Python AI service.

Replicates the Java `VertexAiConfig` auth chain in Python: AWS IAM
credentials from the Lambda execution role are exchanged for a Google
STS token via Workload Identity Federation, which then impersonates the
``hearqa-vertex-ai@<project>.iam.gserviceaccount.com`` service account.
NO service-account-key JSON is stored anywhere; the credential chain
is fully short-lived + AWS-anchored.

Local dev fallback: if the WIF env vars are blank, falls back to
``google.auth.default()`` which honours ``gcloud auth application-default
login`` — same path the Java backend uses.

Caching: the client is built lazily on first call and cached for the
lifetime of the warm Lambda container. The underlying
``ExternalAccountCredentials`` refresh their own STS token at the GCP
end without needing us to drive the lifecycle.
"""

from __future__ import annotations

from functools import lru_cache

import google.auth
from google.auth import aws as google_auth_aws
from google.auth.credentials import Credentials
from google.genai import Client
from google.genai.types import HttpOptions

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.errors import UpstreamUnavailable

log = get_logger(__name__)


_CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def _build_wif_credentials(provider: str, sa_email: str) -> Credentials:
    """Build an AWS → GCP WIF credential chain.

    Mirrors the Java `ExternalAccountCredentials.fromStream(...)` path
    but constructed inline rather than from a JSON file. The
    ``credential_source`` block is the Google-prescribed shape for AWS
    IAM source credentials — `google.auth.aws.Credentials` knows how to
    sign the STS request with the local AWS SigV4 identity.
    """
    # Provider names look like:
    #   projects/<project_number>/locations/global/workloadIdentityPools/
    #     aws-lambda-pool/providers/aws-lambda-provider
    audience = f"//iam.googleapis.com/{provider}"
    impersonation_url = (
        f"https://iamcredentials.googleapis.com/v1/projects/-/"
        f"serviceAccounts/{sa_email}:generateAccessToken"
    )
    info = {
        "type": "external_account",
        "audience": audience,
        "subject_token_type": "urn:ietf:params:aws:token-type:aws4_request",
        "token_url": "https://sts.googleapis.com/v1/token",
        "service_account_impersonation_url": impersonation_url,
        "credential_source": {
            "environment_id": "aws1",
            # Lambda surfaces these env vars on every invocation; the
            # google-auth library reads them directly.
            "region_url": "http://169.254.169.254/latest/meta-data/placement/availability-zone",
            "url": (
                "http://169.254.169.254/latest/meta-data/iam/security-credentials"
            ),
            "regional_cred_verification_url": (
                "https://sts.{region}.amazonaws.com?Action=GetCallerIdentity"
                "&Version=2011-06-15"
            ),
        },
    }
    # `Credentials.from_info` is the supported entrypoint for in-memory
    # configuration; takes the same dict shape `from_file` reads from JSON.
    return google_auth_aws.Credentials.from_info(info, scopes=[_CLOUD_PLATFORM_SCOPE])


def _build_local_credentials() -> Credentials:
    """Fall back to application-default credentials. Used in local dev
    when WIF env vars are blank — matches the Java side's local-dev
    behaviour."""
    creds, _project = google.auth.default(scopes=[_CLOUD_PLATFORM_SCOPE])
    return creds


@lru_cache(maxsize=4)
def get_vertex_client(location: str | None = None) -> Client:
    """Return a cached Vertex Gen AI client.

    Raises ``UpstreamUnavailable`` when ``google_project_id`` is unset
    — required for the Vertex API call to succeed, and a clean upstream
    error reads better in the SSE error envelope than the confusing
    Vertex 500 we'd otherwise surface.

    ``location`` overrides ``google_region`` for THIS client. It exists
    because model availability is per-region and the newer Gemini releases
    are served only from ``global``: measured on this project, every 3.x
    Flash id answers on ``locations/global`` and 404s on ``us-central1``,
    while 2.5 answers on both. The cache is keyed on the argument, so a
    second region costs one extra client and the default callers (video,
    voice) keep the exact object they had.
    """
    settings = get_settings()
    project_id = settings.google_project_id
    if not project_id:
        raise UpstreamUnavailable(
            "Vertex AI is not configured (GOOGLE_PROJECT_ID is empty). "
            "The video-analyze endpoint cannot fulfil this request."
        )

    provider = settings.google_workload_identity_provider
    sa_email = settings.google_service_account_email
    using_wif = bool(provider) and bool(sa_email)

    try:
        credentials = (
            _build_wif_credentials(provider, sa_email)
            if using_wif
            else _build_local_credentials()
        )
    except Exception as exc:
        log.exception(
            "vertex_credentials_build_failed",
            using_wif=using_wif,
            sa_email=sa_email if using_wif else None,
        )
        raise UpstreamUnavailable(
            f"Vertex AI credential setup failed: {type(exc).__name__}",
        ) from exc

    effective_location = location or settings.google_region
    try:
        client = Client(
            vertexai=True,
            project=project_id,
            location=effective_location,
            credentials=credentials,
            http_options=HttpOptions(api_version="v1"),
        )
    except Exception as exc:
        log.exception(
            "vertex_client_build_failed",
            project_id=project_id,
            location=effective_location,
        )
        raise UpstreamUnavailable(
            f"Vertex AI client build failed: {type(exc).__name__}",
        ) from exc

    log.info(
        "vertex_client_initialised",
        project_id=project_id,
        location=effective_location,
        auth="workload-identity-federation" if using_wif else "application-default",
    )
    return client


__all__ = ["get_vertex_client"]
