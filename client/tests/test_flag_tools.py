"""mark_paid and mark_ignored: preview first, write only with confirmed=true.

A finance session calls these in bulk after matching payments, so the things
worth asserting are that a preview writes nothing, that one bad ref stops the
whole batch before any write, and that corrections follow their invoice as
they do in the web UI.
"""

import base64
import json

import pytest

from ksefcio_client import crypto, tools

OUR_NIP = "9910439312"
BUYER_NIP = "9938949317"


class FakeAgent:
    def __init__(self):
        self.key = b"\x01" * 32

    async def encrypt(self, plaintext: bytes) -> bytes:
        return crypto.encrypt_blob(self.key, plaintext)

    async def decrypt(self, blob: bytes) -> bytes:
        return crypto.decrypt_blob(self.key, blob)


class FakeBackend:
    def __init__(self, agent):
        self.agent = agent
        self.rows: dict[str, dict] = {}
        self.patches: list[tuple[str, str, dict]] = []

    def add(self, ref, data, **flags):
        blob = crypto.encrypt_blob(self.agent.key, json.dumps({"ksef_ref": ref, **data}).encode())
        self.rows[ref] = {
            "id": len(self.rows) + 1, "ksef_ref": ref, "paid": False, "ignored": False,
            "created_at": "", "updated_at": "",
            "encrypted_blob": base64.b64encode(blob).decode(), **flags,
        }

    async def list_invoices(self, nip, include_ignored=True):
        return list(self.rows.values())

    async def patch_invoice_flags(self, nip, ksef_ref, *, paid=None, ignored=None):
        change = {k: v for k, v in (("paid", paid), ("ignored", ignored)) if v is not None}
        self.patches.append((nip, ksef_ref, change))
        self.rows[ksef_ref].update(change)
        return {"ok": True}


def sale(number, gross, **extra):
    return {
        "invoice_number": number, "issue_date": "2026-11-02",
        "seller_nip": OUR_NIP, "seller_name": "Us", "buyer_nip": BUYER_NIP, "buyer_name": "Them",
        "gross_amount": gross, "net_amount": gross, "vat_amount": "0.00", "currency": "PLN",
        **extra,
    }


@pytest.fixture
def state():
    agent = FakeAgent()
    backend = FakeBackend(agent)
    backend.add("FV1", sale("FV 1/2026", "123.00"))
    backend.add("FV2", sale("FV 2/2026", "50.00"), paid=True)
    backend.add("FV3", sale("FV 3/2026", "100.00"))
    backend.add("KF1", sale("KF 1/2026", "-100.00", invoice_type="KOR", corrects_ksef_ref="FV3"))
    return tools.ShimState(agent=agent, backend=backend, identity=OUR_NIP, name="Us", nips=[OUR_NIP])


async def test_preview_writes_nothing(state):
    result = await tools.set_flag(state, OUR_NIP, ["FV1", "FV2"], "paid", True)
    assert result["confirmed"] is False
    assert result["would_change"] == 1
    assert result["already_set"] == 1
    assert [(r["ksef_ref"], r["current"], r["new"]) for r in result["invoices"]] == [
        ("FV1", False, True), ("FV2", True, True),
    ]
    assert state.backend.patches == []


async def test_confirmed_writes_only_what_changes(state):
    result = await tools.set_flag(state, OUR_NIP, ["FV1", "FV2"], "paid", True, confirmed=True)
    assert result["changed"] == 1
    assert state.backend.patches == [(OUR_NIP, "FV1", {"paid": True})]


async def test_an_unknown_ref_stops_the_batch_before_any_write(state):
    with pytest.raises(ValueError, match="NOPE"):
        await tools.set_flag(state, OUR_NIP, ["FV1", "NOPE"], "paid", True, confirmed=True)
    assert state.backend.patches == []


async def test_corrections_follow_their_invoice(state):
    result = await tools.set_flag(state, OUR_NIP, ["FV3"], "ignored", True, confirmed=True)
    assert [p[1] for p in state.backend.patches] == ["FV3", "KF1"]
    kf = next(r for r in result["invoices"] if r["ksef_ref"] == "KF1")
    assert kf["correction_of"] == "FV3"
    # The parent row shows the amount after its corrections.
    assert next(r for r in result["invoices"] if r["ksef_ref"] == "FV3")["gross_amount"] == "0.00"


async def test_a_correction_ref_changes_only_that_correction(state):
    await tools.set_flag(state, OUR_NIP, ["KF1"], "paid", True, confirmed=True)
    assert state.backend.patches == [(OUR_NIP, "KF1", {"paid": True})]


async def test_clearing_a_flag(state):
    await tools.set_flag(state, OUR_NIP, ["FV2"], "paid", False, confirmed=True)
    assert state.backend.patches == [(OUR_NIP, "FV2", {"paid": False})]


async def test_rejects_a_nip_outside_the_identity(state):
    with pytest.raises(ValueError):
        await tools.set_flag(state, "1111111111", ["FV1"], "paid", True)
