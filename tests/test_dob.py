"""Date-of-birth agreement used to confirm or question a screening match."""
import pytest

from africapep.pipeline.dob import compare_dob, dob_rank, parse_query_dob


class TestParse:
    def test_full_date_and_year(self):
        year, full = parse_query_dob("1965-03-12")
        assert (year, full.isoformat()) == (1965, "1965-03-12")
        assert parse_query_dob("1965") == (1965, None)

    @pytest.mark.parametrize("bad", ["", "65", "1965-3-12", "12-03-1965",
                                     "1965-02-30", "1700", "3000"])
    def test_rejects_bad_input(self, bad):
        with pytest.raises(ValueError):
            parse_query_dob(bad)


class TestCompare:
    def test_no_query_dob_means_no_verdict(self):
        assert compare_dob(None, "1965-03-12") is None
        assert compare_dob("", "1965-03-12") is None

    def test_profile_without_dob_is_unknown(self):
        assert compare_dob("1965-03-12", None) == "unknown"

    def test_exact(self):
        assert compare_dob("1965-03-12", "1965-03-12") == "exact"

    def test_same_year_different_day_is_year_not_mismatch(self):
        """Wikidata stores year-only births as 1 January."""
        assert compare_dob("1965-03-12", "1965-01-01") == "year"
        assert compare_dob("1965", "1965-03-12") == "year"

    def test_different_year_is_mismatch(self):
        assert compare_dob("1965-03-12", "1988-03-12") == "mismatch"
        assert compare_dob("1965", "1966-01-01") == "mismatch"

    def test_unparseable_stored_value_is_unknown(self):
        assert compare_dob("1965-03-12", "circa 1965") == "unknown"

    def test_stored_datetime_string_is_handled(self):
        assert compare_dob("1965-03-12", "1965-03-12T00:00:00Z") == "exact"


class TestRank:
    def test_order(self):
        ranked = sorted(["mismatch", "unknown", "exact", "year", None], key=dob_rank)
        assert ranked[0] == "exact"
        assert ranked[-1] == "mismatch"
        assert dob_rank("year") == dob_rank("unknown") == dob_rank(None)
