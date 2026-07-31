"""Certificate verification, and the dev-mode escape hatch that relaxes it.

Dev mode disables chain verification so self-signed certs can be used against
KSeF's test environment. That makes the guardrail — refusing to start when dev
mode is pointed at production — a safety mechanism rather than a convenience,
so it is tested as one.
"""

import datetime

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import HTTPException

from ksefcio import auth

OID_ORG_IDENTIFIER = x509.ObjectIdentifier("2.5.4.97")


def _self_signed(subject: x509.Name, *, days_valid: int = 730, expired: bool = False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    if expired:
        not_before, not_after = now - datetime.timedelta(days=800), now - datetime.timedelta(days=1)
    else:
        not_before, not_after = now - datetime.timedelta(days=1), now + datetime.timedelta(days=days_valid)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .sign(key, hashes.SHA256())
    )


@pytest.fixture
def jdg_cert():
    """Natural person: NIP lives in serialNumber as TINPL-…"""
    return _self_signed(
        x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
                x509.NameAttribute(NameOID.COMMON_NAME, "Marek Wisniewski"),
                x509.NameAttribute(NameOID.SERIAL_NUMBER, "TINPL-9910439312"),
            ]
        )
    )


@pytest.fixture
def spzoo_cert():
    """Organization: NIP lives in organizationIdentifier as VATPL-…"""
    return _self_signed(
        x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Kalina Systems sp. z o.o."),
                x509.NameAttribute(OID_ORG_IDENTIFIER, "VATPL-9929215478"),
            ]
        )
    )


@pytest.fixture
def dev_mode(monkeypatch):
    monkeypatch.setattr(auth, "DEV_MODE", True)


@pytest.fixture
def prod_mode(monkeypatch):
    monkeypatch.setattr(auth, "DEV_MODE", False)


# --- Identity extraction ---


def test_extracts_nip_from_natural_person_cert(jdg_cert):
    assert auth.extract_user_id(jdg_cert) == "9910439312"
    assert auth.extract_name(jdg_cert) == "Marek Wisniewski"


def test_extracts_nip_from_organization_cert(spzoo_cert):
    assert auth.extract_user_id(spzoo_cert) == "9929215478"
    assert auth.extract_name(spzoo_cert) == "Kalina Systems sp. z o.o."


def test_rejects_cert_without_identity():
    cert = _self_signed(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Nobody")]))
    with pytest.raises(HTTPException) as exc:
        auth.extract_user_id(cert)
    assert exc.value.status_code == 400


# --- Chain verification ---


def test_production_mode_rejects_self_signed(prod_mode, jdg_cert):
    with pytest.raises(HTTPException) as exc:
        auth.verify_cert_chain(jdg_cert)
    assert exc.value.status_code == 400
    assert "chain verification failed" in exc.value.detail


def test_dev_mode_accepts_self_signed(dev_mode, jdg_cert):
    auth.verify_cert_chain(jdg_cert)  # does not raise


def test_dev_mode_still_rejects_expired_cert(dev_mode):
    cert = _self_signed(
        x509.Name([x509.NameAttribute(NameOID.SERIAL_NUMBER, "TINPL-9910439312")]),
        expired=True,
    )
    with pytest.raises(HTTPException) as exc:
        auth.verify_cert_chain(cert)
    assert "expired" in exc.value.detail


# --- Dev-mode guardrail ---


@pytest.mark.parametrize(
    "url",
    [
        "https://api-test.ksef.mf.gov.pl/v2",
        "https://api-demo.ksef.mf.gov.pl/v2",
        "http://localhost:8000/v2",
    ],
)
def test_guardrail_allows_sandboxes(monkeypatch, dev_mode, url):
    monkeypatch.setenv("KSEF_API_URL", url)
    auth.assert_dev_mode_is_safe()  # does not raise


def test_guardrail_allows_unset_url(monkeypatch, dev_mode):
    """Unset falls through to ksef_proxy's api-test default, which is safe."""
    monkeypatch.delenv("KSEF_API_URL", raising=False)
    auth.assert_dev_mode_is_safe()


@pytest.mark.parametrize(
    "url",
    [
        "https://api.ksef.mf.gov.pl/v2",
        "https://ksef.mf.gov.pl/v2",
        "https://api-test.ksef.mf.gov.pl.evil.example/v2",
    ],
)
def test_guardrail_refuses_non_sandbox(monkeypatch, dev_mode, url):
    monkeypatch.setenv("KSEF_API_URL", url)
    with pytest.raises(RuntimeError, match="must never run against production"):
        auth.assert_dev_mode_is_safe()


def test_guardrail_inert_without_dev_mode(monkeypatch, prod_mode):
    """DEV_MODE is the single authority — a stray env var must not resurrect the
    guardrail (nor, elsewhere, the chain bypass) after import."""
    monkeypatch.setenv("KSEFCIO_DEV", "1")
    monkeypatch.setenv("KSEF_API_URL", "https://api.ksef.mf.gov.pl/v2")
    auth.assert_dev_mode_is_safe()  # production is the whole point
