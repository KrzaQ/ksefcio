"""Invoice numbering derived from what KSeF already holds.

The failure this guards against is issuing two invoices with the same number.
KSeF rejects that outright (440 Duplikat faktury), so the cost is a bounced send
rather than a corrupt ledger — but the point of deriving numbers is that it
should not happen in the first place, including while another tool is issuing
into the same series.
"""

import pytest

from ksefcio_client.numbering import (
    NumberingError,
    discover_series,
    matches_template,
    next_number,
)

USED = [
    "FV 8/2026", "FV 9/2026", "FV 10/2026",
    "FV HR/2026/0003",
    "PZ 3/2026",
    "FV 12/2025",
]


class TestNextNumber:
    def test_continues_an_existing_series(self):
        assert next_number("FV {n}/{yyyy}", USED, 2026) == "FV 11/2026"

    def test_respects_zero_padding(self):
        assert next_number("FV HR/{yyyy}/{n:04d}", USED, 2026) == "FV HR/2026/0004"

    def test_series_are_independent(self):
        """Three series on one NIP: FV must not be advanced by a PZ number."""
        assert next_number("PZ {n}/{yyyy}", USED, 2026) == "PZ 4/2026"

    def test_a_new_series_starts_at_one(self):
        assert next_number("KOR {n}/{yyyy}", USED, 2026) == "KOR 1/2026"

    def test_counter_restarts_at_a_year_boundary(self):
        """Nobody resets anything: last year's numbers simply do not match."""
        assert next_number("FV {n}/{yyyy}", USED, 2027) == "FV 1/2027"

    def test_ignores_numbers_from_other_years(self):
        assert next_number("FV {n}/{yyyy}", ["FV 99/2025"], 2026) == "FV 1/2026"

    def test_compares_numerically_not_lexically(self):
        """"9" sorts above "10" as text, which would reissue an existing number."""
        assert next_number("FV {n}/{yyyy}", ["FV 9/2026", "FV 10/2026"], 2026) == "FV 11/2026"

    def test_tolerates_surrounding_whitespace(self):
        assert next_number("FV {n}/{yyyy}", ["  FV 4/2026  "], 2026) == "FV 5/2026"

    def test_ignores_numbers_of_a_different_shape(self):
        assert next_number("FV {n}/{yyyy}", ["FV/2026/7", "INV-7"], 2026) == "FV 1/2026"

    def test_empty_history_starts_at_one(self):
        assert next_number("FV {n}/{yyyy}", [], 2026) == "FV 1/2026"

    def test_supports_month_and_two_digit_year(self):
        assert next_number("FV {n}/{mm}/{yy}", [], 2026, 8) == "FV 1/08/26"

    def test_rejects_a_template_without_a_counter(self):
        with pytest.raises(NumberingError, match=r"\{n\}"):
            next_number("FV /{yyyy}", USED, 2026)

    def test_rejects_a_template_with_two_counters(self):
        with pytest.raises(NumberingError, match="more than one"):
            next_number("FV {n}/{n}", USED, 2026)

    def test_literal_regex_characters_are_escaped(self):
        """A '.' in a prefix must not match any character."""
        assert next_number("F.V {n}/{yyyy}", ["FxV 5/2026"], 2026) == "F.V 1/2026"


class TestMatchesTemplate:
    def test_matches_its_own_output(self):
        number = next_number("FV HR/{yyyy}/{n:04d}", USED, 2026)
        assert matches_template("FV HR/{yyyy}/{n:04d}", number, 2026)

    def test_rejects_a_different_series(self):
        assert not matches_template("FV {n}/{yyyy}", "PZ 3/2026", 2026)

    def test_rejects_a_different_year(self):
        assert not matches_template("FV {n}/{yyyy}", "FV 3/2025", 2026)


class TestDiscoverSeries:
    def test_groups_by_shape(self):
        patterns = {s.pattern for s in discover_series(USED)}
        assert patterns == {"FV #/#", "FV HR/#/#", "PZ #/#"}

    def test_reports_the_latest_number_across_a_year_boundary(self):
        """Comparing the first digit run alone would call FV 12/2025 the latest."""
        fv = next(s for s in discover_series(USED) if s.pattern == "FV #/#")
        assert fv.last_number == "FV 10/2026"

    def test_counts_members(self):
        fv = next(s for s in discover_series(USED) if s.pattern == "FV #/#")
        assert fv.count == 4

    def test_orders_by_how_much_a_series_is_used(self):
        assert discover_series(USED)[0].pattern == "FV #/#"

    def test_ignores_blanks(self):
        assert discover_series(["", "   ", None]) == []  # type: ignore[list-item]

    def test_finds_a_series_this_tool_never_issued(self):
        """Numbering has no config, so a series from other software shows up."""
        found = discover_series(USED + ["ELISOFT/2026/00042"])
        assert any(s.pattern == "ELISOFT/#/#" for s in found)
