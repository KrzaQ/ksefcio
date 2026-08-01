"""Draft storage: opaque blobs, scoped per identity, with existence as the state.

The interesting properties are the boundaries — one identity must never see or
delete another's drafts, and deleting something that is not there must not report
success, because "accepted" and "already gone" would otherwise look identical.
"""

import base64
import datetime
import hashlib
import time

import pytest
import pytest_asyncio
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from ksefcio import auth, db as dbmod

NIP_A = "9910439312"
NIP_B = "9929215478"


def _identity(nip):
    """A cert + a header factory that signs for it."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.SERIAL_NUMBER, f"TINPL-{nip}")])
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

    def headers(method, path, body=b""):
        ts = int(time.time())
        message = f"{method}\n{path}\n{ts}\n{hashlib.sha256(body).hexdigest()}".encode()
        sig = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
        return {
            "X-Cert": cert_b64,
            "X-Timestamp": str(ts),
            "X-Signature": base64.b64encode(sig).decode(),
            "Content-Type": "application/json",
        }

    return headers


@pytest_asyncio.fixture(autouse=True)
async def _temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(dbmod, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(auth, "DEV_MODE", True)
    await dbmod.init_db()


@pytest.fixture
def client():
    from ksefcio.main import app

    return TestClient(app)


@pytest.fixture
def alice():
    return _identity(NIP_A)


@pytest.fixture
def bob():
    return _identity(NIP_B)


def _put(client, who, nip, draft_id, blob=b"opaque-bytes"):
    body = f'{{"encrypted_blob":"{base64.b64encode(blob).decode()}"}}'.encode()
    path = f"/api/drafts/{nip}/{draft_id}"
    return client.put(path, content=body, headers=who("PUT", path, body))


def _list(client, who, nip):
    path = f"/api/drafts/{nip}"
    return client.get(path, headers=who("GET", path))


def _delete(client, who, nip, draft_id):
    path = f"/api/drafts/{nip}/{draft_id}"
    return client.delete(path, headers=who("DELETE", path))


def test_draft_round_trips_unchanged(client, alice):
    blob = bytes(range(256))  # every byte value, to catch encoding damage
    assert _put(client, alice, NIP_A, "draft-1", blob).status_code == 200

    rows = _list(client, alice, NIP_A).json()
    assert len(rows) == 1
    assert rows[0]["draft_id"] == "draft-1"
    assert base64.b64decode(rows[0]["encrypted_blob"]) == blob


def test_put_is_idempotent_and_replaces(client, alice):
    _put(client, alice, NIP_A, "draft-1", b"first")
    _put(client, alice, NIP_A, "draft-1", b"second")
    rows = _list(client, alice, NIP_A).json()
    assert len(rows) == 1
    assert base64.b64decode(rows[0]["encrypted_blob"]) == b"second"


def test_delete_removes_the_draft(client, alice):
    _put(client, alice, NIP_A, "draft-1")
    assert _delete(client, alice, NIP_A, "draft-1").status_code == 200
    assert _list(client, alice, NIP_A).json() == []


def test_deleting_a_missing_draft_is_a_404(client, alice):
    """Reporting success would make "rejected" and "never existed" identical."""
    assert _delete(client, alice, NIP_A, "nope").status_code == 404


def test_drafts_are_scoped_per_identity(client, alice, bob):
    _put(client, alice, NIP_A, "draft-1", b"alice's")
    # Bob asks for the same NIP and draft id.
    assert _list(client, bob, NIP_A).json() == []
    assert _delete(client, bob, NIP_A, "draft-1").status_code == 404
    # Alice's draft is untouched.
    assert len(_list(client, alice, NIP_A).json()) == 1


def test_drafts_are_scoped_per_nip(client, alice):
    _put(client, alice, NIP_A, "draft-1")
    assert _list(client, alice, NIP_B).json() == []


def test_unauthenticated_access_is_rejected(client):
    assert client.get(f"/api/drafts/{NIP_A}").status_code == 401
    assert client.delete(f"/api/drafts/{NIP_A}/x").status_code == 401


@pytest.mark.parametrize("bad", ["../etc", "a/b", "with space", "", "x" * 129])
def test_rejects_malformed_draft_ids(client, alice, bad):
    r = _put(client, alice, NIP_A, bad)
    assert r.status_code in (400, 404, 405), f"{bad!r} was accepted"


def test_nip_with_only_drafts_still_appears_in_users_me(client, alice):
    """A first outbound invoice for a new NIP would otherwise be invisible until
    something had been received under that NIP."""
    _put(client, alice, NIP_A, "draft-1")
    path = "/api/users/me"
    me = client.get(path, headers=alice("GET", path)).json()
    assert NIP_A in me["nips"]
