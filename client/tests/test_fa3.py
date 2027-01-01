"""FA(3) generation.

Every test that builds an invoice validates it against the vendored XSD, because
that is the check KSeF applies and the one that is slow and awkward to discover
remotely. The specific structures asserted here — Adnotacje's eight children,
JST/GV on the buyer, the per-rate total pairs — are all things a plausible-looking
generator gets wrong and only finds out when an invoice is rejected.
"""

from datetime import date
from decimal import Decimal

import pytest
from lxml import etree

from ksefcio_client.fa3 import (
    NS,
    Address,
    Fa3Error,
    Invoice,
    LineItem,
    Party,
    VatExemption,
    build_invoice_xml,
    valid_nip,
    validate_xml,
)

RESIDENTIAL_RENT = VatExemption("art. 43 ust. 1 pkt 36 ustawy o VAT")

SELLER = Party("9910439312", "Marek Wisniewski - Uslugi Informatyczne",
               Address("ul. Sosnowa 14/3", "30-215 Krakow"))
BUYER = Party("9938949317", "Borowik Trading sp. z o.o.",
              Address("ul. Lipowa 8", "61-108 Poznan"))


def make(**overrides) -> Invoice:
    base = dict(
        number="FV 1/2026",
        issue_date=date(2026, 8, 30),
        seller=SELLER,
        buyer=BUYER,
        lines=[LineItem("Uslugi programistyczne", 40, "100.00", unit="godz.")],
        due_date=date(2026, 9, 13),
        bank_account="61109010140000071219812874",
    )
    base.update(overrides)
    return Invoice(**base)


def parse(xml: str) -> etree._Element:
    return etree.fromstring(xml.encode())


def text(root: etree._Element, path: str) -> str | None:
    el = root.find(path, namespaces={"f": NS})
    return el.text if el is not None else None


# --- Schema conformance ---


def test_minimal_invoice_validates():
    assert validate_xml(build_invoice_xml(make())) == []


def test_every_supported_vat_rate_validates():
    inv = make(lines=[
        LineItem("basic", 1, "100.00", vat_rate="23"),
        LineItem("reduced 8", 1, "100.00", vat_rate="8"),
        LineItem("reduced 5", 1, "100.00", vat_rate="5"),
        LineItem("zero domestic", 1, "100.00", vat_rate="0 KR"),
        LineItem("exempt", 1, "100.00", vat_rate="zw"),
        LineItem("reverse charge", 1, "100.00", vat_rate="oo"),
    ], exemption=RESIDENTIAL_RENT)
    assert validate_xml(build_invoice_xml(inv)) == []


def test_invoice_without_payment_block_validates():
    assert validate_xml(build_invoice_xml(
        make(due_date=None, bank_account=None, payment_method=None))) == []


def test_optional_fields_validate():
    inv = make(sale_date=date(2026, 8, 29), place_of_issue="Krakow",
               buyer_reference="BOROWIK-01", currency="PLN")
    assert validate_xml(build_invoice_xml(inv)) == []


# --- Structure the schema requires but a naive generator would omit ---


def test_buyer_carries_jst_and_gv():
    """Required outright, though the validator phrases them as "one of"."""
    root = parse(build_invoice_xml(make()))
    assert text(root, "f:Podmiot2/f:JST") == "2"
    assert text(root, "f:Podmiot2/f:GV") == "2"


def test_adnotacje_has_all_eight_children_in_order():
    root = parse(build_invoice_xml(make()))
    ann = root.find("f:Fa/f:Adnotacje", namespaces={"f": NS})
    assert [etree.QName(c).localname for c in ann] == [
        "P_16", "P_17", "P_18", "P_18A",
        "Zwolnienie", "NoweSrodkiTransportu", "P_23", "PMarzy",
    ]


def test_not_applicable_annotations_are_elements_not_values():
    """Zwolnienie et al. carry a nested "N" element rather than a 1|2 flag."""
    root = parse(build_invoice_xml(make()))
    assert text(root, "f:Fa/f:Adnotacje/f:Zwolnienie/f:P_19N") == "1"
    assert text(root, "f:Fa/f:Adnotacje/f:NoweSrodkiTransportu/f:P_22N") == "1"
    assert text(root, "f:Fa/f:Adnotacje/f:PMarzy/f:P_PMarzyN") == "1"


