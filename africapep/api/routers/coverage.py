"""GET /api/v1/coverage — per-country data quality and freshness.

Answers the questions a compliance user should ask before relying on a
"no match": how complete is this country, how fresh is it, and is anything
visibly wrong with it. The same figures back the project's own invariants
(every country has an active tier 1 PEP; active profiles list a position).
"""
import asyncio
import time as _time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import InterfaceError, OperationalError
import structlog

from africapep.api.routers.countries import COUNTRY_NAMES, REGIONS
from africapep.api.schemas import CountryCoverage, CoverageResponse
from africapep.database.postgres_client import get_db

log = structlog.get_logger()
router = APIRouter()

_COVERAGE_CACHE_TTL = 600  # 10 minutes
_coverage_cache: dict = {"data": None, "expires_at": 0.0}

# Thresholds behind the per-country flags.
LOW_COVERAGE_BELOW = 200          # profiles
ACTIVE_WITHOUT_POSITION_PCT = 5.0  # percent of active profiles
STALE_AFTER_DAYS = 14              # the scrape runs weekly

_COVERAGE_SQL = """
    SELECT nationality AS code,
           COUNT(*) AS total,
           COUNT(*) FILTER (WHERE is_active_pep) AS active,
           COUNT(*) FILTER (WHERE pep_tier = 1) AS tier_1,
           COUNT(*) FILTER (WHERE pep_tier = 2) AS tier_2,
           COUNT(*) FILTER (WHERE pep_tier = 3) AS tier_3,
           COUNT(*) FILTER (WHERE pep_tier = 1 AND is_active_pep) AS active_tier_1,
           COUNT(*) FILTER (WHERE date_of_birth IS NOT NULL) AS with_dob,
           COUNT(*) FILTER (
               WHERE is_active_pep
                 AND CASE WHEN jsonb_typeof(current_positions) = 'array'
                          THEN jsonb_array_length(current_positions)
                          ELSE 0 END = 0
           ) AS active_without_position,
           MAX(updated_at) AS last_updated
    FROM pep_profiles
    WHERE nationality IS NOT NULL
    GROUP BY nationality
"""

_LAST_SCRAPE_SQL = """
    SELECT status, finished_at, records_processed
    FROM scheduler_log
    WHERE job_name = 'run_wikidata_scraper'
    ORDER BY started_at DESC NULLS LAST
    LIMIT 1
"""


def _pct(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def country_flags(*, total: int, active_tier_1: int, active: int,
                  active_without_position: int, last_updated, now: datetime) -> list[str]:
    """Data-quality warnings for one country, most serious first."""
    if total == 0:
        return ["no_data"]
    flags = []
    if active_tier_1 == 0:
        flags.append("no_active_tier_1")
    if _pct(active_without_position, active) > ACTIVE_WITHOUT_POSITION_PCT:
        flags.append("active_without_position")
    if last_updated is not None and now - last_updated > timedelta(days=STALE_AFTER_DAYS):
        flags.append("stale")
    if total < LOW_COVERAGE_BELOW:
        flags.append("low_coverage")
    return flags


def _fetch_coverage():
    """Run the coverage queries synchronously (called via to_thread)."""
    with get_db() as db:
        rows = db.execute(text(_COVERAGE_SQL)).fetchall()
        scrape = db.execute(text(_LAST_SCRAPE_SQL)).fetchone()
    return rows, scrape


def build_coverage(rows, scrape, now: datetime) -> CoverageResponse:
    """Shape query rows into the response. Pure, so it is easy to test."""
    by_code = {row.code.strip().upper(): row for row in rows if row.code}

    countries = []
    for code, name in sorted(COUNTRY_NAMES.items(), key=lambda item: item[1]):
        row = by_code.get(code)
        total = row.total if row else 0
        active = row.active if row else 0
        active_tier_1 = row.active_tier_1 if row else 0
        active_without_position = row.active_without_position if row else 0
        last_updated = row.last_updated if row else None

        countries.append(CountryCoverage(
            code=code,
            name=name,
            region=REGIONS.get(code, "Unknown"),
            total_peps=total,
            active_peps=active,
            tier_1=row.tier_1 if row else 0,
            tier_2=row.tier_2 if row else 0,
            tier_3=row.tier_3 if row else 0,
            active_tier_1=active_tier_1,
            with_date_of_birth_pct=_pct(row.with_dob if row else 0, total),
            active_without_position_pct=_pct(active_without_position, active),
            last_updated=last_updated.isoformat() if last_updated else None,
            flags=country_flags(
                total=total, active_tier_1=active_tier_1, active=active,
                active_without_position=active_without_position,
                last_updated=last_updated, now=now,
            ),
        ))

    last_scrape = None
    if scrape is not None:
        last_scrape = {
            "status": scrape.status,
            "finished_at": scrape.finished_at.isoformat() if scrape.finished_at else None,
            "records_processed": scrape.records_processed,
        }

    return CoverageResponse(
        generated_at=now.isoformat(),
        total_countries=len(countries),
        countries_flagged=sum(1 for c in countries if c.flags),
        last_scrape=last_scrape,
        countries=countries,
    )


@router.get("/coverage", response_model=CoverageResponse)
async def get_coverage():
    """Per-country coverage, data quality and freshness.

    For each of the 54 countries: profile counts by tier, how many are
    active, the share with a known date of birth, and warning flags:

    - ``no_active_tier_1``: no sitting head of state, minister or top judge
    - ``active_without_position``: active profiles missing their position
    - ``stale``: not refreshed in the last 14 days
    - ``low_coverage``: fewer than 200 profiles
    - ``no_data``: no profiles at all

    Results are cached in-memory for 10 minutes.
    """
    now_mono = _time.monotonic()
    if _coverage_cache["data"] is not None and now_mono < _coverage_cache["expires_at"]:
        return _coverage_cache["data"]

    try:
        rows, scrape = await asyncio.to_thread(_fetch_coverage)
    except (OperationalError, InterfaceError) as e:
        log.error("coverage_db_unavailable", error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Database is temporarily unavailable. Please try again later.",
        )

    result = build_coverage(rows, scrape, datetime.now(timezone.utc))
    _coverage_cache["data"] = result
    _coverage_cache["expires_at"] = now_mono + _COVERAGE_CACHE_TTL
    return result
