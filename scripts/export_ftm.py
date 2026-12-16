"""Export the whole database in FollowTheMoney format.

Reads every Person from Neo4j with the positions they hold and their source
URLs, and writes newline-delimited FtM entities (Person, Position,
Occupancy). The file loads directly into the ``followthemoney`` CLI, Aleph
and the OpenSanctions tooling. Read-only: nothing is written to a database.

Usage:
    python -m scripts.export_ftm                          # africapep.ftm.json
    python -m scripts.export_ftm --out exports/2026-11.ftm.json
    python -m scripts.export_ftm --country GH --out ghana.ftm.json

Check the result with the reference implementation:
    pip install followthemoney
    ftm validate -i africapep.ftm.json > /dev/null
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from africapep.export.ftm import write_ftm_json  # noqa: E402

_PAGE_QUERY = """
MATCH (p:Person)
WHERE $country IS NULL OR p.nationality = $country
WITH p ORDER BY p.id SKIP $skip LIMIT $limit
RETURN p,
       [(p)-[hp:HELD_POSITION]->(pos:Position) | {position: pos, held: hp}] AS positions,
       [(p)-[:SOURCED_FROM]->(src:SourceRecord) | src.source_url] AS source_urls
"""


def record_to_profile(record: dict) -> dict:
    """Shape one Neo4j row like a ``/pep/{id}`` response."""
    person = record["p"]
    positions = []
    for item in record.get("positions") or []:
        pos = item.get("position")
        if not pos:
            continue
        held = item.get("held") or {}
        positions.append({
            "title": pos.get("title") or "",
            "institution": pos.get("institution") or "",
            "country": pos.get("country") or "",
            "branch": pos.get("branch") or "",
            # Term data lives on the relationship; the node is shared.
            "start_date": held.get("start_date"),
            "end_date": held.get("end_date"),
            "is_current": held.get("is_current"),
        })
    urls = sorted({u for u in record.get("source_urls") or [] if u})
    return {
        "id": person.get("id"),
        "full_name": person.get("full_name"),
        "aliases": person.get("name_variants") or [],
        "date_of_birth": person.get("date_of_birth"),
        "nationality": person.get("nationality"),
        "gender": person.get("gender"),
        "pep_tier": person.get("pep_tier"),
        "positions": positions,
        "sources": [{"source_url": u} for u in urls],
    }


def iter_profiles(client, country: str | None = None, page_size: int = 1000):
    """Yield every profile, one page of persons at a time."""
    skip = 0
    while True:
        rows = client.run(_PAGE_QUERY, {"skip": skip, "limit": page_size, "country": country})
        if not rows:
            return
        for row in rows:
            yield record_to_profile(row)
        skip += page_size


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", default="africapep.ftm.json", help="output file")
    parser.add_argument("--country", help="ISO 3166-1 alpha-2 code to export one country")
    parser.add_argument("--page-size", type=int, default=1000)
    args = parser.parse_args(argv)

    from africapep.database.neo4j_client import neo4j_client

    country = args.country.upper() if args.country else None
    with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
        count = write_ftm_json(iter_profiles(neo4j_client, country, args.page_size), handle)
    print(f"Wrote {count} FollowTheMoney entities to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
