"""create_invoice: generate, number, and store as a draft.

The number is derived from what already exists rather than a counter, so the
interesting cases are the ones where "what exists" is easy to under-count —
pending drafts, invoices we received rather than issued — since each of those
would hand out a number KSeF later rejects.
"""

import base64
import json

import pytest

from ksefcio_client import crypto, tools

OUR_NIP = "9910439312"
THEIR_NIP = "9938949317"

SELLER = {
    "nip": OUR_NIP,
    "name": "Marek Wisniewski - Uslugi Informatyczne",
    "address_line1": "ul. Sosnowa 14/3",
    "address_line2": "30-215 Krakow",
}
BUYER = {
    "nip": THEIR_NIP,
    "name": "Borowik Trading sp. z o.o.",
    "address_line1": "ul. Lipowa 8",
    "address_line2": "61-108 Poznan",
}
LINES = [{"name": "Uslugi programistyczne", "quantity": 40, "unit_price_net": "100.00",
          "unit": "godz."}]


class FakeAgent:
    def __init__(self):
        self.key = b"\x02" * 32

    async def encrypt(self, plaintext: bytes) -> bytes:
        return crypto.encrypt_blob(self.key, plaintext)

    async def decrypt(self, blob: bytes) -> bytes:
        return crypto.decrypt_blob(self.key, blob)


class FakeBackend:
    def __init__(self, invoices=None):
        self.invoices = invoices or []
        self.drafts: dict[str, bytes] = {}

    async def list_invoices(self, nip, include_ignored=True):
        return self.invoices

    async def put_draft(self, nip, draft_id, blob):
        self.drafts[draft_id] = blob
        return {"draft_id": draft_id, "created_at": "2026-08-30 10:00:00"}

    async def list_drafts(self, nip):
        return [
            {"draft_id": k, "encrypted_blob": base64.b64encode(v).decode(),
             "created_at": "2026-08-30 10:00:00"}
            for k, v in self.drafts.items()
        ]

    async def delete_draft(self, nip, draft_id):
        self.drafts.pop(draft_id, None)
        return {"ok": True}


def issued_invoice(number, agent_key, *, seller_nip=OUR_NIP, id=1):
    """A row as the backend would return it: encrypted, ours-as-seller."""
    data = {
        "ksef_ref": f"REF-{number}",
        "invoice_number": number,
        "issue_date": "2026-08-01",
        "seller_nip": seller_nip,
        "net_amount": "100.00", "vat_amount": "23.00", "gross_amount": "123.00",
        "currency": "PLN", "invoice_type": "VAT",
    }
    return {
        "id": id, "ksef_ref": f"REF-{number}", "paid": False, "ignored": False,
        "encrypted_blob": base64.b64encode(
            crypto.encrypt_blob(agent_key, json.dumps(data).encode())).decode(),
    }


@pytest.fixture
def agent():
    return FakeAgent()


def make_state(agent, invoices=None):
    return tools.ShimState(
        agent=agent, backend=FakeBackend(invoices), identity=OUR_NIP,
        name="Marek Wisniewski", nips=[OUR_NIP],
    )


async def stored_xml(state) -> str:
    blob = next(iter(state.backend.drafts.values()))
    return json.loads(await state.agent.decrypt(blob))["xml"]


async def test_creates_a_valid_draft(agent):
    state = make_state(agent)
    result = await tools.create_invoice(
        state, OUR_NIP, BUYER, LINES, seller=SELLER, number="FV 1/2026")

    assert result["invoice_number"] == "FV 1/2026"
    assert result["status"] == "awaiting review"
    xml = await stored_xml(state)
    assert "<P_2>FV 1/2026</P_2>" in xml
    # Stored as a real FA(3) document, not a sketch.
    from ksefcio_client.fa3 import validate_xml
    assert validate_xml(xml) == []


async def test_derives_the_next_number_from_issued_invoices(agent):
    state = make_state(agent, [issued_invoice("FV 7/2026", agent.key)])
    result = await tools.create_invoice(
        state, OUR_NIP, BUYER, LINES, seller=SELLER,
        number_template="FV {n}/{yyyy}", issue_date="2026-08-30")
    assert result["invoice_number"] == "FV 8/2026"


async def test_pending_drafts_hold_their_number(agent):
    """Two drafts in a row must not be handed the same number: the first is not
    in KSeF yet, so only the draft itself records that the number is taken."""
    state = make_state(agent)
    first = await tools.create_invoice(
        state, OUR_NIP, BUYER, LINES, seller=SELLER,
        number_template="FV {n}/{yyyy}", issue_date="2026-08-30")
    second = await tools.create_invoice(
        state, OUR_NIP, BUYER, LINES, seller=SELLER,
        number_template="FV {n}/{yyyy}", issue_date="2026-08-30")
    assert first["invoice_number"] == "FV 1/2026"
    assert second["invoice_number"] == "FV 2/2026"


async def test_received_invoices_do_not_advance_our_numbering(agent):
    """A supplier's FV 99/2026 is not ours and must not push our series."""
    state = make_state(agent, [issued_invoice("FV 99/2026", agent.key, seller_nip=THEIR_NIP)])
    result = await tools.create_invoice(
        state, OUR_NIP, BUYER, LINES, seller=SELLER,
        number_template="FV {n}/{yyyy}", issue_date="2026-08-30")
    assert result["invoice_number"] == "FV 1/2026"


async def test_rejects_an_explicit_number_already_used(agent):
    state = make_state(agent, [issued_invoice("FV 5/2026", agent.key)])
    with pytest.raises(ValueError, match="already used"):
        await tools.create_invoice(
            state, OUR_NIP, BUYER, LINES, seller=SELLER, number="FV 5/2026")


async def test_requires_a_number_or_a_template(agent):
    with pytest.raises(ValueError, match="number or number_template"):
        await tools.create_invoice(make_state(agent), OUR_NIP, BUYER, LINES, seller=SELLER)


async def test_reports_a_total_that_differs_from_the_lines(agent):
    state = make_state(agent)
    result = await tools.create_invoice(
        state, OUR_NIP, BUYER, LINES, seller=SELLER, number="FV 1/2026",
        total_due="5000.00")
    assert result["line_total"] == "4920.00"
    assert result["total_due"] == "5000.00"
    assert result["total_differs_from_lines_by"] == "80.00"
    assert "check_this" in result


async def test_matching_total_is_not_flagged(agent):
    state = make_state(agent)
    result = await tools.create_invoice(
        state, OUR_NIP, BUYER, LINES, seller=SELLER, number="FV 1/2026",
        total_due="4920.00")
    assert "total_differs_from_lines_by" not in result


async def test_schema_errors_surface_as_a_clear_message(agent):
    with pytest.raises(ValueError, match="NIP"):
        await tools.create_invoice(
            make_state(agent), OUR_NIP, {**BUYER, "nip": "123"}, LINES, seller=SELLER,
            number="FV 1/2026")


async def test_reports_series_in_use(agent):
    state = make_state(agent, [
        issued_invoice("FV 8/2026", agent.key, id=1),
        issued_invoice("PZ 2/2026", agent.key, id=2),
    ])
    result = await tools.list_invoice_series(state, OUR_NIP)
    assert {s["pattern"] for s in result["series"]} == {"FV #/#", "PZ #/#"}


async def test_next_invoice_number_tool(agent):
    state = make_state(agent, [issued_invoice("FV 3/2026", agent.key)])
    result = await tools.next_invoice_number(state, OUR_NIP, "FV {n}/{yyyy}", 2026)
    assert result["next_number"] == "FV 4/2026"
