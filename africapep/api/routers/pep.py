"""GET /api/v1/pep/{id}: full PEP profile retrieval.
GET /api/v1/pep/{id}/ftm: the same profile as FollowTheMoney entities.
"""
import asyncio

from fastapi import APIRouter, HTTPException, Request
import structlog

from africapep.api.schemas import (
    PepProfileResponse, PositionResponse, SourceResponse,
    tier_to_risk_level, country_flag
)
from africapep.api.limits import limiter
from africapep.export.ftm import profile_to_entities
from africapep.database.neo4j_client import neo4j_client

log = structlog.get_logger()
router = APIRouter()


def collapse_sources(sources) -> list[SourceResponse]:
    """One entry per (source_url, source_type), newest scrape first.

    The graph still holds one SourceRecord node per row per weekly scrape
    from before source ids became content-derived, so a long-standing profile
    returned dozens of identical sources. Each distinct source is listed
    once, with the most recent time it was confirmed.
    """
    latest: dict[tuple[str, str], SourceResponse] = {}
    for src in sources or []:
        if not src:
            continue
        scraped_at = str(src.get("scraped_at")) if src.get("scraped_at") else None
        key = (src.get("source_url") or "", src.get("source_type") or "")
        kept = latest.get(key)
        if kept is None or (scraped_at or "") > (kept.scraped_at or ""):
            latest[key] = SourceResponse(
                source_url=key[0],
                source_type=key[1],
                country=src.get("country") or "",
                scraped_at=scraped_at,
            )
    return sorted(latest.values(), key=lambda s: s.scraped_at or "", reverse=True)


@router.get("/pep/{pep_id}", response_model=PepProfileResponse)
@limiter.limit("120/minute")
async def get_pep_profile(request: Request, pep_id: str):
    """Get full PEP profile including all positions, sources, and name variants."""
    return await _load_profile(pep_id)


@router.get("/pep/{pep_id}/ftm")
@limiter.limit("120/minute")
async def get_pep_ftm(request: Request, pep_id: str):
    """The profile as FollowTheMoney entities (Person, Position, Occupancy).

    The format used by OpenSanctions and Aleph. A person with a Wikidata item
    is identified by the bare QID, the same convention OpenSanctions uses.
    """
    profile = await _load_profile(pep_id)
    return {"entities": profile_to_entities(profile.model_dump())}


async def _load_profile(pep_id: str) -> PepProfileResponse:
    results = await asyncio.to_thread(neo4j_client.get_person, pep_id)

    if not results:
        raise HTTPException(status_code=404, detail="PEP not found")

    record = results[0]
    person = record["p"]

    # Build positions list
    positions = []
    for pos_data in record.get("positions", []):
        pos = pos_data.get("position")
        if pos:
            held = pos_data.get("held", {}) or {}
            # Term dates and current status belong to the HELD_POSITION
            # relationship only. Position nodes are shared across holders
            # (content-derived ids), so anything on the node is some other
            # holder's term: falling back to it gave the sitting King of
            # Morocco his grandfather's 1961 end date.
            start = held.get("start_date")
            end = held.get("end_date")
            is_current = held.get("is_current")
            positions.append(PositionResponse(
                title=pos.get("title") or "",
                institution=pos.get("institution") or "",
                country=pos.get("country") or "",
                flag=country_flag(pos.get("country") or ""),
                branch=pos.get("branch") or "",
                start_date=str(start) if start else None,
                end_date=str(end) if end else None,
                is_current=bool(is_current) if is_current is not None else end is None,
            ))

    # Current positions first, then most recently ended.
    positions.sort(key=lambda p: (p.is_current, p.end_date or ""), reverse=True)

    sources = collapse_sources(record.get("sources", []))

    # A null property comes back as None, which .get(key, default) does not
    # replace; None then failed response validation with a 500.
    pep_tier = person.get("pep_tier") or 2

    # A current office makes a person active whatever the stored flag says:
    # the flag comes from one scrape run, positions accumulate across runs.
    is_active = person.get("is_active_pep")
    if any(p.is_current for p in positions):
        is_active = True
    return PepProfileResponse(
        id=person.get("id") or pep_id,
        full_name=person.get("full_name") or "",
        aliases=person.get("name_variants") or [],
        date_of_birth=str(person.get("date_of_birth")) if person.get("date_of_birth") else None,
        nationality=person.get("nationality") or "",
        flag=country_flag(person.get("nationality") or ""),
        gender=person.get("gender") or "",
        pep_tier=pep_tier,
        risk_level=tier_to_risk_level(pep_tier),
        is_active_pep=bool(is_active) if is_active is not None else True,
        positions=positions,
        sources=sources,
    )
