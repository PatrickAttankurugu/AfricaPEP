"""Remove duplicate rows from the PostgreSQL ``source_records`` table.

Until November 2026 the Neo4j to PostgreSQL sync inserted every SourceRecord
node on every run under a fresh random primary key, so the table grew by the
whole graph each sync: 29.7 million rows for 52 thousand profiles, and a
/stats COUNT(*) that took about 30 seconds. The sync is now idempotent (one
row per ``neo4j_id``), which stops NEW duplication but leaves the old copies
in place. This script removes them.

What it does when applied, inside one transaction:

- Builds a replacement table holding exactly one row per ``neo4j_id`` (rows
  with a NULL ``neo4j_id`` are all kept).
- Drops the bloated table and renames the replacement into its place, which
  returns the disk space to the operating system immediately. A plain DELETE
  would leave the space allocated until a VACUUM FULL.
- Recreates the primary key and indexes, and adds a unique index on
  ``neo4j_id`` so the table can never hold duplicates again.

The copies of a row are byte-identical apart from their random primary key,
so no provenance is lost: every distinct source node keeps its row.

The default is a report with no writes. Take a backup before applying, and
apply while the scraper container is idle (not on a Sunday between 02:00 and
07:00 UTC), because the swap takes an exclusive lock on the table.

Usage:
    python -m scripts.dedup_source_records            # report only
    python -m scripts.dedup_source_records --apply    # rewrite the table
"""
from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from africapep.database.postgres_client import get_db  # noqa: E402

_SWAP_STATEMENTS = [
    "LOCK TABLE source_records IN ACCESS EXCLUSIVE MODE",
    "CREATE TABLE source_records_dedup (LIKE source_records INCLUDING DEFAULTS)",
    # One arbitrary copy per neo4j_id. Grouping on the key and joining back by
    # ctid avoids sorting the wide rows (raw_text) of the whole table.
    """
    INSERT INTO source_records_dedup
    SELECT s.* FROM source_records s
    WHERE s.ctid IN (
        SELECT min(ctid) FROM source_records
        WHERE neo4j_id IS NOT NULL
        GROUP BY neo4j_id
    )
    """,
    "INSERT INTO source_records_dedup SELECT * FROM source_records WHERE neo4j_id IS NULL",
    "DROP TABLE source_records",
    "ALTER TABLE source_records_dedup RENAME TO source_records",
    "ALTER TABLE source_records ADD PRIMARY KEY (id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_source_neo4j_id ON source_records(neo4j_id)",
    "CREATE INDEX IF NOT EXISTS idx_source_neo4j_id ON source_records(neo4j_id)",
    "CREATE INDEX IF NOT EXISTS idx_source_country ON source_records(country)",
    "CREATE INDEX IF NOT EXISTS idx_source_scraped_at ON source_records(scraped_at)",
]


def report(db) -> dict:
    """Count rows, distinct sources and the copies that would be removed."""
    total = db.execute(text("SELECT COUNT(*) FROM source_records")).scalar() or 0
    distinct = db.execute(text(
        "SELECT COUNT(DISTINCT neo4j_id) FROM source_records WHERE neo4j_id IS NOT NULL"
    )).scalar() or 0
    without_id = db.execute(text(
        "SELECT COUNT(*) FROM source_records WHERE neo4j_id IS NULL"
    )).scalar() or 0
    size = db.execute(text(
        "SELECT pg_size_pretty(pg_total_relation_size('source_records'))"
    )).scalar()
    return {
        "total_rows": total,
        "distinct_sources": distinct,
        "rows_without_neo4j_id": without_id,
        "rows_to_remove": total - distinct - without_id,
        "table_size": size,
    }


def apply(db) -> None:
    """Swap in the deduplicated table. Runs in the caller's transaction."""
    for statement in _SWAP_STATEMENTS:
        db.execute(text(statement))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--apply", action="store_true",
                        help="rewrite the table (default: report only)")
    args = parser.parse_args(argv)

    with get_db() as db:
        before = report(db)
        print("source_records before:")
        for key, value in before.items():
            print(f"  {key}: {value}")

        if not args.apply:
            print("\nReport only. Re-run with --apply to remove the duplicate rows.")
            return 0
        if before["rows_to_remove"] == 0:
            print("\nNothing to remove.")
            return 0

        apply(db)
        after = report(db)
        if after["distinct_sources"] != before["distinct_sources"]:
            raise RuntimeError(
                "distinct source count changed during dedup "
                f"({before['distinct_sources']} -> {after['distinct_sources']}); rolling back"
            )
        print("\nsource_records after:")
        for key, value in after.items():
            print(f"  {key}: {value}")
    print("\nDone. Run ANALYZE source_records so /stats sees the new row estimate.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
