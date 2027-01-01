"""Forgiving input, canonical output.

Every caller has the same data in a slightly different shape: NIPs written with
dashes because that is how they appear on letterheads, IBANs with spaces because
that is how banks print them, payment methods named rather than coded. Left to
each caller, every one of them reimplements this — and gets it subtly different.

So it lives here, below both the MCP shim and the CLI, and both inherit it.
Nothing here guesses: it strips formatting and maps names that are unambiguous,
and anything it cannot make sense of is passed through for validation to reject
with a message about the original value.
"""

from __future__ import annotations

import re

#: Names callers actually use for FA(3)'s numeric payment codes.
PAYMENT_METHOD_NAMES = {
    "gotowka": "1", "gotówka": "1", "cash": "1",
    "karta": "2", "card": "2",
    "bon": "3", "voucher": "3",
    "czek": "4", "cheque": "4", "check": "4",
    "kredyt": "5", "credit": "5",
    "przelew": "6", "transfer": "6", "bank_transfer": "6", "bank transfer": "6",
    "mobilna": "7", "mobile": "7", "blik": "7",
}

#: VAT rates written the way people say them, mapped to FA(3)'s codes.
VAT_RATE_ALIASES = {
    "23%": "23", "22%": "22", "8%": "8", "7%": "7", "5%": "5",
    "4%": "4", "3%": "3", "0%": "0 KR", "0": "0 KR",
    "zwolniony": "zw", "zwolnione": "zw", "exempt": "zw",
    "np": "np I",
    "odwrotne obciazenie": "oo", "reverse charge": "oo",
}


def nip(value: str | int | None) -> str | None:
    """`852-259-43-10`, `PL8522594310`, `852 259 43 10` -> `8522594310`.

    Only strips; a result that is not ten digits is returned as-is so the
    validator can complain about what the caller actually wrote.
    """
    if value is None:
        return None
    stripped = re.sub(r"[\s\-.]", "", str(value)).upper()
    if stripped.startswith("PL"):
        stripped = stripped[2:]
    return stripped


def bank_account(value: str | None) -> str | None:
    """`PL61 1090 1014 ... ` -> the 26 digits FA(3) wants in NrRB."""
    if value is None:
        return None
    stripped = re.sub(r"[\s\-]", "", str(value)).upper()
    if stripped.startswith("PL"):
        stripped = stripped[2:]
    return stripped


def payment_method(value: str | int | None) -> str | None:
    """Accepts a code or a name in Polish or English."""
    if value is None:
        return None
    text = str(value).strip()
    if text in PAYMENT_METHOD_NAMES.values():
        return text
    return PAYMENT_METHOD_NAMES.get(text.lower(), text)


def vat_rate(value: str | int | float | None) -> str | None:
    """`23`, `23%`, `0.23`, `zwolniony` -> the FA(3) code."""
    if value is None:
        return None
    text = str(value).strip()
    lowered = text.lower()
    if lowered in VAT_RATE_ALIASES:
        return VAT_RATE_ALIASES[lowered]
    # A fraction, as some systems store rates: 0.23 -> "23".
    try:
        number = float(text)
    except ValueError:
        return text
    if 0 < number < 1:
        percent = number * 100
        text = str(int(percent)) if percent == int(percent) else str(percent)
    elif number == int(number):
        text = str(int(number))
    return VAT_RATE_ALIASES.get(text.lower(), text)


def currency(value: str | None) -> str:
    """`eur` -> `EUR`. Nothing given means PLN."""
    return str(value or "").strip().upper() or "PLN"


def exchange_rate(value: str | int | float | None) -> str | None:
    """`4,4732`, as NBP prints it, -> `4.4732`."""
    if value is None:
        return None
    return str(value).strip().replace(",", ".") or None


def party(data: dict | None) -> dict | None:
    """Normalise the NIP inside a buyer/seller dict, leaving the rest alone."""
    if data is None:
        return None
    cleaned = dict(data)
    if "nip" in cleaned:
        cleaned["nip"] = nip(cleaned["nip"])
    return cleaned


def line(data: dict) -> dict:
    cleaned = dict(data)
    if "vat_rate" in cleaned:
        cleaned["vat_rate"] = vat_rate(cleaned["vat_rate"])
    return cleaned
