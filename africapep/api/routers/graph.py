"""GET /api/v1/pep/{id}/graph — relationship graph for D3.js/vis.js rendering."""
import asyncio

from fastapi import APIRouter, HTTPException, Request
import structlog

from africapep.api.schemas import GraphResponse, GraphNode, GraphEdge
from africapep.api.limits import limiter
from africapep.database.neo4j_client import neo4j_client

log = structlog.get_logger()
router = APIRouter()


@router.get("/pep/{pep_id}/graph", response_model=GraphResponse)
@limiter.limit("120/minute")
async def get_pep_graph(request: Request, pep_id: str):
    """Get person + all connected nodes as JSON graph suitable for D3.js/vis.js.

    Returns nodes (person, positions, organisations, family, associates)
    and edges (relationships between them).
    """
    # Each neighbourhood is collected independently with a pattern
    # comprehension. Six chained OPTIONAL MATCHes multiplied the row count
    # (positions x family x associates x sources) before DISTINCT, and the
    # source nodes were fetched but never used.
    query = """
    MATCH (p:Person {id: $id})
    RETURN p,
           [(p)-[r1:HELD_POSITION]->(pos:Position) |
               {pos: pos, held: r1,
                org: head([(pos)-[:AT_ORGANISATION]->(o:Organisation) | o])}
           ] AS positions,
           [(p)-[r2:FAMILY_OF]->(fam:Person) | {person: fam, rel: r2}] AS family,
           [(p)-[r3:ASSOCIATED_WITH]->(assoc:Person) | {person: assoc, rel: r3}] AS associates,
           [(p)-[:CITIZEN_OF]->(country:Country) | country] AS countries
    """

    results = await asyncio.to_thread(neo4j_client.run, query, {"id": pep_id})

    if not results:
        raise HTTPException(status_code=404, detail="PEP not found")

    record = results[0]
    person = record["p"]
    nodes = []
    edges = []
    seen_ids = set()

    # Central person node
    person_node_id = person["id"]
    nodes.append(GraphNode(
        id=person_node_id,
        label=person.get("full_name", ""),
        type="Person",
        properties={
            "pep_tier": person.get("pep_tier"),
            "is_active": person.get("is_active_pep"),
            "nationality": person.get("nationality"),
        },
    ))
    seen_ids.add(person_node_id)

    # Position nodes, each with the organisation it sits in
    for pos_data in record.get("positions", []):
        pos = pos_data.get("pos")
        if not pos or not pos.get("id"):
            continue
        held = pos_data.get("held") or {}
        if pos["id"] not in seen_ids:
            nodes.append(GraphNode(
                id=pos["id"],
                label=pos.get("title") or "",
                type="Position",
                properties={
                    "institution": pos.get("institution"),
                    # From the relationship: the node is shared by every
                    # holder of the office, so its own flag is meaningless.
                    "is_current": held.get("is_current"),
                },
            ))
            seen_ids.add(pos["id"])
            edges.append(GraphEdge(
                source=person_node_id,
                target=pos["id"],
                type="HELD_POSITION",
                properties={
                    "start_date": str(held.get("start_date")) if held.get("start_date") else None,
                    "end_date": str(held.get("end_date")) if held.get("end_date") else None,
                    "is_current": held.get("is_current"),
                },
            ))

        org = pos_data.get("org")
        if org and org.get("id"):
            if org["id"] not in seen_ids:
                nodes.append(GraphNode(
                    id=org["id"],
                    label=org.get("name") or "",
                    type="Organisation",
                    properties={"org_type": org.get("org_type")},
                ))
                seen_ids.add(org["id"])
            # Organisation nodes used to be returned with no edge at all, so
            # they floated unconnected in the rendered graph.
            edge = GraphEdge(source=pos["id"], target=org["id"], type="AT_ORGANISATION")
            if edge not in edges:
                edges.append(edge)

    # Family connections
    for fam_data in record.get("family", []):
        fam = fam_data.get("person")
        rel = fam_data.get("rel")
        if fam and fam.get("id") and fam["id"] not in seen_ids:
            nodes.append(GraphNode(
                id=fam["id"],
                label=fam.get("full_name", ""),
                type="Person",
                properties={"relationship": "family"},
            ))
            seen_ids.add(fam["id"])
            edges.append(GraphEdge(
                source=person_node_id,
                target=fam["id"],
                type="FAMILY_OF",
                properties={"relationship_type": rel.get("relationship_type", "") if rel else ""},
            ))

    # Associate connections
    for assoc_data in record.get("associates", []):
        assoc = assoc_data.get("person")
        rel = assoc_data.get("rel")
        if assoc and assoc.get("id") and assoc["id"] not in seen_ids:
            nodes.append(GraphNode(
                id=assoc["id"],
                label=assoc.get("full_name", ""),
                type="Person",
                properties={"relationship": "associate"},
            ))
            seen_ids.add(assoc["id"])
            edges.append(GraphEdge(
                source=person_node_id,
                target=assoc["id"],
                type="ASSOCIATED_WITH",
                properties={"relationship_type": rel.get("relationship_type", "") if rel else ""},
            ))

    # Country nodes
    for country in record.get("countries", []):
        if country and country.get("code") and country["code"] not in seen_ids:
            nodes.append(GraphNode(
                id=country["code"],
                label=country.get("name", country["code"]),
                type="Country",
                properties={"region": country.get("region")},
            ))
            seen_ids.add(country["code"])
            edges.append(GraphEdge(
                source=person_node_id,
                target=country["code"],
                type="CITIZEN_OF",
            ))

    return GraphResponse(nodes=nodes, edges=edges)