def test_fa3_puts_issue_date_in_p1_and_number_in_p2():
    """FA(2) has these the other way round; getting it wrong is silent."""
    root = parse(build_invoice_xml(make()))
    assert text(root, "f:Fa/f:P_1") == "2026-08-30"
    assert text(root, "f:Fa/f:P_2") == "FV 1/2026"


# --- Totals ---


def test_totals_bucket_by_rate():
    inv = make(lines=[
        LineItem("a", 1, "100.00", vat_rate="23"),
        LineItem("b", 1, "50.00", vat_rate="23"),
        LineItem("c", 1, "200.00", vat_rate="8"),
    ])
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_1") == "150.00"
    assert text(root, "f:Fa/f:P_14_1") == "34.50"
    assert text(root, "f:Fa/f:P_13_2") == "200.00"
    assert text(root, "f:Fa/f:P_14_2") == "16.00"
    assert text(root, "f:Fa/f:P_15") == "400.50"


def test_zero_rated_lines_carry_no_vat_element():
    inv = make(lines=[LineItem("export", 1, "100.00", vat_rate="0 EX")])
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_6_3") == "100.00"
    assert text(root, "f:Fa/f:P_15") == "100.00"


def test_line_net_defaults_to_quantity_times_price():
    inv = make(lines=[LineItem("x", "2.5", "40.00")])
    assert inv.line_total() == Decimal("123.00")  # 100 net + 23 VAT


def test_explicit_net_amount_overrides_the_product():
    inv = make(lines=[LineItem("discounted", 10, "100.00", net_amount="900.00")])
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_1") == "900.00"


def test_total_due_override_is_reported_not_silently_applied():
    """P_15 may legitimately differ, carrying a prior balance — but the caller is
    told, because nothing here can tell a deliberate difference from a slip."""
    inv = make(total_due="5000.00")
    assert inv.line_total() == Decimal("4920.00")
    assert inv.resolved_total() == Decimal("5000.00")
    assert inv.total_mismatch() == Decimal("80.00")
    assert text(parse(build_invoice_xml(inv)), "f:Fa/f:P_15") == "5000.00"


def test_matching_total_reports_no_mismatch():
    assert make(total_due="4920.00").total_mismatch() is None


def test_rounding_is_half_up_per_line():
    inv = make(lines=[LineItem("odd", 3, "33.335", vat_rate="23")])
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_1") == "100.01"
    assert text(root, "f:Fa/f:P_14_1") == "23.00"


# --- Input validation ---


@pytest.mark.parametrize("bad_nip", ["123", "12345678901", "abcdefghij", ""])
def test_rejects_malformed_nip(bad_nip):
    with pytest.raises(Fa3Error, match="NIP"):
        build_invoice_xml(make(buyer=Party(bad_nip, "X", Address("a"))))


def test_rejects_nip_that_fails_its_checksum():
    """KSeF verifies the checksum in production only, so a typo passes every
    test against api-test and fails on the one invoice that counts."""
    transposed = "9938949371"  # 9938949317 with the last two digits swapped
    assert not valid_nip(transposed)
    with pytest.raises(Fa3Error, match="checksum"):
        build_invoice_xml(make(buyer=Party(transposed, "X", Address("a"))))


def test_accepts_valid_nips():
    for nip in ("9910439312", "9938949317", "9941452058", "9929215478"):
        assert valid_nip(nip), nip


def test_rejects_unknown_vat_rate():
    with pytest.raises(Fa3Error, match="VAT rate"):
        build_invoice_xml(make(lines=[LineItem("x", 1, "10.00", vat_rate="23%")]))


def test_rejects_invoice_with_no_lines():
    with pytest.raises(Fa3Error, match="at least one line"):
        build_invoice_xml(make(lines=[]))


def test_rejects_empty_invoice_number():
    with pytest.raises(Fa3Error, match="number"):
        build_invoice_xml(make(number="  "))


def test_rejects_due_date_before_issue_date():
    with pytest.raises(Fa3Error, match="due_date"):
        build_invoice_xml(make(issue_date=date(2026, 8, 30), due_date=date(2026, 8, 1)))


def test_rejects_unknown_payment_method():
    with pytest.raises(Fa3Error, match="payment_method"):
        build_invoice_xml(make(payment_method="9"))


def test_rejects_non_numeric_amount():
    with pytest.raises(Fa3Error, match="not a number"):
        build_invoice_xml(make(lines=[LineItem("x", 1, "abc")]))


