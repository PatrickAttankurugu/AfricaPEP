"""Deduplicate existing Person nodes in Neo4j.

Finds Person nodes with the same full_name + nationality, merges their
positions, sources, and name_variants into one primary node, then deletes the
duplicates.

Identity guard (December 2026): a shared name is not proof of one person.
A group holding two or more distinct Wikidata QIDs (node ids ``wd:Q...``) is
skipped and reported, never merged. When a group holds exactly one QID node,
that node is the primary, so the QID-derived id survives. Only groups with no
QID node fall back to "most HELD_POSITION relationships wins".

The default is a dry run that reports the plan with no writes.

Usage:
    python -m scripts.dedup_neo4j            # dry run (report only)
    python -m scripts.dedup_neo4j --apply    # merge and delete
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def plan_group(nodes: list[tuple[str, int]]) -> tuple[str, list[str]] | None:
    """Choose the primary and the nodes to fold into it, or None to skip.

    ``nodes`` is a list of (node id, HELD_POSITION count) for one name group.
    """
    ids = list(dict.fromkeys(pid for pid, _ in nodes))
    if len(ids) < 2:
        return None
    qids = [pid for pid in ids if pid.startswith("wd:")]
    if len(qids) > 1:
        return None
    if qids:
        primary = qids[0]
    else:
        counts = dict(nodes)
        primary = max(ids, key=lambda pid: counts[pid])
    return primary, [pid for pid in ids if pid != primary]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--apply", action="store_true",
                        help="merge and delete (default: report only)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None):
    from neo4j import GraphDatabase

    from africapep.config import settings

    args = parse_args(argv)
    driver = GraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_user, settings.neo4j_password),
    )

    with driver.session() as session:
        # Step 1: Find duplicate groups (same full_name + nationality)
        dupes = session.run("""
            MATCH (p:Person)
            WITH p.full_name AS name, p.nationality AS nat, collect(p) AS nodes
            WHERE size(nodes) > 1
            RETURN name, nat, [n IN nodes | n.id] AS ids, size(nodes) AS count
            ORDER BY count DESC
        """)
        dupe_groups = list(dupes)
        print(f"Found {len(dupe_groups)} duplicate groups")
        skipped = 0

        for group in dupe_groups:
            name = group["name"]
            ids = group["ids"]
            print(f"  Group {group['count']}x '{name}' ({group['nat']})")

            # Position counts decide the primary only when no node has a QID
            counts = session.run("""
                UNWIND $ids AS pid
                MATCH (p:Person {id: pid})
                OPTIONAL MATCH (p)-[:HELD_POSITION]->(pos)
                RETURN pid, count(pos) AS pos_count
                ORDER BY pos_count DESC
            """, {"ids": ids})
            plan = plan_group([(c["pid"], c["pos_count"]) for c in counts])
            if plan is None:
                print("    Skipped: distinct Wikidata QIDs (different people) "
                      "or nothing to merge")
                skipped += 1
                continue
            primary_id, secondary_ids = plan

            print(f"    Primary: {primary_id}  folding in: {secondary_ids}")
            if not args.apply:
                continue

            # Step 2: Merge name_variants from secondaries into primary
            session.run("""
                MATCH (primary:Person {id: $primary_id})
                UNWIND $secondary_ids AS sid
                MATCH (s:Person {id: sid})
                WITH primary, s,
                     [v IN s.name_variants WHERE NOT v IN primary.name_variants] AS new_variants
                SET primary.name_variants = primary.name_variants + new_variants
                WITH primary, s
                SET primary.date_of_birth = coalesce(primary.date_of_birth, s.date_of_birth)
            """, {"primary_id": primary_id, "secondary_ids": secondary_ids})

            # Step 3: Move HELD_POSITION relationships
            session.run("""
                UNWIND $secondary_ids AS sid
                MATCH (s:Person {id: sid})-[r:HELD_POSITION]->(pos:Position)
                MATCH (primary:Person {id: $primary_id})
                WHERE NOT (primary)-[:HELD_POSITION]->(pos)
                MERGE (primary)-[:HELD_POSITION]->(pos)
                DELETE r
            """, {"primary_id": primary_id, "secondary_ids": secondary_ids})

            # Step 4: Move SOURCED_FROM relationships
            session.run("""
                UNWIND $secondary_ids AS sid
                MATCH (s:Person {id: sid})-[r:SOURCED_FROM]->(src:SourceRecord)
                MATCH (primary:Person {id: $primary_id})
                WHERE NOT (primary)-[:SOURCED_FROM]->(src)
                MERGE (primary)-[:SOURCED_FROM]->(src)
                DELETE r
            """, {"primary_id": primary_id, "secondary_ids": secondary_ids})

            # Step 5: Move CITIZEN_OF relationships
            session.run("""
                UNWIND $secondary_ids AS sid
                MATCH (s:Person {id: sid})-[r:CITIZEN_OF]->(c:Country)
                MATCH (primary:Person {id: $primary_id})
                WHERE NOT (primary)-[:CITIZEN_OF]->(c)
                MERGE (primary)-[:CITIZEN_OF]->(c)
                DELETE r
            """, {"primary_id": primary_id, "secondary_ids": secondary_ids})

            # Step 6: Move any FAMILY_OF / ASSOCIATED_WITH relationships
            session.run("""
                UNWIND $secondary_ids AS sid
                MATCH (s:Person {id: sid})-[r]->(target)
                WHERE type(r) IN ['FAMILY_OF', 'ASSOCIATED_WITH']
                MATCH (primary:Person {id: $primary_id})
                WITH primary, r, target, type(r) AS rtype
                CALL {
                    WITH primary, target, rtype
                    WITH primary, target, rtype
                    WHERE rtype = 'FAMILY_OF'
                    MERGE (primary)-[:FAMILY_OF]->(target)
                }
                DELETE r
            """, {"primary_id": primary_id, "secondary_ids": secondary_ids})

            # Step 7: Delete remaining relationships and secondary nodes
            session.run("""
                UNWIND $secondary_ids AS sid
                MATCH (s:Person {id: sid})
                DETACH DELETE s
            """, {"secondary_ids": secondary_ids})

            print(f"    Deleted {len(secondary_ids)} duplicate(s)")

        # Summary
        print(f"\nSkipped {skipped} group(s) by the identity guard.")
        if not args.apply:
            print("Dry run. Re-run with --apply to merge.")
        total = session.run("MATCH (p:Person) RETURN count(p) AS count")
        print(f"\nTotal Person nodes after dedup: {total.single()['count']}")

    driver.close()
    print("Done.")


if __name__ == "__main__":
    main()
