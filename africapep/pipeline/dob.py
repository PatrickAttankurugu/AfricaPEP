"""Date-of-birth agreement between a screening query and a stored profile.

Name matching alone cannot separate two people who share a name. A date of
birth is the standard second identifier in PEP screening: it confirms a hit
or marks it as a probable false positive.

Screening is recall-first, so a date of birth never hides a candidate by
default. It is reported in the match explanation and used to order results;
the caller decides whether to drop mismatches (``exclude_dob_mismatch``).
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional

EXACT = "exact"
YEAR = "year"
MISMATCH = "mismatch"
UNKNOWN = "unknown"

_DOB_PATTERN = re.compile(r"^(\d{4})(?:-(\d{2})-(\d{2}))?$")


def parse_query_dob(value: str) -> tuple[int, Optional[date]]:
    """Parse ``YYYY`` or ``YYYY-MM-DD`` into (year, full date or None).

    Raises ValueError for any other shape or an impossible date.
    """
    match = _DOB_PATTERN.match((value or "").strip())
    if not match:
        raise ValueError("date_of_birth must be YYYY or YYYY-MM-DD")
    year = int(match.group(1))
    if not 1800 <= year <= date.today().year:
        raise ValueError("date_of_birth year is out of range")
    if match.group(2) is None:
        return year, None
    return year, date(year, int(match.group(2)), int(match.group(3)))


def compare_dob(query: Optional[str], stored: Optional[str]) -> Optional[str]:
    """Classify agreement between a query DOB and a stored DOB.

    Returns None when the caller supplied no date of birth, otherwise one of
    ``exact``, ``year``, ``mismatch`` or ``unknown`` (profile has no DOB).

    Wikidata often knows only the year of birth and reports it as 1 January,
    so a stored ``YYYY-01-01`` cannot be told apart from a real New Year's
    Day birth. A shared year is therefore always at least a ``year`` match,
    never a mismatch.
    """
    if not query:
        return None
    if not stored:
        return UNKNOWN
    try:
        query_year, query_date = parse_query_dob(query)
        stored_year, stored_date = parse_query_dob(str(stored)[:10])
    except ValueError:
        return UNKNOWN
    if query_year != stored_year:
        return MISMATCH
    if query_date is not None and query_date == stored_date:
        return EXACT
    return YEAR


def dob_rank(dob_match: Optional[str]) -> int:
    """Sort rank for a result given its DOB agreement (lower sorts first).

    Policy: a full date-of-birth match is the strongest corroboration there
    is, so those results lead. A contradicted DOB is a probable false
    positive, so those trail. A year-only match and a profile with no DOB
    are both treated as neutral and ordered by name score: year agreement is
    weak evidence (many people share a birth year), and most missing DOBs
    are gaps in the source data, not signals about the person.
    """
    if dob_match == EXACT:
        return 0
    if dob_match == MISMATCH:
        return 2
    return 1
