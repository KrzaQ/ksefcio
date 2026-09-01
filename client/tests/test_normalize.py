"""Input normalisation.

Callers have the same data in different shapes — NIPs with dashes because that
is how letterheads print them, IBANs with spaces because that is how banks do,
payment methods by name. Doing this once below every caller is the point: the
alternative is each of them getting it slightly differently, and the differences
only showing up as a rejected invoice.

Nothing here guesses. Anything it cannot make sense of passes through unchanged,
so validation complains about what the caller actually wrote.
"""

import pytest

from ksefcio_client import normalize


class TestNip:
    @pytest.mark.parametrize("written", [
        "852-259-43-10", "8522594310", "852 259 43 10",
        "PL8522594310", "pl852-259-43-10", "852.259.43.10",
    ])
    def test_strips_formatting(self, written):
        assert normalize.nip(written) == "8522594310"

    def test_passes_nonsense_through_for_validation_to_reject(self):
        # Returning it unchanged means the error names what the caller wrote.
        assert normalize.nip("not-a-nip") == "NOTANIP"

    def test_handles_none(self):
        assert normalize.nip(None) is None


class TestBankAccount:
    @pytest.mark.parametrize("written", [
        "61 1090 1014 0000 0712 1981 2874",
        "61109010140000071219812874",
        "PL61 1090 1014 0000 0712 1981 2874",
        "61-1090-1014-0000-0712-1981-2874",
    ])
    def test_reduces_to_the_26_digits_fa3_wants(self, written):
        assert normalize.bank_account(written) == "61109010140000071219812874"
        assert len(normalize.bank_account(written)) == 26


class TestPaymentMethod:
    @pytest.mark.parametrize("written,code", [
        ("przelew", "6"), ("transfer", "6"), ("bank_transfer", "6"),
        ("gotówka", "1"), ("gotowka", "1"), ("cash", "1"),
        ("karta", "2"), ("card", "2"), ("blik", "7"),
    ])
    def test_maps_names_to_codes(self, written, code):
        assert normalize.payment_method(written) == code

    def test_leaves_a_code_alone(self):
        assert normalize.payment_method("6") == "6"

    def test_is_case_insensitive(self):
        assert normalize.payment_method("Przelew") == "6"

    def test_passes_an_unknown_name_through(self):
        assert normalize.payment_method("barter") == "barter"


class TestVatRate:
    @pytest.mark.parametrize("written,code", [
        ("23", "23"), ("23%", "23"), (23, "23"), (0.23, "23"),
        ("8%", "8"), ("5", "5"),
        ("zw", "zw"), ("zwolniony", "zw"), ("exempt", "zw"),
        ("0%", "0 KR"), ("reverse charge", "oo"),
    ])
    def test_maps_to_fa3_codes(self, written, code):
        assert normalize.vat_rate(written) == code

    def test_leaves_a_qualified_zero_rate_alone(self):
        """0 KR, 0 WDT and 0 EX are distinct rates, not interchangeable."""
        assert normalize.vat_rate("0 WDT") == "0 WDT"
        assert normalize.vat_rate("0 EX") == "0 EX"

    def test_passes_an_unknown_rate_through(self):
        assert normalize.vat_rate("17.5") == "17.5"


class TestParty:
    def test_normalises_the_nip_and_leaves_the_rest(self):
        cleaned = normalize.party({
            "nip": "852-259-43-10", "name": "kq solutions",
            "address_line1": "ul. Sosnowa 14/3",
        })
        assert cleaned["nip"] == "8522594310"
        assert cleaned["name"] == "kq solutions"
        assert cleaned["address_line1"] == "ul. Sosnowa 14/3"

    def test_does_not_mutate_the_caller_dict(self):
        original = {"nip": "852-259-43-10"}
        normalize.party(original)
        assert original["nip"] == "852-259-43-10"
