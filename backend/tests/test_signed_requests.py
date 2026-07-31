"""End-to-end checks on the signed-request scheme, through a real ASGI stack.

The property that matters: a signature authenticates one exact request. Changing
the method, the path, the query string, the timestamp, or the body must all
invalidate it.
"""

import base64
import datetime
import hashlib
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from ksefcio import auth
from ksefcio.db import get_db


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    async def _noop_upsert(*args, **kwargs):
        return None

    monkeypatch.setattr(auth, "upsert_user", _noop_upsert)
    monkeypatch.setattr(auth, "DEV_MODE", True)  # self-signed test cert


@pytest.fixture
def signer():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Marek Wisniewski"),
            x509.NameAttribute(NameOID.SERIAL_NUMBER, "TINPL-9910439312"),
        ]
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    cert_b64 = base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()

    def headers(method, path, body=b"", *, ts=None, sign_as=None):
        """sign_as overrides what gets signed, to forge a mismatch."""
        ts = ts or int(time.time())
        m, p, b = sign_as or (method, path, body)
        message = f"{m}\n{p}\n{ts}\n{hashlib.sha256(b).hexdigest()}".encode()
        sig = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
        return {
            "X-Cert": cert_b64,
            "X-Timestamp": str(ts),
            "X-Signature": base64.b64encode(sig).decode(),
            "Content-Type": "application/json",
        }

    return headers


@pytest.fixture
def client():
    app = FastAPI()

    @app.post("/api/echo")
    async def echo(payload: dict, user=Depends(auth.get_authenticated_user)):
        return {"identity": user.identity, "payload": payload}

    @app.get("/api/echo")
    async def echo_get(user=Depends(auth.get_authenticated_user)):
        return {"identity": user.identity}

    app.dependency_overrides[get_db] = lambda: None
    return TestClient(app)


def test_accepts_correctly_signed_body(client, signer):
    body = b'{"amount":"10.00"}'
    r = client.post("/api/echo", content=body, headers=signer("POST", "/api/echo", body))
    assert r.status_code == 200
    assert r.json() == {"identity": "9910439312", "payload": {"amount": "10.00"}}


def test_rejects_tampered_body(client, signer):
    """The signature is captured for one payload and replayed with another."""
    honest = b'{"amount":"10.00"}'
    tampered = b'{"amount":"99999.00"}'
    headers = signer("POST", "/api/echo", honest)
    r = client.post("/api/echo", content=tampered, headers=headers)
    assert r.status_code == 401


def test_rejects_body_when_none_was_signed(client, signer):
    """A signature made for an empty body must not authenticate a payload."""
    headers = signer("POST", "/api/echo", b"", sign_as=("POST", "/api/echo", b""))
    r = client.post("/api/echo", content=b'{"amount":"1.00"}', headers=headers)
    assert r.status_code == 401


def test_rejects_path_mismatch(client, signer):
    body = b'{"a":1}'
    headers = signer("POST", "/api/echo", body, sign_as=("POST", "/api/other", body))
    assert client.post("/api/echo", content=body, headers=headers).status_code == 401


def test_rejects_method_mismatch(client, signer):
    headers = signer("GET", "/api/echo", sign_as=("POST", "/api/echo", b""))
    assert client.get("/api/echo", headers=headers).status_code == 401


def test_rejects_query_string_tampering(client, signer):
    """Query is part of the signed path, so it cannot be swapped."""
    headers = signer("GET", "/api/echo?limit=1", sign_as=("GET", "/api/echo?limit=1", b""))
    assert client.get("/api/echo?limit=999", headers=headers).status_code == 401


def test_rejects_stale_timestamp(client, signer):
    stale = int(time.time()) - (auth.TIMESTAMP_TOLERANCE + 60)
    assert client.get("/api/echo", headers=signer("GET", "/api/echo", ts=stale)).status_code == 401


def test_get_with_empty_body_still_works(client, signer):
    r = client.get("/api/echo", headers=signer("GET", "/api/echo"))
    assert r.status_code == 200


def test_missing_headers_rejected(client):
    assert client.get("/api/echo").status_code == 401
