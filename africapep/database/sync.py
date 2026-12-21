"""Sync Neo4j graph data to PostgreSQL search index."""
import json
import uuid as uuid_mod
from datetime import datetime, timedelta, timezone
from sqlalchemy import text
import structlog

from africapep.database.neo4j_client import neo4j_client
from africapep.database.postgres_client import get_db

log = structlog.get_logger()

# How far behind the newest mirrored scrape the source sync re-reads. Source
# nodes are stamped with the time their country was scraped, not the time
# they were written, and one run's nodes are written in batches that are not
# in scrape-time order. A sync that ran while a scrape was still writing
# would otherwise move the watermark past nodes not yet written and skip them
# for good. Re-reading a window longer than any scrape run closes that gap;
# the upsert is idempotent, so the overlap only costs repeated updates.
_SOURCE_SYNC_OVERLAP = timedelta(hours=36)

# Namespace UUID for generating deterministic IDs from neo4j_id
_NAMESPACE = uuid_mod.UUID("a3bb189e-8bf9-3888-9912-ace4e6543002")


def _deterministic_id(neo4j_id: str) -> str:
    """Generate a stable UUID from a neo4j_id so IDs don't change on re-sync."""
    return str(uuid_mod.uuid5(_NAMESPACE, neo4j_id))


def sync_all():
    """Pull all Person nodes from Neo4j and upsert into pep_profiles."""
    query = """
    MATCH (p:Person)
    OPTIONAL MATCH (p)-[hp:HELD_POSITION]->(pos:Position)
    WHERE hp.is_current = true
    WITH p, collect(DISTINCT {
        title: pos.title,
        institution: pos.institution,
        country: pos.country,
        branch: pos.branch
    }) AS current_positions
    RETURN p.id AS id, p.full_name AS full_name,
           p.name_variants AS name_variants,
           p.date_of_birth AS date_of_birth,
           p.nationality AS nationality,
           p.pep_tier AS pep_tier,
           p.is_active_pep AS is_active_pep,
           current_positions
    """
    persons = neo4j_client.run(query)
    synced = 0

    with get_db() as db:
        for person in persons:
            neo4j_id = person["id"]
            full_name = (person["full_name"] or "")[:255]
            name_variants = person.get("name_variants") or []

            # Skip junk records (scraper artifacts with extremely long names)
            if len(person.get("full_name") or "") > 200:
                log.warning("sync_skip_long_name", neo4j_id=neo4j_id,
                            name_len=len(person["full_name"]))
                continue
            dob = person.get("date_of_birth")
            nationality = person.get("nationality")
            pep_tier = person.get("pep_tier")
            is_active = person.get("is_active_pep", True)
            positions = person.get("current_positions") or []

            # Filter out empty position dicts, then drop duplicates while
            # keeping order (duplicate Position nodes existed in the graph
            # before ids became content-derived).
            positions = [p for p in positions if p.get("title")]
            seen_positions = set()
            unique_positions = []
            for p in positions:
                key = (p.get("title"), p.get("institution"),
                       p.get("country"), p.get("branch"))
                if key not in seen_positions:
                    seen_positions.add(key)
                    unique_positions.append(p)
            positions = unique_positions

            # The stored flag comes from the latest scrape run alone, while
            # HELD_POSITION relationships accumulate across runs. A person who
            # holds a current office is active whatever that run concluded.
            is_active = bool(is_active) or bool(positions)

            now = datetime.now(timezone.utc).isoformat()
            db.execute(text("""
                INSERT INTO pep_profiles
                    (id, neo4j_id, full_name, name_variants, date_of_birth,
                     nationality, pep_tier, is_active_pep, current_positions,
                     country, first_seen, last_seen, updated_at)
                VALUES
                    (:id, :neo4j_id, :full_name, :name_variants, :dob,
                     :nationality, :pep_tier, :is_active, CAST(:positions AS jsonb),
                     :country, :now, :now, :now)
                ON CONFLICT (neo4j_id) DO UPDATE SET
                    full_name = EXCLUDED.full_name,
                    name_variants = EXCLUDED.name_variants,
                    date_of_birth = EXCLUDED.date_of_birth,
                    nationality = EXCLUDED.nationality,
                    pep_tier = EXCLUDED.pep_tier,
                    is_active_pep = EXCLUDED.is_active_pep,
                    current_positions = EXCLUDED.current_positions,
                    country = EXCLUDED.country,
                    last_seen = EXCLUDED.last_seen,
                    updated_at = EXCLUDED.updated_at
            """), {
                "id": _deterministic_id(neo4j_id),
                "neo4j_id": neo4j_id,
                "full_name": full_name,
                "name_variants": list(name_variants) if name_variants else [],
                "dob": _parse_date(dob),
                "nationality": nationality,
                "pep_tier": pep_tier,
                "is_active": is_active,
                "positions": json.dumps(positions),
                "country": nationality,
                "now": now,
            })
            synced += 1

    sources_synced = _sync_sources()

    log.info("sync_complete", persons_synced=synced, sources_synced=sources_synced)
    return synced


