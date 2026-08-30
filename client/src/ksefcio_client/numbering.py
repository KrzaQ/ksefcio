"""Invoice numbering, derived from what KSeF already holds.

There is no stored counter and no configured list of series. A counter would
collide the first time an invoice is issued from another tool — which is exactly
the situation during the Elisoft coexistence period — whereas KSeF already knows
every number that has been used. So the next number is a pure function of the
invoices already synced.

KSeF is also the backstop: reusing a number is rejected with 440 Duplikat
faktury, so a race here fails cleanly rather than issuing two invoices with the
same number.

Polish law constrains only uniqueness and sequence identification, not format,
so nothing validates the shape of a number beyond the caller's own template.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Placeholders a template may use. {n} is the counter; the rest are date parts
#: taken from the invoice's issue date.
_PLACEHOLDER = re.compile(r"\{(n(?::0(\d+)d)?|yyyy|yy|mm)\}")


class NumberingError(ValueError):
    pass


@dataclass(frozen=True)
class Series:
    """A numbering series discovered from existing invoice numbers."""
    pattern: str  # e.g. "FV #/#", digits collapsed
    last_number: str
    count: int


def _expand(template: str, year: int, month: int) -> tuple[str, str]:
    """Return (regex, format_string) for a template.

    The regex captures the counter; the format string is ready for str.format
    with a single `n` argument.
    """
    if "{n" not in template:
        raise NumberingError(f"template {template!r} has no {{n}} placeholder")

    regex_parts: list[str] = ["^"]
    format_parts: list[str] = []
    pos = 0
    saw_counter = False

    for match in _PLACEHOLDER.finditer(template):
        literal = template[pos:match.start()]
        regex_parts.append(re.escape(literal))
        format_parts.append(literal.replace("{", "{{").replace("}", "}}"))
        token, width = match.group(1), match.group(2)

        if token.startswith("n"):
            if saw_counter:
                raise NumberingError(f"template {template!r} has more than one {{n}}")
            saw_counter = True
            regex_parts.append(r"(\d+)")
            format_parts.append(f"{{n:0{width}d}}" if width else "{n}")
        elif token == "yyyy":
            regex_parts.append(re.escape(f"{year:04d}"))
            format_parts.append(f"{year:04d}")
        elif token == "yy":
            regex_parts.append(re.escape(f"{year % 100:02d}"))
            format_parts.append(f"{year % 100:02d}")
        elif token == "mm":
            regex_parts.append(re.escape(f"{month:02d}"))
            format_parts.append(f"{month:02d}")
        pos = match.end()

    tail = template[pos:]
    regex_parts.append(re.escape(tail))
    format_parts.append(tail.replace("{", "{{").replace("}", "}}"))
    regex_parts.append("$")
    return "".join(regex_parts), "".join(format_parts)


def next_number(template: str, existing: list[str], year: int, month: int = 1) -> str:
    """The next number in `template`'s series, given the numbers already used.

    Only numbers matching the template for this year count, so the counter
    restarts naturally at a year boundary without anyone resetting anything.
    """
    regex, fmt = _expand(template, year, month)
    matcher = re.compile(regex)

    highest = 0
    for number in existing:
        m = matcher.match((number or "").strip())
        if m:
            highest = max(highest, int(m.group(1)))
    return fmt.format(n=highest + 1)


def matches_template(template: str, number: str, year: int, month: int = 1) -> bool:
    regex, _ = _expand(template, year, month)
    return re.compile(regex).match(number.strip()) is not None


_DIGITS = re.compile(r"\d+")


def _recency_key(number: str) -> tuple[int, ...]:
    """Order numbers within a series, newest last.

    Comparing the digit runs left to right is wrong the moment a series spans a
    year: "FV 12/2025" would outrank "FV 10/2026" on the first run alone. A
    four-digit run in a plausible year range is therefore treated as the year and
    compared first. It is a heuristic — nothing in the format says which run is
    the year — but the alternative misreports the latest number in any series
    that has rolled over, which is all of them eventually.
    """
    runs = [int(d) for d in _DIGITS.findall(number)]
    years = [r for r in runs if 2000 <= r <= 2099 and len(str(r)) == 4]
    rest = [r for r in runs if r not in years]
    return (max(years) if years else 0, *rest)


def discover_series(existing: list[str]) -> list[Series]:
    """Group used numbers into series by shape, without being told the templates.

    Collapsing digit runs to '#' turns "FV 12/2026" and "FV HR/2026/0004" into
    distinct shapes, which is enough to report what is in use — including series
    issued by another tool, or one the user has forgotten about.
    """
    groups: dict[str, list[str]] = {}
    for number in existing:
        cleaned = (number or "").strip()
        if not cleaned:
            continue
        groups.setdefault(_DIGITS.sub("#", cleaned), []).append(cleaned)

    series = []
    for pattern, numbers in groups.items():
        numbers.sort(key=_recency_key)
        series.append(Series(pattern=pattern, last_number=numbers[-1], count=len(numbers)))

    series.sort(key=lambda s: (-s.count, s.pattern))
    return series
