"""POST /api/v1/screen: fuzzy name screening against PEP database.
POST /api/v1/screen/batch: batch screening for multiple names.
"""
import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, InterfaceError
from africapep.pipeline.dob import MISMATCH, compare_dob, dob_rank
from africapep.pipeline.scoring import screening_components
import structlog

from africapep.api.schemas import (
    ScreeningRequest, ScreeningResponse, MatchResult,
    PositionResponse, MatchExplanation,
    BatchScreeningRequest, BatchScreeningResponse, BatchScreeningResultItem,
    tier_to_risk_level, country_flag,
)
from africapep.api.limits import limiter
from africapep.config import settings
from africapep.database.postgres_client import get_db

log = structlog.get_logger()


def _maybe_hash_name(name: str) -> str:
    """Hash the query name for GDPR compliance if configured."""
    if settings.hash_screening_queries:
        return hashlib.sha256(name.encode()).hexdigest()
    return name


router = APIRouter()


@router.post("/screen", response_model=ScreeningResponse)
@limiter.limit("60/minute")
async def screen_name(body: ScreeningRequest, request: Request):
    """Screen a name against the PEP database using fuzzy matching.

    Uses PostgreSQL pg_trgm similarity for initial candidate retrieval,
    then re-ranks with the best of orthographic and phonetic similarity.

    Supply ``date_of_birth`` to have each match marked as confirmed
    (``exact``), plausible (``year``), contradicted (``mismatch``) or
    unverifiable (``unknown``) in ``explanation.dob_match``.

    Rate limit: 60 requests per minute.
    """
    if not body.name or not body.name.strip():
        return JSONResponse(
            status_code=400,
            content={"detail": "Name field cannot be empty or whitespace.", "code": "INVALID_INPUT"},
        )

    screening_id = str(uuid.uuid4())
    screened_at = datetime.now(timezone.utc).isoformat()

    try:
        matches = await asyncio.to_thread(
            _find_matches, body.name, body.country, body.threshold,
            body.date_of_birth, body.exclude_dob_mismatch,
        )
    except (OperationalError, InterfaceError) as e:
        log.error("screening_db_unavailable", query=_maybe_hash_name(body.name), error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Database is temporarily unavailable. Please try again later.",
        )
    except Exception as e:
        log.error("screening_failed", query=_maybe_hash_name(body.name), error=str(e))
        raise HTTPException(status_code=500, detail="Screening failed")

    # Log the screening (non-critical, don't fail if this errors)
    await asyncio.to_thread(_log_screening, screening_id, body.name, matches)

    return ScreeningResponse(
        query=body.name,
        threshold=body.threshold,
        total_matches=len(matches),
        matches=matches,
        screening_id=screening_id,
        screened_at=screened_at,
    )


@router.post("/screen/batch", response_model=BatchScreeningResponse)
@limiter.limit("20/minute")
async def screen_batch(body: BatchScreeningRequest, request: Request):
    """Screen multiple names against the PEP database in a single request.

    Accepts up to 50 names per batch. Returns an array of screening results.

    Rate limit: 20 requests per minute.
    """
    results = []
    total_matches = 0
    failed_queries = 0

    for entry in body.names:
        screening_id = str(uuid.uuid4())
        status, error = "ok", None

        try:
            matches = await asyncio.to_thread(
                _find_matches, entry.name, entry.country, body.threshold,
                entry.date_of_birth, body.exclude_dob_mismatch,
            )
        except (OperationalError, InterfaceError) as e:
            log.error("batch_screening_db_unavailable",
                      query=_maybe_hash_name(entry.name), error=str(e))
            raise HTTPException(
                status_code=503,
                detail="Database is temporarily unavailable. Please try again later.",
            )
        except Exception as e:
            log.error("batch_screening_failed",
                      query=_maybe_hash_name(entry.name), error=str(e))
            # One bad name does not fail the batch, but it must not read as a
            # clear result either. An empty match list with no marker is
            # indistinguishable from "screened, no PEP found", which is the
            # most dangerous thing a screening API can say by accident.
            matches = []
            status, error = "error", "Screening failed for this name. Screen it again."
            failed_queries += 1

        total_matches += len(matches)

        if status == "ok":
            # Log each screening (non-critical)
            await asyncio.to_thread(_log_screening, screening_id, entry.name, matches)

        results.append(BatchScreeningResultItem(
            query_name=entry.name,
            match_count=len(matches),
            matches=matches,
            status=status,
            error=error,
        ))

    batch_screening_id = str(uuid.uuid4())
    batch_screened_at = datetime.now(timezone.utc).isoformat()

    return BatchScreeningResponse(
        results=results,
        total_queries=len(body.names),
        total_matches=total_matches,
        failed_queries=failed_queries,
        screening_id=batch_screening_id,
        screened_at=batch_screened_at,
        threshold=body.threshold,
    )


