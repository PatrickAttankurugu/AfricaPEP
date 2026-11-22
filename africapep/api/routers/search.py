"""GET /api/v1/search — full-text search with filters.
GET /api/v1/stats — database statistics.
"""

import asyncio
import time as _time
from urllib.parse import urlencode

from fastapi import APIRouter, Query, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, InterfaceError
import structlog

from africapep.api.schemas import (
    SearchResponse, SearchResultItem, PositionResponse, StatsResponse,
    tier_to_risk_level, country_flag,
)
from africapep.api.limits import limiter
from africapep.database.postgres_client import get_db

log = structlog.get_logger()
router = APIRouter()

# ── Simple in-memory TTL cache ──
_STATS_CACHE_TTL = 300  # 5 minutes
_stats_cache: dict = {"data": None, "expires_at": 0.0}


def _run_search(where_clause: str, count_sql: str, fetch_sql: str, params: dict):
    """Execute search queries synchronously (called via to_thread)."""
    with get_db() as db:
        total = db.execute(text(count_sql), params).scalar() or 0
        rows = db.execute(text(fetch_sql), params).fetchall()
    return total, rows


@router.get("/search", response_model=SearchResponse)
@limiter.limit("120/minute")
async def search_peps(
    request: Request,
    response: Response,
    q: str = Query(..., min_length=1, description="Search query"),
    country: str = Query(None, min_length=2, max_length=2),
    tier: int = Query(None, ge=1, le=3),
    active: bool = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
):
    """Full-text search with filters using PostgreSQL tsvector index."""
    offset = (page - 1) * limit

    # Build the query
    conditions = []
    params = {"limit": limit, "offset": offset}

    # Full-text search using tsvector
    if q:
        # Use plainto_tsquery for simple queries, websearch_to_tsquery for complex
        conditions.append(
            "(search_vector @@ plainto_tsquery('english', :query) "
            "OR full_name ILIKE :like_query "
            "OR :query = ANY(name_variants))"
        )
        params["query"] = q
        # Escape LIKE wildcards to prevent pattern injection
        escaped_q = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["like_query"] = f"%{escaped_q}%"

    if country:
        conditions.append("(nationality = :country OR country = :country)")
        params["country"] = country.upper()

    if tier is not None:
        conditions.append("pep_tier = :tier")
        params["tier"] = tier

    if active is not None:
        conditions.append("is_active_pep = :active")
        params["active"] = active

    where_clause = " AND ".join(conditions) if conditions else "TRUE"

    # Count total
    count_sql = f"SELECT COUNT(*) FROM pep_profiles WHERE {where_clause}"
    # Fetch results
    fetch_sql = f"""
        SELECT id, neo4j_id, full_name, name_variants, pep_tier,
               is_active_pep, nationality, current_positions
        FROM pep_profiles
        WHERE {where_clause}
        ORDER BY pep_tier ASC, full_name ASC
        LIMIT :limit OFFSET :offset
    """

    try:
        total, rows = await asyncio.to_thread(
            _run_search, where_clause, count_sql, fetch_sql, params
        )
        results = []
        for row in rows:
            positions = []
            if row.current_positions and isinstance(row.current_positions, list):
                for pos in row.current_positions:
                    positions.append(PositionResponse(
                        title=pos.get("title", ""),
                        institution=pos.get("institution", ""),
                        country=pos.get("country", ""),
                        flag=country_flag(pos.get("country", "")),
                        branch=pos.get("branch", ""),
                        is_current=True,
                    ))

            pep_tier = row.pep_tier or 2
            results.append(SearchResultItem(
                id=str(row.neo4j_id or row.id),
                full_name=row.full_name,
                pep_tier=pep_tier,
                risk_level=tier_to_risk_level(pep_tier),
                is_active=row.is_active_pep if row.is_active_pep is not None else True,
                nationality=row.nationality or "",
                flag=country_flag(row.nationality or ""),
                positions=positions,
            ))
    except (OperationalError, InterfaceError) as e:
        log.error("search_db_unavailable", query=q, error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Database is temporarily unavailable. Please try again later.",
        )

    # Add pagination headers (RFC 8288)
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Page"] = str(page)
    response.headers["X-Per-Page"] = str(limit)

    # Build Link header. The query string is URL-encoded: the raw value used
    # to be pasted in, so a query containing a space, "&" or ">" produced a
    # malformed header and links that pointed at a different search.
    total_pages = max(1, (total + limit - 1) // limit)  # at least one page
    base_url = "/api/v1/search"
    filters = {"q": q}
    if country:
        filters["country"] = country
    if tier is not None:
        filters["tier"] = tier
    if active is not None:
        filters["active"] = str(active).lower()

    def page_link(page_number: int, rel: str) -> str:
        query_string = urlencode({**filters, "page": page_number, "limit": limit})
        return f'<{base_url}?{query_string}>; rel="{rel}"'

    links = [page_link(1, "first"), page_link(total_pages, "last")]
    if page < total_pages:
        links.append(page_link(page + 1, "next"))
    if page > 1:
        links.append(page_link(page - 1, "prev"))

    response.headers["Link"] = ", ".join(links)

    return SearchResponse(
        query=q,
        total=total,
        page=page,
        limit=limit,
        results=results,
    )


def _count_source_records(db) -> int:
    """Row count of source_records, from the planner estimate when available.

    source_records holds tens of millions of rows, so an exact COUNT(*) takes
    about 30 seconds and made /stats time out. pg_class.reltuples is refreshed
    by autovacuum's ANALYZE and is close enough for a public statistic. It is
    -1 (or absent) when the table has never been analysed; fall back to an
    exact count then, which is cheap because such a table is new or small.
    """
    estimate = db.execute(text(
        "SELECT reltuples FROM pg_class WHERE oid = 'source_records'::regclass"
    )).scalar()
    if estimate is not None and estimate >= 0:
        return int(estimate)
    return db.execute(text("SELECT COUNT(*) FROM source_records")).scalar() or 0


def _run_stats():
    """Execute stats queries synchronously (called via to_thread)."""
    with get_db() as db:
        total = db.execute(text("SELECT COUNT(*) FROM pep_profiles")).scalar() or 0
        active = db.execute(text(
            "SELECT COUNT(*) FROM pep_profiles WHERE is_active_pep = true"
        )).scalar() or 0
        sources = _count_source_records(db)

        country_rows = db.execute(text(
            "SELECT COALESCE(nationality, 'XX') AS c, COUNT(*) AS n "
            "FROM pep_profiles GROUP BY nationality ORDER BY n DESC"
        )).fetchall()
        by_country = {row[0]: row[1] for row in country_rows}

        tier_rows = db.execute(text(
            "SELECT COALESCE(pep_tier, 0) AS t, COUNT(*) AS n "
            "FROM pep_profiles GROUP BY pep_tier ORDER BY t"
        )).fetchall()
        by_tier = {}
        for row in tier_rows:
            t = row[0]
            nn = row[1]
            key = f"tier_{t}" if t else "unclassified"
            by_tier[key] = nn

        last = db.execute(text(
            "SELECT MAX(updated_at) FROM pep_profiles"
        )).scalar()

    return total, active, sources, by_country, by_tier, last


@router.get("/stats", response_model=StatsResponse)
async def get_stats():
    """Database statistics: total PEPs, by country, by tier, sources count.

    Results are cached in-memory for 5 minutes to avoid repeated heavy queries.
    """
    now = _time.monotonic()
    if _stats_cache["data"] is not None and now < _stats_cache["expires_at"]:
        return _stats_cache["data"]

    try:
        total, active, sources, by_country, by_tier, last = await asyncio.to_thread(
            _run_stats
        )
    except (OperationalError, InterfaceError) as e:
        log.error("stats_db_unavailable", error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Database is temporarily unavailable. Please try again later.",
        )

    result = StatsResponse(
        total_peps=total,
        by_country=by_country,
        by_tier=by_tier,
        last_updated=last.isoformat() if last else None,
        sources_count=sources,
        active_peps=active,
    )

    _stats_cache["data"] = result
    _stats_cache["expires_at"] = now + _STATS_CACHE_TTL

    return result