# --- VAT exemption (art. 106e ust. 1 pkt 19) ---
#
# The schema accepts either branch of Adnotacje/Zwolnienie, so a generator that
# always writes the "no exempt supplies" marker produces a document KSeF takes
# happily and which is nonetheless wrong on an exempt invoice — and wrong in a
# way that only a human reading it would notice.


def exempt_invoice(**overrides) -> Invoice:
    return make(lines=[LineItem("Najem lokalu mieszkalnego", 1, "2500.00", vat_rate="zw")],
                **overrides)


def test_exempt_invoice_states_its_legal_basis():
    root = parse(build_invoice_xml(exempt_invoice(exemption=RESIDENTIAL_RENT)))
    zwolnienie = root.find("f:Fa/f:Adnotacje/f:Zwolnienie", namespaces={"f": NS})
    assert [etree.QName(c).localname for c in zwolnienie] == ["P_19", "P_19A"]
    assert text(root, "f:Fa/f:Adnotacje/f:Zwolnienie/f:P_19") == "1"
    assert text(root, "f:Fa/f:Adnotacje/f:Zwolnienie/f:P_19A") == \
        "art. 43 ust. 1 pkt 36 ustawy o VAT"


def test_exempt_invoice_does_not_also_claim_no_exemption():
    """P_19N is the opposite marker, not a companion flag."""
    root = parse(build_invoice_xml(exempt_invoice(exemption=RESIDENTIAL_RENT)))
    assert root.find("f:Fa/f:Adnotacje/f:Zwolnienie/f:P_19N", namespaces={"f": NS}) is None


def test_exempt_invoice_validates():
    assert validate_xml(build_invoice_xml(exempt_invoice(exemption=RESIDENTIAL_RENT))) == []


def test_exempt_lines_carry_no_vat():
    inv = exempt_invoice(exemption=RESIDENTIAL_RENT)
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_7") == "2500.00"
    assert text(root, "f:Fa/f:P_15") == "2500.00"
    assert inv.line_total() == Decimal("2500.00")


def test_zw_without_a_basis_is_refused():
    """The invoice would be schema-valid and legally incomplete."""
    with pytest.raises(Fa3Error, match="106e"):
        build_invoice_xml(exempt_invoice())


def test_a_basis_without_zw_lines_is_refused():
    """It would declare exempt supplies the invoice does not contain."""
    with pytest.raises(Fa3Error, match="no line is sold"):
        build_invoice_xml(make(exemption=RESIDENTIAL_RENT))


def test_non_exempt_invoice_keeps_the_not_applicable_marker():
    root = parse(build_invoice_xml(make()))
    assert text(root, "f:Fa/f:Adnotacje/f:Zwolnienie/f:P_19N") == "1"


@pytest.mark.parametrize("kind,element", [
    ("ustawa", "P_19A"), ("dyrektywa", "P_19B"), ("inna", "P_19C"),
])
def test_each_kind_of_basis_maps_to_its_element(kind, element):
    inv = exempt_invoice(exemption=VatExemption("podstawa", kind=kind))
    root = parse(build_invoice_xml(inv))
    assert text(root, f"f:Fa/f:Adnotacje/f:Zwolnienie/f:{element}") == "podstawa"


def test_rejects_an_unknown_kind_of_basis():
    with pytest.raises(Fa3Error, match="exemption kind"):
        build_invoice_xml(exempt_invoice(exemption=VatExemption("x", kind="wymyslone")))


def test_rejects_an_empty_basis():
    with pytest.raises(Fa3Error, match="must not be empty"):
        build_invoice_xml(exempt_invoice(exemption=VatExemption("   ")))


# --- Gross-quoted lines ---
#
# Rent is agreed as a round gross figure, and such figures are often unreachable
# from the net side: at 23%, net 2439.02 gives gross 2999.99 and 2439.03 gives
# 3000.01, so 3000.00 has no net preimage. Computing the tax from the gross
# instead lands on it exactly. Without this the only way to state the agreed
# price would be a total_due override, which trips the review screen's
# total-mismatch warning on every single invoice — training the user to ignore
# the one check that has no backstop.


