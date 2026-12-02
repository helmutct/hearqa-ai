"""Proving a request came from Alexa — the endpoint's only door lock.

WHY THIS FILE MATTERS MORE THAN THE REST. `/v1/alexa` is a public HTTPS URL
with no bearer token, because Alexa does not send one. Every check here is what
stops a stranger who learns the URL from driving a user's television and
spending their AI budget by POSTing JSON.

It is also the failure mode that passes every happy-path test: an endpoint that
verifies NOTHING answers correctly all day. So these tests attack it.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography import x509
from cryptography.x509.oid import NameOID

from hearqa_ai.alexa import verify as mod
from hearqa_ai.alexa.verify import (
    SKILL_ID,
    AlexaVerificationError,
    verify_alexa_request,
)

VALID_URL = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"


def _make_cert(key: rsa.RSAPrivateKey, *, san: str = "echo-api.amazon.com",
               not_before_days: int = -1, not_after_days: int = 30) -> bytes:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + timedelta(days=not_before_days))
        .not_valid_after(now + timedelta(days=not_after_days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


def _body(*, skill: str = SKILL_ID, age_s: int = 0) -> tuple[bytes, dict]:
    stamp = (datetime.now(UTC) - timedelta(seconds=age_s)).isoformat().replace("+00:00", "Z")
    payload = {
        "version": "1.0",
        "session": {"application": {"applicationId": skill}},
        "request": {"type": "IntentRequest", "timestamp": stamp},
    }
    return json.dumps(payload).encode(), payload


@pytest.fixture()
def signed(monkeypatch):
    """A genuinely-signed request, and the knobs to corrupt one part of it."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _make(*, skill: str = SKILL_ID, age_s: int = 0, san: str = "echo-api.amazon.com",
              not_after_days: int = 30, tamper: bool = False):
        raw, payload = _body(skill=skill, age_s=age_s)
        signature = key.sign(raw, padding.PKCS1v15(), hashes.SHA1())
        pem = _make_cert(key, san=san, not_after_days=not_after_days)
        mod._cert_cache.clear()
        monkeypatch.setattr(mod, "_fetch_cert", lambda _url: _async(pem))
        if tamper:
            raw = raw.replace(b'"version"', b'"versionX"')
        return raw, payload, base64.b64encode(signature).decode()

    return _make


async def _async(value):
    return value


class TestAGenuineRequestPasses:
    @pytest.mark.asyncio
    async def test_a_correctly_signed_request_is_accepted(self, signed) -> None:
        """The precondition for every attack below: if this fails, a passing
        rejection test proves nothing."""
        raw, body, sig = signed()
        await verify_alexa_request(
            body_bytes=raw, body=body, signature_b64=sig, cert_url=VALID_URL
        )


class TestTheAttacksItMustRefuse:
    @pytest.mark.asyncio
    async def test_ANOTHER_SKILLS_request_is_refused(self, signed) -> None:
        """The subtlest one. A request signed for someone else's skill is
        VALIDLY SIGNED — every cryptographic check passes. Without this any
        Alexa developer could point their skill at our URL and act as our users.
        """
        raw, body, sig = signed(skill="amzn1.ask.skill.somebody-else")
        with pytest.raises(AlexaVerificationError, match="not for this skill"):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64=sig, cert_url=VALID_URL
            )

    @pytest.mark.asyncio
    async def test_a_REPLAYED_request_is_refused(self, signed) -> None:
        """A captured request is byte-identical and its signature stays valid
        forever. The timestamp is the only thing that makes one unusable twice.
        """
        raw, body, sig = signed(age_s=600)
        with pytest.raises(AlexaVerificationError, match="timestamp"):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64=sig, cert_url=VALID_URL
            )

    @pytest.mark.asyncio
    async def test_a_TAMPERED_body_is_refused(self, signed) -> None:
        raw, body, sig = signed(tamper=True)
        with pytest.raises(AlexaVerificationError, match="signature"):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64=sig, cert_url=VALID_URL
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://s3.amazonaws.com/echo.api/cert.pem",        # not https
            "https://evil.example.com/echo.api/cert.pem",       # wrong host
            "https://s3.amazonaws.com/evil/cert.pem",           # wrong path
            "https://s3.amazonaws.com/echo.api/../evil.pem",    # traversal
            "",                                                  # missing
        ],
    )
    async def test_AN_ATTACKER_SUPPLIED_CERT_URL_is_refused(self, signed, bad_url) -> None:
        """Without these rules an attacker hosts their OWN certificate, signs
        their own payload with the matching key, and every later check passes.
        """
        raw, body, sig = signed()
        with pytest.raises(AlexaVerificationError, match="cert url"):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64=sig, cert_url=bad_url
            )

    @pytest.mark.asyncio
    async def test_an_EXPIRED_certificate_is_refused(self, signed) -> None:
        raw, body, sig = signed(not_after_days=-1)
        with pytest.raises(AlexaVerificationError, match="not currently valid"):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64=sig, cert_url=VALID_URL
            )

    @pytest.mark.asyncio
    async def test_a_certificate_WITHOUT_the_echo_SAN_is_refused(self, signed) -> None:
        """Any valid S3-hosted cert would otherwise do — the SAN is what makes
        it an ALEXA signing certificate rather than merely a real one."""
        raw, body, sig = signed(san="not-alexa.example.com")
        with pytest.raises(AlexaVerificationError, match="SAN"):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64=sig, cert_url=VALID_URL
            )

    @pytest.mark.asyncio
    async def test_junk_in_the_signature_header_is_refused(self, signed) -> None:
        raw, body, _ = signed()
        with pytest.raises(AlexaVerificationError):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64="not base64!!", cert_url=VALID_URL
            )


class TestItRejectsCheaplyBeforeSpending:
    @pytest.mark.asyncio
    async def test_the_wrong_skill_never_fetches_a_certificate(self, monkeypatch) -> None:
        """Order matters for cost: a flood of junk must be refused without a
        network round trip or RSA maths."""
        fetched: list[str] = []
        monkeypatch.setattr(
            mod, "_fetch_cert",
            lambda url: fetched.append(url) or _async(b""),  # type: ignore[func-returns-value]
        )
        raw, body = _body(skill="amzn1.ask.skill.other")
        with pytest.raises(AlexaVerificationError):
            await verify_alexa_request(
                body_bytes=raw, body=body, signature_b64="x", cert_url=VALID_URL
            )
        assert fetched == [], "a wrong-skill request must not cost a cert fetch"