def _sync_sources() -> int:
    """Mirror SourceRecord nodes into Postgres, one row per node.

    Idempotent and incremental. The previous version inserted every node on
    every run under a fresh uuid4 primary key, so ``ON CONFLICT DO NOTHING``
    never fired and the table grew by the whole graph each sync (29.7 million
    rows for 48,000+ profiles by November 2026).

    Only nodes scraped since shortly before the newest row already mirrored
    are read (see ``_SOURCE_SYNC_OVERLAP``), so a routine sync touches one
    scrape run's worth of nodes. Each is updated
    in place when its row exists and inserted under a deterministic id when it
    does not. No unique constraint is required, so this is safe on a table
    that still holds historical duplicates.
    """
    with get_db() as db:
        watermark = db.execute(text(
            "SELECT MAX(scraped_at) FROM source_records"
        )).scalar()

    query = "MATCH (s:SourceRecord)"
    params = None
    if watermark:
        query += " WHERE s.scraped_at >= datetime($since)"
        params = {"since": (watermark - _SOURCE_SYNC_OVERLAP).isoformat()}
    query += """
        RETURN s.id AS id, s.source_url AS source_url,
               s.source_type AS source_type, s.country AS country,
               s.scraped_at AS scraped_at, s.raw_text AS raw_text
    """
    sources = neo4j_client.run(query, params) if params else neo4j_client.run(query)

    with get_db() as db:
        for src in sources:
            row = {
                "id": _deterministic_id(src["id"]),
                "neo4j_id": src["id"],
                "url": src.get("source_url"),
                "type": src.get("source_type"),
                "country": src.get("country"),
                "scraped": str(src.get("scraped_at")) if src.get("scraped_at") else None,
                "text": (src.get("raw_text") or "")[:10000],
            }
            updated = db.execute(text("""
                UPDATE source_records
                SET source_url = :url, source_type = :type, country = :country,
                    scraped_at = CAST(:scraped AS timestamptz), raw_text = :text
                WHERE neo4j_id = :neo4j_id
            """), row)
            if updated.rowcount == 0:
                db.execute(text("""
                    INSERT INTO source_records
                        (id, neo4j_id, source_url, source_type, country, scraped_at, raw_text)
                    VALUES
                        (CAST(:id AS uuid), :neo4j_id, :url, :type, :country,
                         CAST(:scraped AS timestamptz), :text)
                """), row)

    return len(sources)


def _parse_date(dob):
    """Parse a date value into a string suitable for PostgreSQL DATE column."""
    if not dob:
        return None
    dob_str = str(dob)
    # Try common date formats
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(dob_str.split("T")[0].split(" ")[0], fmt).date().isoformat()
        except (ValueError, IndexError):
            continue
    return None