def test_gross_quoted_line_hits_the_agreed_figure_exactly():
    inv = make(lines=[LineItem("Najem lokalu", 1, unit_price_gross="3000.00")])
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_1") == "2439.02"   # net
    assert text(root, "f:Fa/f:P_14_1") == "560.98"    # tax, w stu
    assert text(root, "f:Fa/f:P_15") == "3000.00"     # the agreed price


def test_the_same_figure_is_unreachable_net_first():
    """Pins the arithmetic that makes gross pricing necessary."""
    assert make(lines=[LineItem("x", 1, "2439.02")]).line_total() == Decimal("2999.99")
    assert make(lines=[LineItem("x", 1, "2439.03")]).line_total() == Decimal("3000.01")


def test_gross_quoted_line_raises_no_total_mismatch():
    inv = make(lines=[LineItem("Najem", 1, unit_price_gross="3000.00")],
               total_due="3000.00")
    assert inv.total_mismatch() is None


def test_gross_amount_may_be_given_directly():
    inv = make(lines=[LineItem("Najem", 3, gross_amount="3000.00")])
    assert inv.line_total() == Decimal("3000.00")


def test_gross_quoted_line_validates():
    assert validate_xml(build_invoice_xml(
        make(lines=[LineItem("Najem", 1, unit_price_gross="3000.00")]))) == []


def test_unit_net_price_is_derived_for_a_gross_line():
    root = parse(build_invoice_xml(make(lines=[LineItem("Najem", 1, unit_price_gross="3000.00")])))
    assert text(root, "f:Fa/f:FaWiersz/f:P_9A") == "2439.02"
    assert text(root, "f:Fa/f:FaWiersz/f:P_11") == "2439.02"


def test_net_and_gross_lines_coexist_on_one_invoice():
    inv = make(lines=[
        LineItem("Najem", 1, unit_price_gross="3000.00"),   # 2439.02 + 560.98
        LineItem("Media", 1, "100.00"),                      # 100.00 + 23.00
    ])
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_1") == "2539.02"
    # Summed per line, not recomputed from the net total: 2539.02 x 23% would
    # round to 583.97, which is not what either line actually bears.
    assert text(root, "f:Fa/f:P_14_1") == "583.98"
    assert text(root, "f:Fa/f:P_15") == "3123.00"


def test_gross_pricing_works_at_other_rates():
    inv = make(lines=[LineItem("Reduced", 1, unit_price_gross="108.00", vat_rate="8")])
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_2") == "100.00"
    assert text(root, "f:Fa/f:P_14_2") == "8.00"


def test_gross_pricing_on_an_exempt_line_adds_no_tax():
    inv = make(lines=[LineItem("Najem mieszkaniowy", 1, unit_price_gross="2500.00", vat_rate="zw")],
               exemption=RESIDENTIAL_RENT)
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:P_13_7") == "2500.00"
    assert text(root, "f:Fa/f:P_15") == "2500.00"


def test_rejects_a_line_priced_both_ways():
    with pytest.raises(Fa3Error, match="both"):
        build_invoice_xml(make(lines=[
            LineItem("x", 1, "100.00", unit_price_gross="123.00")]))


def test_rejects_a_line_with_no_price():
    with pytest.raises(Fa3Error, match="no price"):
        build_invoice_xml(make(lines=[LineItem("x", 1)]))


# --- When the supply happened ---
#
# FA(3) offers a single date (P_6) or a period (OkresFa), never both. The period
# form exists for continuous supply under art. 19a ust. 3, which is what monthly
# rent is — so for rent it is the more accurate of the two, not merely an option.


def test_sale_date_becomes_p6():
    root = parse(build_invoice_xml(make(sale_date=date(2026, 8, 29))))
    assert text(root, "f:Fa/f:P_6") == "2026-08-29"


def test_a_period_becomes_okresfa():
    inv = make(period_from=date(2026, 9, 1), period_to=date(2026, 9, 30))
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Fa/f:OkresFa/f:P_6_Od") == "2026-09-01"
    assert text(root, "f:Fa/f:OkresFa/f:P_6_Do") == "2026-09-30"
    assert text(root, "f:Fa/f:P_6") is None


def test_a_period_validates():
    assert validate_xml(build_invoice_xml(
        make(period_from=date(2026, 9, 1), period_to=date(2026, 9, 30)))) == []


def test_rejects_a_date_and_a_period_together():
    """The schema offers one or the other; sending both is not a near miss."""
    with pytest.raises(Fa3Error, match="not both"):
        build_invoice_xml(make(sale_date=date(2026, 9, 1),
                               period_from=date(2026, 9, 1), period_to=date(2026, 9, 30)))


