"""Prove a request really came from Alexa.

WHY THIS IS THE FIRST THING THE ENDPOINT DOES. `/v1/alexa` is a public HTTPS
URL with no bearer token — Alexa does not send one. Without verification anyone
who learns the URL can drive a user's television and spend their AI budget by
POSTing JSON. Amazon requires this for certification, and it is the only thing
standing between the endpoint and the open internet.

Every check below is mandatory per Amazon's "Host a custom skill as a web
service" requirements. They are all cheap, and each one closes a different
attack:

  skill id      a request signed for SOMEBODY ELSE'S skill is still validly
                signed. Without this check any Alexa developer could point
                their skill at our URL and act as our users.
  timestamp     a replayed capture is byte-identical and its signature stays
                valid forever. The 150s tolerance is Amazon's.
  cert url      the signature is only as trustworthy as the certificate it is
                checked against; an attacker-hosted cert verifies their own
                payload perfectly. The URL rules are what pin it to Amazon.
  cert validity dates, and the SAN `echo-api.amazon.com`.
  signature     finally, the RSA-SHA1 check over the RAW body.

THE BODY MUST BE THE RAW BYTES. Re-serialising parsed JSON changes whitespace
and key order, and the signature then fails for a request that was perfectly
valid — so the caller reads the body once and passes it here untouched.
"""

from __future__ import annotations

import base64
import posixpath
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509 import DNSName, ExtensionOID, load_pem_x509_certificate

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Our skill. A validly-signed request for a DIFFERENT skill must be refused —
#: it is the difference between "Alexa sent this" and "this is ours".
SKILL_ID = "amzn1.ask.skill.6b1486c5-dfa3-474f-af87-5191ef8bf29b"

#: Amazon's stated tolerance. Anything older is a replay.
MAX_TIMESTAMP_SKEW = timedelta(seconds=150)

#: The SAN every Alexa signing certificate carries.
_ECHO_SAN = "echo-api.amazon.com"

#: Certificates are reused across many requests; fetching one per request would
#: add a round trip to every utterance. Keyed by URL, which is safe because the
#: URL is validated BEFORE it is used as a key.
_cert_cache: dict[str, bytes] = {}


class AlexaVerificationError(Exception):
    """The request did not come from Alexa, or was not for this skill."""


def _check_cert_url(url: str) -> None:
    """Amazon's rules for the signing-certificate URL.

    Without these an attacker supplies their OWN certificate URL, signs their
    own payload with the matching key, and every downstream check passes.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise AlexaVerificationError("cert url is not https")
    if parsed.hostname != "s3.amazonaws.com":
        raise AlexaVerificationError("cert url host is not s3.amazonaws.com")
    # NORMALISE BEFORE COMPARING. `urlparse` does NOT resolve "..", so the raw
    # path "/echo.api/../evil.pem" passes a prefix test while actually fetching
    # "/evil.pem" — an attacker-controlled object in the same bucket. Collapsing
    # the traversal first is what makes the prefix test mean what it reads like.
    # Found by test, not by inspection.
    normalised = posixpath.normpath(parsed.path)
    if not normalised.startswith("/echo.api/"):
        raise AlexaVerificationError("cert url path is not under /echo.api/")
    if parsed.port not in (None, 443):
        raise AlexaVerificationError("cert url port is not 443")


async def _fetch_cert(url: str) -> bytes:
    if url in _cert_cache:
        return _cert_cache[url]
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(url)
    if resp.status_code != 200:
        raise AlexaVerificationError(f"cert fetch failed ({resp.status_code})")
    _cert_cache[url] = resp.content
    return resp.content


def _check_timestamp(body: dict) -> None:
    """Reject a replay.

    A captured request is byte-identical and its signature stays valid forever,
    so the timestamp is the ONLY thing that makes one unusable twice.
    """
    raw = ((body.get("request") or {}).get("timestamp")) or ""
    if not raw:
        raise AlexaVerificationError("request has no timestamp")
    try:
        stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError as exc:
        raise AlexaVerificationError(f"unparseable timestamp: {raw!r}") from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    if abs(datetime.now(UTC) - stamp) > MAX_TIMESTAMP_SKEW:
        raise AlexaVerificationError("timestamp outside tolerance (replay?)")


def _check_skill_id(body: dict) -> None:
    got = (((body.get("session") or {}).get("application") or {}).get("applicationId")) or (
        ((body.get("context") or {}).get("System") or {}).get("application") or {}
    ).get("applicationId")
    if got != SKILL_ID:
        # Logged at WARNING with the value, because a mismatch is either a
        # misconfiguration or somebody else's skill pointed at our endpoint —
        # both worth seeing.
        log.warning("alexa_wrong_skill", got=str(got)[:60])
        raise AlexaVerificationError("request is not for this skill")


def _check_cert(pem: bytes) -> rsa.RSAPublicKey:
    cert = load_pem_x509_certificate(pem)

    now = datetime.now(UTC)
    if not (cert.not_valid_before_utc <= now <= cert.not_valid_after_utc):
        raise AlexaVerificationError("signing certificate is not currently valid")

    try:
        san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME)
        names = san.value.get_values_for_type(DNSName)  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001 - a missing SAN is a failed check
        raise AlexaVerificationError("certificate has no SAN") from exc
    if _ECHO_SAN not in names:
        raise AlexaVerificationError(f"certificate SAN lacks {_ECHO_SAN}")

    key = cert.public_key()
    if not isinstance(key, rsa.RSAPublicKey):
        raise AlexaVerificationError("signing key is not RSA")
    return key


async def verify_alexa_request(
    *, body_bytes: bytes, body: dict, signature_b64: str, cert_url: str
) -> None:
    """Raise `AlexaVerificationError` unless this is a genuine request for us.

    Order matters for cost: the free checks (skill id, timestamp, URL shape)
    run before the ones that fetch a certificate or do RSA maths, so a flood of
    junk is rejected without spending anything.
    """
    _check_skill_id(body)
    _check_timestamp(body)
    _check_cert_url(cert_url)

    pem = await _fetch_cert(cert_url)
    public_key = _check_cert(pem)

    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise AlexaVerificationError("signature is not valid base64") from exc

    try:
        # SHA-1 is Amazon's choice, not ours: the Signature header is defined as
        # RSASSA-PKCS1-v1_5 over SHA-1 and the check must match what they sign.
        public_key.verify(signature, body_bytes, padding.PKCS1v15(), hashes.SHA1())
    except InvalidSignature as exc:
        raise AlexaVerificationError("signature does not match the body") from exc
