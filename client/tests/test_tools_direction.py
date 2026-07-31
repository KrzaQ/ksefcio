"""The MCP tools must never mix payables and receivables into one number.

unpaid_summary reads as "money we owe". Once invoices we issued are synced, an
unfiltered sum would quietly add money owed *to* us to that figure — the numbers
would still look plausible, which is what makes it worth a test.
"""

import base64
import json

import pytest

from ksefcio_client import tools
from ksefcio_client.invoice import ROLE_BUYER, ROLE_SELLER

OUR_NIP = "9910439312"
THEIR_NIP = "9938949317"


class FakeAgent:
    async def decrypt(self, blob: bytes) -> bytes:
        return blob  # the fake backend stores plaintext


class FakeBackend:
    def __init__(self, rows):
        self._rows = rows

    async def list_invoices(self, nip: str, include_ignored: bool = True):
        return self._rows


def _row(ksef_ref, seller_nip, *, gross, paid=False, ignored=False, id=1):
    data = {
        "ksef_ref": ksef_ref,
        "invoice_number": f"FV-{ksef_ref}",
        "issue_date": "2026-04-01",
        "seller_nip": seller_nip,
        "net_amount": gross,
        "vat_amount": "0.00",
        "gross_amount": gross,
        "currency": "PLN",
        "invoice_type": "VAT",
    }
    return {
        "id": id,
        "ksef_ref": ksef_ref,
        "paid": paid,
        "ignored": ignored,
        "encrypted_blob": base64.b64encode(json.dumps(data).encode()).decode(),
    }


@pytest.fixture
def state():
    rows = [
        _row("PAY-1", THEIR_NIP, gross="100.00", id=1),
        _row("PAY-2", THEIR_NIP, gross="200.00", id=2),
        _row("REC-1", OUR_NIP, gross="5000.00", id=3),
        _row("REC-2", OUR_NIP, gross="7000.00", id=4),
    ]
    return tools.ShimState(
        agent=FakeAgent(),
        backend=FakeBackend(rows),
        identity=OUR_NIP,
        name="Marek Wisniewski",
        nips=[OUR_NIP],
    )


async def test_unpaid_summary_defaults_to_payables_only(state):
    result = await tools.unpaid_summary(state, OUR_NIP)
    assert result["direction"] == "payable"
    assert result["total_unpaid_count"] == 2
    assert result["total_unpaid_amount"] == "300.00"  # the 12000 of receivables excluded


async def test_unpaid_summary_receivables(state):
    result = await tools.unpaid_summary(state, OUR_NIP, role=ROLE_SELLER)
    assert result["direction"] == "receivable"
    assert result["total_unpaid_count"] == 2
    assert result["total_unpaid_amount"] == "12000.00"


async def test_unpaid_summary_refuses_to_combine(state):
    with pytest.raises(ValueError, match="payables"):
        await tools.unpaid_summary(state, OUR_NIP, role="all")


async def test_list_invoices_defaults_to_payables(state):
    result = await tools.list_invoices(state, OUR_NIP)
    refs = {i["ksef_ref"] for i in result["invoices"]}
    assert refs == {"PAY-1", "PAY-2"}
    assert all(i["role"] == ROLE_BUYER for i in result["invoices"])


async def test_list_invoices_receivables(state):
    result = await tools.list_invoices(state, OUR_NIP, role=ROLE_SELLER)
    assert {i["ksef_ref"] for i in result["invoices"]} == {"REC-1", "REC-2"}


async def test_list_invoices_all_returns_both_tagged(state):
    result = await tools.list_invoices(state, OUR_NIP, role="all")
    assert result["total_matching"] == 4
    by_ref = {i["ksef_ref"]: i["role"] for i in result["invoices"]}
    assert by_ref["PAY-1"] == ROLE_BUYER
    assert by_ref["REC-1"] == ROLE_SELLER


async def test_list_invoices_rejects_unknown_role(state):
    with pytest.raises(ValueError, match="role must be"):
        await tools.list_invoices(state, OUR_NIP, role="nonsense")
