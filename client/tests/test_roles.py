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


# --- Party addresses from the embedded XML ---
#
# The frontend parser did not extract these until 0.6.1, so every invoice synced
# before then carries names and NIPs but no address. Re-reading the blob gets
# them for the whole existing corpus with no re-sync and no KSeF request — which
# matters because a PDF stitched from a local contact record silently stops
# matching the document the moment that record is edited.

ADDRESSED_XML = """<?xml version="1.0"?>
<Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
  <Podmiot1>
    <DaneIdentyfikacyjne><NIP>9910439312</NIP><Nazwa>Sprzedawca</Nazwa></DaneIdentyfikacyjne>
    <Adres><KodKraju>PL</KodKraju><AdresL1>ul. Sosnowa 14/3</AdresL1><AdresL2>30-215 Krakow</AdresL2></Adres>
  </Podmiot1>
  <Podmiot2>
    <DaneIdentyfikacyjne><NIP>9938949317</NIP><Nazwa>Nabywca</Nazwa></DaneIdentyfikacyjne>
    <Adres><KodKraju>PL</KodKraju><AdresL1>ul. Lipowa 8</AdresL1><AdresL2>61-108 Poznan</AdresL2></Adres>
    <AdresKoresp><KodKraju>PL</KodKraju><AdresL1>skrytka 5</AdresL1></AdresKoresp>
  </Podmiot2>
  <Fa><RodzajFaktury>VAT</RodzajFaktury></Fa>
</Faktura>"""


def test_addresses_are_backfilled_from_the_blob():
    from ksefcio_client.invoice import enrich_from_xml
    data = {"xml": ADDRESSED_XML}
    enrich_from_xml(data)
    assert data["seller_address_line1"] == "ul. Sosnowa 14/3"
    assert data["seller_address_line2"] == "30-215 Krakow"
    assert data["seller_country"] == "PL"
    assert data["buyer_address_line1"] == "ul. Lipowa 8"
    assert data["buyer_address_line2"] == "61-108 Poznan"


def test_the_registered_address_wins_over_a_correspondence_one():
    """A party may carry both; the invoice was issued to the registered one."""
    from ksefcio_client.invoice import enrich_from_xml
    data = {"xml": ADDRESSED_XML}
    enrich_from_xml(data)
    assert data["buyer_address_line1"] == "ul. Lipowa 8"


def test_a_value_already_present_is_not_overwritten():
    """enrich_from_xml fills gaps; once the parser sets these, it defers."""
    from ksefcio_client.invoice import enrich_from_xml
    data = {"xml": ADDRESSED_XML, "buyer_address_line1": "z parsera"}
    enrich_from_xml(data)
    assert data["buyer_address_line1"] == "z parsera"


def test_a_party_without_an_address_stays_absent():
    from ksefcio_client.invoice import enrich_from_xml
    xml = ADDRESSED_XML.replace(
        "<Adres><KodKraju>PL</KodKraju><AdresL1>ul. Lipowa 8</AdresL1><AdresL2>61-108 Poznan</AdresL2></Adres>", "")
    data = {"xml": xml}
    enrich_from_xml(data)
    # Not inherited from the seller, which a document-wide search would do.
    assert "buyer_address_line1" not in data
    assert data["seller_address_line1"] == "ul. Sosnowa 14/3"


def test_summary_carries_the_addresses():
    from ksefcio_client.invoice import enrich_from_xml
    data = {"xml": ADDRESSED_XML, "seller_nip": THEIR_NIP, "invoice_type": "VAT"}
    enrich_from_xml(data)
    inv = DecryptedInvoice.from_row(
        OUR_NIP, {"ksef_ref": "R", "id": 1, "paid": False, "ignored": False}, data)
    summary = effective_to_summary(fold_corrections([inv])[0])
    assert summary["buyer_address_line1"] == "ul. Lipowa 8"
    assert summary["seller_address_line2"] == "30-215 Krakow"