def test_rejects_half_a_period():
    with pytest.raises(Fa3Error, match="both period_from and period_to"):
        build_invoice_xml(make(period_from=date(2026, 9, 1)))


def test_rejects_a_backwards_period():
    with pytest.raises(Fa3Error, match="period_to is before"):
        build_invoice_xml(make(period_from=date(2026, 9, 30), period_to=date(2026, 9, 1)))


def test_seller_may_be_a_person_rather_than_a_company():
    """TPodmiot1.Nazwa is documented "Imie i nazwisko lub nazwa" — one field for
    either, so a sole trader can invoice under their own name on some series and
    a trading name on others."""
    inv = make(seller=Party("9910439312", "Pawel Zakrzewski", Address("ul. Sosnowa 14/3")))
    root = parse(build_invoice_xml(inv))
    assert text(root, "f:Podmiot1/f:DaneIdentyfikacyjne/f:Nazwa") == "Pawel Zakrzewski"
    assert validate_xml(build_invoice_xml(inv)) == []


# --- Foreign currency ---
#
# The schema has every one of these elements as optional, so an invoice without
# them validates and KSeF accepts it. Only the generator can insist.


def test_foreign_currency_states_the_rate_and_the_vat_in_pln():
    # The net, VAT, rate and PLN amount of an invoice KSeF accepted.
    root = parse(build_invoice_xml(make(
        lines=[LineItem("Serwis", 1, "750.00")], currency="EUR", exchange_rate="4.4732")))
    assert text(root, ".//f:Fa/f:P_14_1") == "172.50"
    assert text(root, ".//f:Fa/f:P_14_1W") == "771.63"
    assert text(root, ".//f:Fa/f:P_15") == "922.50"
    assert text(root, ".//f:FaWiersz/f:KursWaluty") == "4.4732"


def test_every_vat_bucket_is_converted_and_the_document_validates():
    inv = make(lines=[
        LineItem("basic", 1, "100.00", vat_rate="23"),
        LineItem("basic too", 1, "100.00", vat_rate="23"),
        LineItem("reduced 8", 1, "100.00", vat_rate="8"),
        LineItem("reduced 5", 1, "100.00", vat_rate="5"),
        LineItem("taxi", 1, "100.00", vat_rate="4"),
        LineItem("zero", 1, "100.00", vat_rate="0 KR"),
    ], currency="EUR", exchange_rate="4.4732")
    xml = build_invoice_xml(inv)
    assert validate_xml(xml) == []
    root = parse(xml)
    assert [text(root, f".//f:Fa/f:P_14_{n}W") for n in (1, 2, 3, 4)] == [
        "205.77", "35.79", "22.37", "17.89"]
    assert inv.vat_in_pln() == Decimal("281.82")
    assert len(root.findall(".//f:KursWaluty", {"f": NS})) == 6


def test_foreign_currency_with_vat_needs_a_rate():
    with pytest.raises(Fa3Error, match="106e ust. 11"):
        build_invoice_xml(make(currency="EUR"))


def test_without_vat_the_rate_is_optional_but_still_written():
    lines = [LineItem("Programming", 1, "100.00", vat_rate="oo")]
    without = parse(build_invoice_xml(make(lines=lines, currency="EUR")))
    assert text(without, ".//f:KursWaluty") is None
    with_rate = parse(build_invoice_xml(make(lines=lines, currency="EUR", exchange_rate="4.4")))
    assert text(with_rate, ".//f:KursWaluty") == "4.4"
    assert text(with_rate, ".//f:P_14_1W") is None


def test_pln_invoice_is_unchanged_and_refuses_a_rate():
    root = parse(build_invoice_xml(make()))
    assert text(root, ".//f:P_14_1W") is None
    assert text(root, ".//f:KursWaluty") is None
    with pytest.raises(Fa3Error, match="in PLN"):
        build_invoice_xml(make(exchange_rate="4.4732"))


@pytest.mark.parametrize("rate", ["0", "-4.4", "NaN", "Infinity", "4.47321234", "four"])
def test_rejects_an_unusable_rate(rate):
    with pytest.raises(Fa3Error, match="exchange_rate"):
        build_invoice_xml(make(currency="EUR", exchange_rate=rate))