def _find_matches(query_name: str, country: str = None,
                  threshold: float = 0.75, date_of_birth: str = None,
                  exclude_dob_mismatch: bool = False) -> list[MatchResult]:
    """Query PostgreSQL for candidate matches, then re-rank with rapidfuzz."""

    # Candidates: trigram-similar primary names, plus any profile carrying the
    # query as an exact alias. Without the alias arm, a person whose stored
    # variant equals the query was never retrieved when their primary name
    # shared too few trigrams with it.
    sql = """
        SELECT id, neo4j_id, full_name, name_variants, date_of_birth,
               nationality, pep_tier, is_active_pep, current_positions,
               first_seen, last_seen,
               similarity(full_name, :query) AS trgm_score,
               (name_variants @> ARRAY[CAST(:query AS text)]) AS alias_hit
        FROM pep_profiles
        WHERE (similarity(full_name, :query) > :min_sim
               OR name_variants @> ARRAY[CAST(:query AS text)])
    """
    params = {"query": query_name, "min_sim": max(0.1, threshold - 0.3)}

    if country:
        sql += " AND (nationality = :country OR country = :country)"
        params["country"] = country.upper()

    sql += " ORDER BY alias_hit DESC, trgm_score DESC LIMIT 50"

    matches = []
    coverage: dict[str, float] = {}

    with get_db() as db:
        result = db.execute(text(sql), params)
        rows = result.fetchall()

        for row in rows:
            # Re-rank recall-first: best of a token-aligned score and a
            # phonetic score, so transliteration and spelling variants in the
            # candidate set surface for review. NOTE: the pg_trgm pre-filter
            # above still gates which rows reach this re-rank; a purely
            # phonetic match with low trigram overlap may never appear here.
            # Widening candidate retrieval (phonetic index) is deferred.
            best_components = screening_components(query_name, row.full_name)
            primary_score = best_components.best
            best_score = primary_score
            matched_variant = None

            # Also check against name variants
            aliases = []
            if row.name_variants:
                for variant in row.name_variants:
                    aliases.append(variant)
                    components = screening_components(query_name, variant)
                    if (components.best, components.coverage) > (best_score, best_components.coverage):
                        best_score = components.best
                        best_components = components
                        matched_variant = variant

            if best_score < threshold:
                continue

            dob = str(row.date_of_birth) if row.date_of_birth else None
            dob_match = compare_dob(date_of_birth, dob)
            if exclude_dob_mismatch and dob_match == MISMATCH:
                continue

            pep_tier = row.pep_tier or 2
            is_active = row.is_active_pep if row.is_active_pep is not None else True

            # Parse positions from JSONB
            positions = []
            if row.current_positions:
                for pos in (row.current_positions if isinstance(row.current_positions, list) else []):
                    positions.append(PositionResponse(
                        title=pos.get("title", ""),
                        institution=pos.get("institution", ""),
                        country=pos.get("country", ""),
                        flag=country_flag(pos.get("country", "")),
                        branch=pos.get("branch", ""),
                        is_current=True,
                    ))

            # Build match explanation
            explanation = MatchExplanation(
                name_similarity=round(primary_score, 4),
                best_variant_score=round(best_score, 4),
                method="token_aligned_phonetic_best",
                matched_variant=matched_variant,
                orthographic=round(best_components.token, 4),
                phonetic=round(best_components.phonetic, 4),
                dob_match=dob_match,
            )

            # Format dates
            first_seen = row.first_seen.isoformat() if hasattr(row, 'first_seen') and row.first_seen else None
            last_seen = row.last_seen.isoformat() if hasattr(row, 'last_seen') and row.last_seen else None

            coverage[str(row.neo4j_id or row.id)] = best_components.coverage
            matches.append(MatchResult(
                pep_id=str(row.neo4j_id or row.id),
                matched_name=row.full_name,
                match_score=round(best_score, 4),
                match=best_score >= threshold,
                pep_tier=pep_tier,
                risk_level=tier_to_risk_level(pep_tier),
                is_active=is_active,
                nationality=row.nationality or "",
                flag=country_flag(row.nationality or ""),
                date_of_birth=dob,
                aliases=aliases,
                positions=positions,
                sources=[],
                datasets=["africapep-wikidata"],
                first_seen=first_seen,
                last_seen=last_seen,
                explanation=explanation,
            ))

    # Date-of-birth agreement first (when a DOB was supplied), then score,
    # then how much of the stored name the query accounts for.
    matches.sort(key=lambda m: (dob_rank(m.explanation.dob_match), -m.match_score,
                                -coverage.get(m.pep_id, 0.0)))
    return matches[:20]


def _log_screening(screening_id: str, query_name: str, matches: list[MatchResult]):
    """Log screening query and results to screening_log table.

    If HASH_SCREENING_QUERIES is enabled, the query name is SHA-256 hashed
    before storage for GDPR compliance.
    """
    try:
        with get_db() as db:
            db.execute(text("""
                INSERT INTO screening_log (id, query_name, query_date, match_count, top_match_score, results)
                VALUES (:id, :name, NOW(), :count, :top_score, CAST(:results AS jsonb))
            """), {
                "id": screening_id,
                "name": _maybe_hash_name(query_name),
                "count": len(matches),
                "top_score": matches[0].match_score if matches else 0.0,
                "results": json.dumps([m.model_dump() for m in matches[:5]], default=str),
            })
    except Exception as e:
        log.error("screening_log_failed", error=str(e))
