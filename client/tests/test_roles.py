"""Invoice direction: payables (we are the buyer) vs receivables (we are the seller).

Before outbound invoicing, every stored invoice was a payable and `paid` meant
"we paid it". Once invoices we issued are synced too, the same column means the
opposite for half the rows. These tests pin the rule that keeps them apart.
"""

import pytest

from ksefcio_client.invoice import (
    ROLE_BUYER,
    ROLE_SELLER,
    DecryptedInvoice,
    derive_role,
    effective_to_summary,
    fold_corrections,
)

OUR_NIP = "9910439312"
THEIR_NIP = "9938949317"


def _inv(ksef_ref: str, *, seller_nip: str | None, paid: bool = False, gross: str = "123.00"):
    data = {
        "ksef_ref": ksef_ref,
        "invoice_number": f"FV-{ksef_ref}",
        "issue_date": "2026-04-01",
        "net_amount": "100.00",
        "vat_amount": "23.00",
        "gross_amount": gross,
        "currency": "PLN",
        "invoice_type": "VAT",
    }
    if seller_nip is not None:
        data["seller_nip"] = seller_nip
    return DecryptedInvoice.from_row(
        OUR_NIP,
        {"ksef_ref": ksef_ref, "id": 1, "paid": paid, "ignored": False},
        data,
    )


def test_invoice_we_issued_is_a_receivable():
    inv = _inv("A", seller_nip=OUR_NIP)
    assert inv.role == ROLE_SELLER
    assert inv.is_receivable


def test_invoice_we_received_is_a_payable():
    inv = _inv("B", seller_nip=THEIR_NIP)
    assert inv.role == ROLE_BUYER
    assert not inv.is_receivable


@pytest.mark.parametrize("seller_nip", [None, "", "   "])
def test_unparseable_seller_defaults_to_payable(seller_nip):
    """The pre-existing corpus has no role. Defaulting the other way would make
    invoices the user still owes money on vanish from the payables list."""
    assert _inv("C", seller_nip=seller_nip).role == ROLE_BUYER


def test_whitespace_around_seller_nip_still_matches():
    assert derive_role({"seller_nip": f"  {OUR_NIP}  "}, OUR_NIP) == ROLE_SELLER


def test_self_invoice_counts_as_issued():
    assert derive_role({"seller_nip": OUR_NIP, "buyer_nip": OUR_NIP}, OUR_NIP) == ROLE_SELLER


def test_role_survives_correction_folding():
    parent = _inv("P", seller_nip=OUR_NIP)
    effective = fold_corrections([parent])
    assert len(effective) == 1
    assert effective[0].parent.role == ROLE_SELLER


def test_summary_exposes_role():
    eff = fold_corrections([_inv("S", seller_nip=THEIR_NIP)])[0]
    assert effective_to_summary(eff)["role"] == ROLE_BUYER
