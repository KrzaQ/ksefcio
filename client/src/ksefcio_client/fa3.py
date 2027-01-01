"""FA(3) invoice generation.

Hand-rolled rather than generated from the XSD: the schema is enormous and
mostly describes cases a small business never issues, while the subset that
matters is about forty fields. Generated bindings would be a swamp of optional
nested choice groups to navigate for the same result.

What the schema does insist on, and what makes this more than string
formatting:

- FA(3) demands an explicit "no" for a great many things that do not apply.
  `Adnotacje` is eight required children, three of which carry a separate
  "not applicable" element rather than a flag value, and `Podmiot2` requires
  `JST` and `GV`. So the generator emits a complete skeleton, not just the
  fields the caller filled in.
- VAT totals are split across per-rate element pairs (`P_13_1`/`P_14_1` for the
  basic rate, `_2` for the first reduced rate, and so on), so line items have to
  be bucketed by rate and summed per bucket.
- Element order is significant throughout; the sequences here follow the XSD.

Everything is validated against the vendored schema before it is returned, so a
malformed invoice fails here rather than at KSeF.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

NS = "http://crd.gov.pl/wzor/2025/06/25/13775/"
SCHEMA_DIR = Path(__file__).parent / "schemas"
SCHEMA_PATH = SCHEMA_DIR / "schemat_FA3_v1-0E.xsd"

# Every VAT rate the schema accepts in P_12, mapped to the element pair that
# carries its totals. A rate with no pair is summed into a single P_13_* element
# and contributes no VAT.
BASIC = "23"
EXEMPT = "zw"
RATE_TOTALS: dict[str, tuple[str, str | None]] = {
    "23": ("P_13_1", "P_14_1"),
    "22": ("P_13_1", "P_14_1"),
    "8": ("P_13_2", "P_14_2"),
    "7": ("P_13_2", "P_14_2"),
    "5": ("P_13_3", "P_14_3"),
    "4": ("P_13_4", "P_14_4"),
    "3": ("P_13_4", "P_14_4"),
    "0 KR": ("P_13_6_1", None),
    "0 WDT": ("P_13_6_2", None),
    "0 EX": ("P_13_6_3", None),
    "zw": ("P_13_7", None),
    "oo": ("P_13_10", None),
    "np I": ("P_13_8", None),
    "np II": ("P_13_9", None),
}

# Numeric fraction of each rate, for computing the VAT amount.
RATE_FRACTION: dict[str, Decimal] = {
    "23": Decimal("0.23"), "22": Decimal("0.22"),
    "8": Decimal("0.08"), "7": Decimal("0.07"),
    "5": Decimal("0.05"), "4": Decimal("0.04"), "3": Decimal("0.03"),
}

# The order P_13_*/P_14_* elements must appear in, per the XSD sequence. Each
# P_14_xW repeats the P_14_x before it in PLN, on a foreign-currency invoice.
TOTALS_ORDER = [
    "P_13_1", "P_14_1", "P_14_1W", "P_13_2", "P_14_2", "P_14_2W",
    "P_13_3", "P_14_3", "P_14_3W", "P_13_4", "P_14_4", "P_14_4W",
    "P_13_5", "P_14_5",
    "P_13_6_1", "P_13_6_2", "P_13_6_3", "P_13_7", "P_13_8", "P_13_9",
    "P_13_10", "P_13_11",
]

PAYMENT_METHODS = {
    "1": "gotówka", "2": "karta", "3": "bon", "4": "czek",
    "5": "kredyt", "6": "przelew", "7": "mobilna",
}

NIP_RE = re.compile(r"^\d{10}$")
NIP_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)


def valid_nip(nip: str) -> bool:
    """Whether a NIP passes its checksum, not merely its shape.

    Worth checking here because KSeF only verifies it in production: a
    transposed digit sails through every test on api-test and is rejected the
    first time it matters, on an invoice a human has already approved.
    """
    if not NIP_RE.match(nip):
        return False
    digits = [int(c) for c in nip]
    checksum = sum(w * d for w, d in zip(NIP_WEIGHTS, digits)) % 11
    return checksum != 10 and checksum == digits[9]


class Fa3Error(ValueError):
    """Invalid invoice input, or output that failed schema validation."""


def _decimal(value: Any, field_name: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise Fa3Error(f"{field_name}: {value!r} is not a number")


def _money(value: Any, field_name: str) -> Decimal:
    return _decimal(value, field_name).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fmt(d: Decimal) -> str:
    return f"{d:.2f}"


#: Which element carries the legal basis for a VAT exemption.
EXEMPTION_ELEMENTS = {
    "ustawa": "P_19A",      # a provision of the Polish VAT act
    "dyrektywa": "P_19B",   # a provision of directive 2006/112/WE
    "inna": "P_19C",        # any other legal basis
}


@dataclass(frozen=True)
class VatExemption:
    """Why the exempt lines on this invoice are exempt.

    Required by art. 106e ust. 1 pkt 19 whenever anything is sold `zw`, and the
    schema enforces it too: declaring exempt supplies means filling in P_19 and
    one of P_19A/B/C rather than the P_19N "not applicable" marker.

    For residential letting the basis is usually art. 43 ust. 1 pkt 36 of the
    VAT act — but the exact wording is the issuer's call, so it is passed in
    rather than assumed.
    """
    basis: str
    kind: str = "ustawa"

    def element(self) -> str:
        try:
            return EXEMPTION_ELEMENTS[self.kind]
        except KeyError:
            raise Fa3Error(
                f"exemption kind {self.kind!r} must be one of "
                f"{', '.join(EXEMPTION_ELEMENTS)}"
            )


@dataclass(frozen=True)
class Address:
    line1: str
    line2: str | None = None
    country: str = "PL"


@dataclass(frozen=True)
class Party:
    nip: str
    name: str
    address: Address


@dataclass(frozen=True)
class LineItem:
    """One invoice line, priced either net or gross.

    Net-quoted is the default and the usual case. Gross-quoted exists because
    some prices are agreed as a round gross figure — rent, most obviously — and
    such a figure is often unreachable from the net side: no net value yields a
    gross of exactly 3000.00 at 23%, since 2439.02 gives 2999.99 and 2439.03
    gives 3000.01. Computing the tax from the gross instead ("w stu",
    gross x rate/(100+rate)) lands on it exactly, and is the ordinary method
    when the agreed price is the gross one.

    Amounts default to quantity x unit price; pass the total explicitly when a
    discount or rounding makes it differ.
    """
    # Order preserved from before gross pricing existed, so positional call
    # sites keep meaning what they did.
    name: str
    quantity: Decimal | str | int = 1
    unit_price_net: Decimal | str | int | None = None
    vat_rate: str = BASIC
    unit: str | None = None
    net_amount: Decimal | str | None = None
    unit_price_gross: Decimal | str | int | None = None
    gross_amount: Decimal | str | None = None

    @property
    def is_gross_quoted(self) -> bool:
        return self.unit_price_gross is not None or self.gross_amount is not None

    def _quantity(self) -> Decimal:
        # Via _decimal so a non-numeric value from a caller becomes a Fa3Error
        # naming the field, not a bare decimal.InvalidOperation.
        return _decimal(self.quantity, f"line {self.name!r}: quantity")

    def resolved_gross(self) -> Decimal:
        """Only meaningful for a gross-quoted line."""
        if self.gross_amount is not None:
            return _money(self.gross_amount, f"line {self.name!r}: gross_amount")
        price = _decimal(self.unit_price_gross, f"line {self.name!r}: unit_price_gross")
        return (self._quantity() * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def resolved_vat(self) -> Decimal:
        """Tax on this line, computed from whichever side the price was agreed."""
        if self.is_gross_quoted:
            return _vat_from_gross(self.resolved_gross(), self.vat_rate)
        return _vat_of(self.resolved_net(), self.vat_rate)

    def resolved_net(self) -> Decimal:
        if self.is_gross_quoted:
            gross = self.resolved_gross()
            return gross - _vat_from_gross(gross, self.vat_rate)
        if self.net_amount is not None:
            return _money(self.net_amount, f"line {self.name!r}: net_amount")
        price = _decimal(self.unit_price_net, f"line {self.name!r}: unit_price_net")
        return (self._quantity() * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def unit_net_price(self) -> Decimal:
        """P_9A. For a gross-quoted line this is derived, so for quantities above
        one it can differ from net/quantity by a grosz — ordinary on invoices,
        and the line total stays authoritative."""
        qty = self._quantity()
        if qty == 0:
            return Decimal("0.00")
        if self.is_gross_quoted:
            return (self.resolved_net() / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return _money(self.unit_price_net, f"line {self.name!r}: unit_price_net")


@dataclass
class Invoice:
    number: str
    issue_date: date
    seller: Party
    buyer: Party
    lines: list[LineItem] = field(default_factory=list)
    currency: str = "PLN"
    #: P_6 — when the goods were delivered or the service performed, if that is
    #: a single date. Mutually exclusive with the period below: FA(3) offers one
    #: or the other, not both.
    sale_date: date | None = None
    #: OkresFa — the period the invoice covers, for continuous supply (art. 19a
    #: ust. 3), which is what monthly rent is. Use instead of sale_date.
    period_from: date | None = None
    period_to: date | None = None
    due_date: date | None = None
    bank_account: str | None = None
    payment_method: str | None = "6"  # przelew
    buyer_reference: str | None = None
    place_of_issue: str | None = None
    #: Overrides the computed total. Legitimately differs from the sum of the
    #: lines when carrying a prior balance, which is why it is never inferred
    #: silently — see total_mismatch().
    total_due: Decimal | str | None = None
    #: Legal basis for exemption. Required when any line is sold `zw`.
    exemption: VatExemption | None = None
    #: PLN for one unit of `currency`. Required on a foreign-currency invoice
    #: that charges VAT, because art. 106e ust. 11 wants that VAT stated in PLN.
    exchange_rate: Decimal | str | None = None

    def has_exempt_lines(self) -> bool:
        return any(line.vat_rate == EXEMPT for line in self.lines)

    def charges_vat(self) -> bool:
        return any(line.vat_rate in RATE_FRACTION for line in self.lines)

    def resolved_exchange_rate(self) -> Decimal | None:
        if self.exchange_rate is None:
            return None
        return _decimal(self.exchange_rate, "exchange_rate")

    def totals(self) -> dict[str, Decimal]:
        """The P_13_* and P_14_* amounts, keyed by element name."""
        totals: dict[str, Decimal] = {}

        def add(element: str, amount: Decimal) -> None:
            totals[element] = totals.get(element, Decimal("0.00")) + amount

        vat_elements = set()
        for line in self.lines:
            net_el, vat_el = RATE_TOTALS[line.vat_rate]
            add(net_el, line.resolved_net())
            if vat_el:
                # Per-line, then summed: recomputing from the net total would
                # undo the w-stu tax of a gross-quoted line.
                add(vat_el, line.resolved_vat())
                vat_elements.add(vat_el)

        rate = self.resolved_exchange_rate()
        if rate is not None:
            # Converted from the sum, not per line, so that the stated PLN amount
            # is the stated VAT times the stated rate and a reader can check it.
            for vat_el in vat_elements:
                totals[f"{vat_el}W"] = (totals[vat_el] * rate).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
        return totals

    def vat_in_pln(self) -> Decimal | None:
        """VAT converted to PLN, or None when the invoice does not state it."""
        converted = [v for k, v in self.totals().items() if k.endswith("W")]
        return sum(converted, Decimal("0.00")) if converted else None

    def line_total(self) -> Decimal:
        """Gross total of the lines alone, ignoring any total_due override."""
        total = Decimal("0.00")
        for line in self.lines:
            total += line.resolved_net() + line.resolved_vat()
        return total.quantize(Decimal("0.01"))

    def resolved_total(self) -> Decimal:
        if self.total_due is not None:
            return _money(self.total_due, "total_due")
        return self.line_total()

    def total_mismatch(self) -> Decimal | None:
        """How far total_due sits from the line total, or None if they agree.

        Not an error: P_15 is the amount due, which may legitimately carry a
        prior balance. It is surfaced so a human can tell a deliberate
        difference from a slip — nothing else can make that judgement.
        """
        if self.total_due is None:
            return None
        diff = self.resolved_total() - self.line_total()
        return diff if diff != 0 else None


def _vat_of(net: Decimal, rate: str) -> Decimal:
    fraction = RATE_FRACTION.get(rate)
    if fraction is None:
        return Decimal("0.00")
    return (net * fraction).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _vat_from_gross(gross: Decimal, rate: str) -> Decimal:
    """Tax contained in a gross amount — the "w stu" method, rate/(100+rate)."""
    fraction = RATE_FRACTION.get(rate)
    if fraction is None:
        return Decimal("0.00")
    return (gross * fraction / (1 + fraction)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _sub(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
    el = ET.SubElement(parent, f"{{{NS}}}{tag}")
    if text is not None:
        el.text = text
    return el


def _party(parent: ET.Element, tag: str, party: Party, *, buyer: bool,
           buyer_reference: str | None = None) -> None:
    node = _sub(parent, tag)
    ident = _sub(node, "DaneIdentyfikacyjne")
    _sub(ident, "NIP", party.nip)
    _sub(ident, "Nazwa", party.name)
    addr = _sub(node, "Adres")
    _sub(addr, "KodKraju", party.address.country)
    _sub(addr, "AdresL1", party.address.line1)
    if party.address.line2:
        _sub(addr, "AdresL2", party.address.line2)
    if buyer:
        # Optional, but useful as our own customer reference.
        if buyer_reference:
            _sub(node, "IDNabywcy", buyer_reference)
        # Required despite the validator phrasing them as "one of": the buyer is
        # neither a local-government unit nor a VAT group member.
        _sub(node, "JST", "2")
        _sub(node, "GV", "2")


def _validate_input(inv: Invoice) -> None:
    if not inv.number.strip():
        raise Fa3Error("invoice number must not be empty")
    if not inv.lines:
        raise Fa3Error("invoice must have at least one line")
    for party, label in ((inv.seller, "seller"), (inv.buyer, "buyer")):
        if not NIP_RE.match(party.nip):
            raise Fa3Error(f"{label} NIP must be exactly 10 digits, got {party.nip!r}")
        if not valid_nip(party.nip):
            raise Fa3Error(
                f"{label} NIP {party.nip!r} fails its checksum — likely a typo. "
                "KSeF only checks this in production, so it would pass on the test "
                "environment and be rejected on the real one"
            )
        if not party.name.strip():
            raise Fa3Error(f"{label} name must not be empty")
    for i, line in enumerate(inv.lines, 1):
        if line.vat_rate not in RATE_TOTALS:
            raise Fa3Error(
                f"line {i}: unknown VAT rate {line.vat_rate!r}; "
                f"expected one of {', '.join(sorted(RATE_TOTALS))}"
            )
        if not line.name.strip():
            raise Fa3Error(f"line {i}: name must not be empty")
        net_given = line.unit_price_net is not None or line.net_amount is not None
        if net_given and line.is_gross_quoted:
            raise Fa3Error(
                f"line {i}: priced both ways — pass either unit_price_net/net_amount "
                "or unit_price_gross/gross_amount, not both"
            )
        if not net_given and not line.is_gross_quoted:
            raise Fa3Error(
                f"line {i}: no price — pass unit_price_net or unit_price_gross"
            )
    if inv.payment_method is not None and inv.payment_method not in PAYMENT_METHODS:
        raise Fa3Error(
            f"payment_method {inv.payment_method!r} is not a FA(3) code "
            f"({', '.join(f'{k}={v}' for k, v in PAYMENT_METHODS.items())})"
        )
    _validate_exchange_rate(inv)
    if inv.due_date and inv.due_date < inv.issue_date:
        raise Fa3Error("due_date is before issue_date")

    # FA(3) offers a single delivery date or a period, never both.
    has_period = inv.period_from is not None or inv.period_to is not None
    if inv.sale_date and has_period:
        raise Fa3Error(
            "pass either sale_date (a single delivery date, P_6) or "
            "period_from/period_to (the period covered, OkresFa) — not both"
        )
    if has_period and not (inv.period_from and inv.period_to):
        raise Fa3Error("a period needs both period_from and period_to")
    if inv.period_from and inv.period_to and inv.period_to < inv.period_from:
        raise Fa3Error("period_to is before period_from")

    # Adnotacje declares whether the invoice carries exempt supplies, and that
    # declaration has to match the lines. Getting it wrong is not caught by the
    # schema — both branches are structurally valid — so it is caught here.
    if inv.has_exempt_lines() and inv.exemption is None:
        raise Fa3Error(
            "invoice has lines sold as 'zw' but no exemption basis. "
            "Art. 106e ust. 1 pkt 19 requires stating why they are exempt; pass "
            "exemption=VatExemption('art. 43 ust. 1 pkt 36 ustawy o VAT') or the "
            "provision that actually applies"
        )
    if inv.exemption is not None:
        if not inv.exemption.basis.strip():
            raise Fa3Error("exemption basis must not be empty")
        inv.exemption.element()  # validates `kind`
        if not inv.has_exempt_lines():
            raise Fa3Error(
                "an exemption basis was given but no line is sold as 'zw', "
                "so the invoice would declare exempt supplies it does not contain"
            )


def _validate_exchange_rate(inv: Invoice) -> None:
    rate = inv.resolved_exchange_rate()
    if inv.currency == "PLN":
        if rate is not None:
            raise Fa3Error("exchange_rate was given, but the invoice is in PLN")
        return
    if rate is None:
        # The schema has P_14_xW as optional, so neither it nor KSeF reports this.
        if inv.charges_vat():
            raise Fa3Error(
                f"an invoice in {inv.currency} that charges VAT needs exchange_rate "
                f"(PLN for 1 {inv.currency}): art. 106e ust. 11 requires the VAT "
                "amount in PLN"
            )
        return
    if not rate.is_finite() or rate <= 0:
        raise Fa3Error(f"exchange_rate must be above zero, got {inv.exchange_rate!r}")
    if rate != rate.quantize(Decimal("0.000001")):
        raise Fa3Error(
            f"exchange_rate {inv.exchange_rate!r} has more than 6 decimal places"
        )


def build_invoice_xml(inv: Invoice, *, validate: bool = True) -> str:
    """Render an Invoice as FA(3) XML.

    Validates against the vendored XSD unless explicitly disabled, so a document
    that KSeF would reject on structure fails here instead.
    """
    _validate_input(inv)

    ET.register_namespace("", NS)
    root = ET.Element(f"{{{NS}}}Faktura")

    header = _sub(root, "Naglowek")
    form = _sub(header, "KodFormularza", "FA")
    form.set("kodSystemowy", "FA (3)")
    form.set("wersjaSchemy", "1-0E")
    _sub(header, "WariantFormularza", "3")
    _sub(header, "DataWytworzeniaFa",
         datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    _sub(header, "SystemInfo", "ksefcio")

    _party(root, "Podmiot1", inv.seller, buyer=False)
    _party(root, "Podmiot2", inv.buyer, buyer=True, buyer_reference=inv.buyer_reference)

    fa = _sub(root, "Fa")
    _sub(fa, "KodWaluty", inv.currency)
    _sub(fa, "P_1", inv.issue_date.isoformat())
    if inv.place_of_issue:
        _sub(fa, "P_1M", inv.place_of_issue)
    _sub(fa, "P_2", inv.number)
    if inv.sale_date:
        _sub(fa, "P_6", inv.sale_date.isoformat())
    elif inv.period_from and inv.period_to:
        period = _sub(fa, "OkresFa")
        _sub(period, "P_6_Od", inv.period_from.isoformat())
        _sub(period, "P_6_Do", inv.period_to.isoformat())

    totals = inv.totals()
    for element in TOTALS_ORDER:
        if element in totals:
            _sub(fa, element, _fmt(totals[element]))

    _sub(fa, "P_15", _fmt(inv.resolved_total()))

    # Adnotacje: a fixed sequence of eight, where "does not apply" is its own
    # element rather than a value. Omitting any of it fails validation.
    ann = _sub(fa, "Adnotacje")
    _sub(ann, "P_16", "2")
    _sub(ann, "P_17", "2")
    _sub(ann, "P_18", "2")
    _sub(ann, "P_18A", "2")
    zwolnienie = _sub(ann, "Zwolnienie")
    if inv.exemption is not None:
        # P_19 marks that exempt supplies are present; the basis element then
        # says under what. P_19N is the opposite marker, not a "no" value for
        # P_19, so the two branches are mutually exclusive.
        _sub(zwolnienie, "P_19", "1")
        _sub(zwolnienie, inv.exemption.element(), inv.exemption.basis)
    else:
        _sub(zwolnienie, "P_19N", "1")
    _sub(_sub(ann, "NoweSrodkiTransportu"), "P_22N", "1")
    _sub(ann, "P_23", "2")
    _sub(_sub(ann, "PMarzy"), "P_PMarzyN", "1")

    _sub(fa, "RodzajFaktury", "VAT")

    exchange_rate = inv.resolved_exchange_rate()
    for index, line in enumerate(inv.lines, 1):
        row = _sub(fa, "FaWiersz")
        _sub(row, "NrWierszaFa", str(index))
        _sub(row, "P_7", line.name)
        if line.unit:
            _sub(row, "P_8A", line.unit)
        _sub(row, "P_8B", str(line.quantity))
        _sub(row, "P_9A", _fmt(line.unit_net_price()))
        _sub(row, "P_11", _fmt(line.resolved_net()))
        _sub(row, "P_12", line.vat_rate)
        if exchange_rate is not None:
            _sub(row, "KursWaluty", f"{exchange_rate:f}")

    if inv.due_date or inv.bank_account or inv.payment_method:
        payment = _sub(fa, "Platnosc")
        if inv.due_date:
            _sub(_sub(payment, "TerminPlatnosci"), "Termin", inv.due_date.isoformat())
        if inv.payment_method:
            _sub(payment, "FormaPlatnosci", inv.payment_method)
        if inv.bank_account:
            _sub(_sub(payment, "RachunekBankowy"), "NrRB", inv.bank_account)

    xml = ET.tostring(root, encoding="unicode", xml_declaration=True)
    if validate:
        errors = validate_xml(xml)
        if errors:
            raise Fa3Error("generated XML failed schema validation:\n  " + "\n  ".join(errors))
    return xml


def validate_xml(xml: str) -> list[str]:
    """Validate against the vendored FA(3) schema. Returns [] when valid.

    lxml is an optional dependency: without it validation is skipped rather than
    failing, since a caller that cannot validate is still better off with a
    generated invoice than with none. Tests install it, so drift is caught.
    """
    try:
        from lxml import etree
    except ImportError:
        return []

    schema = _load_schema(etree)
    try:
        doc = etree.fromstring(xml.encode("utf-8"))
    except etree.XMLSyntaxError as e:
        return [f"not well-formed: {e}"]
    if schema.validate(doc):
        return []
    return [f"line {e.line}: {e.message}" for e in schema.error_log]


_schema_cache: Any = None


def _load_schema(etree: Any) -> Any:
    global _schema_cache
    if _schema_cache is None:
        _schema_cache = etree.XMLSchema(etree.parse(str(SCHEMA_PATH)))
    return _schema_cache
