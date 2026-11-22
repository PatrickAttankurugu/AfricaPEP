"""Entity Resolution: deduplicate persons across multiple scraper sources.

Algorithm:
1. BLOCKING: Group by country + first letter of surname
2. SCORING: Composite score from name similarity, DOB match, position match
3. DECISION: Auto-merge >= 0.85, review 0.70-0.84, separate < 0.70
4. MERGING: Preserve all source records, merge name variants
"""
import uuid
from datetime import datetime, timezone
from typing import Optional
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from africapep.pipeline.scoring import hybrid_name_score, name_match_components
import structlog

from typing import TYPE_CHECKING

from africapep.pipeline.normaliser import NormalisedRecord

if TYPE_CHECKING:
    from africapep.database.neo4j_client import Neo4jClient

log = structlog.get_logger()

MERGE_THRESHOLD = 0.85
REVIEW_THRESHOLD = 0.70

# Phonetic name agreement strong enough to merge -- but only when corroborated
# by a second signal (matching DOB or position). Phonetic alone never merges,
# so phonetically-similar but distinct people are not collapsed.
PHONETIC_MERGE_THRESHOLD = 0.90
# A position pair counts as corroborating when title or institution similarity
# clears this bar.
POSITION_CORROBORATION = 0.85

# Scoring weights
NAME_WEIGHT = 0.5
DOB_WEIGHT = 0.3
POSITION_WEIGHT = 0.2

# Namespace for deriving stable Position/Organisation ids from their content.
# Random ids here made MERGE behave like CREATE, so every pipeline run minted
# duplicate nodes (same bug class as the Person QID fix in #24).
_CONTENT_ID_NAMESPACE = uuid.UUID("7f3d9b2a-4c81-4f6e-9d25-8a1b3c5e7f90")


def _content_id(*parts: Optional[str]) -> str:
    key = "|".join((p or "").strip().lower() for p in parts)
    return str(uuid.uuid5(_CONTENT_ID_NAMESPACE, key))


@dataclass
class ResolvedEntity:
    """A deduplicated person entity with all merged data."""
    id: str
    full_name: str
    name_variants: list[str]
    date_of_birth: Optional[str]
    nationality: str
    gender: str
    pep_tier: int
    is_active_pep: bool
    positions: list[dict]
    sources: list[dict]
    extra_fields: dict = field(default_factory=dict)
    date_of_death: Optional[str] = None
    wikidata_qid: str = ""


@dataclass
class PotentialDuplicate:
    """Two entities flagged for manual review."""
    entity_a_id: str
    entity_b_id: str
    score: float
    reason: str


class EntityResolver:
    """Deduplicate person records across scraper sources."""

    def __init__(self):
        self.entities: dict[str, ResolvedEntity] = {}
        self.duplicates: list[PotentialDuplicate] = []
        self._blocks: dict[str, list[str]] = {}  # block_key -> [entity_ids]
        self._qid_to_entity: dict[str, str] = {}  # wikidata_qid -> entity_id

    def _block_key(self, record: NormalisedRecord) -> str:
        """Generate blocking key: country + first letter of surname."""
        parts = record.full_name.split()
        surname_initial = parts[-1][0].upper() if parts else "X"
        return f"{record.country_code}:{surname_initial}"

    def add(self, record: NormalisedRecord, pep_tier: int) -> str:
        """Add a normalised record, resolving against existing entities.

        Returns the entity ID (existing or new).
        """
        wikidata_qid = record.extra_fields.get("wikidata_qid", "")
        is_current = record.extra_fields.get("is_current", True)
        source_record = self._source_from(record)
        position = self._position_from(record, is_current)

        # Fast-path: if same Wikidata QID already seen, merge immediately
        if wikidata_qid and wikidata_qid in self._qid_to_entity:
            existing_id = self._qid_to_entity[wikidata_qid]
            self._merge_into(existing_id, record, pep_tier, source_record, position)
            log.debug("entity_merged_by_qid", entity_id=existing_id,
                      name=record.full_name, qid=wikidata_qid)
            return existing_id

        block = self._block_key(record)

        # Find best match within the same block
        best_match_id = None
        best_score = 0.0

        for existing_id in self._blocks.get(block, []):
            existing = self.entities[existing_id]
            # Identity guard: two different Wikidata QIDs are two different
            # people, however similar their names ("Mohammed V of Morocco" and
            # "Mohammed VI of Morocco"). Wikidata has already deduplicated
            # them, so a name score must never override that. Name matching is
            # only for rows where at least one side has no QID.
            if wikidata_qid and existing.wikidata_qid:
                continue
            score = self._compute_score(record, existing)

            if score > best_score:
                best_score = score
                best_match_id = existing_id

        if best_match_id and self._should_auto_merge(
            record, self.entities[best_match_id]
        ):
            # Auto-merge (corroborated name match)
            self._merge_into(best_match_id, record, pep_tier, source_record, position)
            if wikidata_qid:
                # The matched entity came from a source without QIDs. Adopt
                # this QID so later rows take the fast path and no other QID
                # can be folded into the same entity.
                self.entities[best_match_id].wikidata_qid = wikidata_qid
                self._qid_to_entity[wikidata_qid] = best_match_id
            log.info("entity_merged", entity_id=best_match_id,
                     name=record.full_name, score=round(best_score, 3))
            return best_match_id

        elif best_score >= REVIEW_THRESHOLD and best_match_id:
            # Flag for review, but still create new entity
            self.duplicates.append(PotentialDuplicate(
                entity_a_id=best_match_id,
                entity_b_id="",  # will be filled below
                score=best_score,
                reason=f"Name match: {record.full_name} vs {self.entities[best_match_id].full_name}",
            ))
            log.info("entity_potential_duplicate", name=record.full_name,
                     existing=self.entities[best_match_id].full_name,
                     score=round(best_score, 3))

        # Create new entity.
        # The id is the Neo4j MERGE key, so it MUST be stable across scrape
        # runs -- otherwise each run mints a fresh uuid and MERGE creates a
        # duplicate Person node every time (the cause of ~4-7x count
        # inflation). Derive it from the Wikidata QID when available; fall
        # back to a uuid only for records with no QID (e.g. non-Wikidata
        # sources), which cannot be cross-run deduplicated anyway.
        entity_id = f"wd:{wikidata_qid}" if wikidata_qid else str(uuid.uuid4())
        entity = ResolvedEntity(
            id=entity_id,
            full_name=record.full_name,
            name_variants=record.name_variants,
            date_of_birth=str(record.date_of_birth) if record.date_of_birth else None,
            nationality=record.country_code,
            gender="",
            pep_tier=pep_tier,
            is_active_pep=is_current,
            positions=[position] if record.title else [],
            sources=[source_record],
            extra_fields=record.extra_fields,
            date_of_death=record.extra_fields.get("date_of_death") or None,
            wikidata_qid=wikidata_qid,
        )
        self._refresh_status(entity)
        self.entities[entity_id] = entity

        # Register QID mapping for fast dedup
        if wikidata_qid:
            self._qid_to_entity[wikidata_qid] = entity_id

        # Update review duplicate with new entity ID
        if self.duplicates and not self.duplicates[-1].entity_b_id:
            self.duplicates[-1].entity_b_id = entity_id

        # Add to block index
        if block not in self._blocks:
            self._blocks[block] = []
        self._blocks[block].append(entity_id)

        return entity_id

    @staticmethod
    def _source_from(record: NormalisedRecord) -> dict:
        scraped_at = record.scraped_at
        return {
            "source_url": record.source_url,
            "source_type": record.source_type,
            "raw_text": record.raw_text[:5000],
            "scraped_at": scraped_at.isoformat() if hasattr(scraped_at, "isoformat") else str(scraped_at),
            "country": record.country_code,
        }

    @staticmethod
    def _position_from(record: NormalisedRecord, is_current: bool) -> dict:
        return {
            "title": record.title,
            "institution": record.institution,
            "branch": record.branch,
            "country": record.country_code,
            "is_current": is_current,
            "start_date": record.extra_fields.get("start_date"),
            "end_date": record.extra_fields.get("end_date"),
        }

    @staticmethod
    def _position_key(position: dict) -> tuple[str, str]:
        """Identity of an office for one holder: title and institution.

        Exact (case-insensitive) on purpose. A fuzzy title comparison treated
        "Member of the 7th Parliament" and "Member of the 8th Parliament" as
        one office and dropped the second.
        """
        return (
            (position.get("title") or "").strip().lower(),
            (position.get("institution") or "").strip().lower(),
        )

    @staticmethod
    def _merge_term(existing: dict, incoming: dict) -> None:
        """Fold a repeat term of the same office into *existing*, in place.

        The graph holds one HELD_POSITION relationship per person and office,
        so repeat terms collapse to a single term. The current term wins;
        between two ended terms the one that ended most recently wins.
        """
        if existing.get("is_current"):
            if incoming.get("is_current") and not existing.get("start_date"):
                existing["start_date"] = incoming.get("start_date")
            return
        if incoming.get("is_current") or (
            (incoming.get("end_date") or "") > (existing.get("end_date") or "")
        ):
            existing["is_current"] = bool(incoming.get("is_current"))
            existing["start_date"] = incoming.get("start_date")
            existing["end_date"] = incoming.get("end_date")

    @staticmethod
    def _refresh_status(entity: "ResolvedEntity") -> None:
        """Derive ``is_active_pep`` from the positions actually held.

        Active status used to be a sticky flag set by any current row, which
        left people "active" with no current position. A known date of death
        ends every position.
        """
        if entity.date_of_death:
            for pos in entity.positions:
                pos["is_current"] = False
            entity.is_active_pep = False
        elif entity.positions:
            entity.is_active_pep = any(p.get("is_current") for p in entity.positions)

    def _should_auto_merge(
        self, record: NormalisedRecord, existing: ResolvedEntity
    ) -> bool:
        """Decide whether *record* may auto-merge into *existing*.

        Precision-first policy that fixes over-merging: a strong orthographic
        name match merges on its own; a phonetic-only match merges only when a
        second signal (matching DOB or position) corroborates it. Position or
        DOB similarity alone -- with a weak name -- never triggers a merge, so
        distinct people who share a generic title (e.g. "Minister") are no
        longer collapsed.

        The decision compares the two *canonical* full names only. Synthetic
        name variants (e.g. abbreviated "A. Diallo" forms from
        ``generate_name_variants``) exist to widen screening recall and are
        deliberately NOT used here -- two different people, "A. Diallo" and
        "O. Diallo", are orthographically near-identical and would re-introduce
        the over-merge this policy prevents.
        """
        comp = name_match_components(record.full_name, existing.full_name)

        if comp.orthographic >= MERGE_THRESHOLD:
            return True

        if comp.phonetic >= PHONETIC_MERGE_THRESHOLD and self._has_corroboration(
            record, existing
        ):
            return True

        return False

    def _has_corroboration(
        self, record: NormalisedRecord, existing: ResolvedEntity
    ) -> bool:
        """True if DOB or a held position independently agrees."""
        # Exact DOB match.
        if record.date_of_birth and existing.date_of_birth:
            if str(record.date_of_birth) == str(existing.date_of_birth):
                return True

        # Strong position/institution match against any existing position.
        if record.title:
            for pos in existing.positions:
                title_sim = fuzz.token_sort_ratio(
                    record.title, pos.get("title", "")
                ) / 100.0
                inst_sim = fuzz.token_sort_ratio(
                    record.institution, pos.get("institution", "")
                ) / 100.0
                if max(title_sim, inst_sim) >= POSITION_CORROBORATION:
                    return True

        return False

    def _compute_score(self, record: NormalisedRecord, existing: ResolvedEntity) -> float:
        """Compute composite similarity score between record and existing entity."""
        # 1. Name similarity (weight: 0.5) — hybrid Levenshtein + Jaro-Winkler
        name_scores = []
        for variant in [record.full_name] + record.name_variants:
            for existing_variant in [existing.full_name] + existing.name_variants:
                score = hybrid_name_score(variant, existing_variant)
                name_scores.append(score)
        name_score = max(name_scores) if name_scores else 0.0

        # 2. DOB match (weight: 0.3)
        dob_score = 0.0
        if record.date_of_birth and existing.date_of_birth:
            rec_dob = str(record.date_of_birth)
            ext_dob = existing.date_of_birth
            if rec_dob == ext_dob:
                dob_score = 1.0
            elif rec_dob[:4] == ext_dob[:4]:  # Same year
                dob_score = 0.5
        # If either DOB missing, neutral (don't penalise)
        elif not record.date_of_birth or not existing.date_of_birth:
            dob_score = 0.0

        # 3. Position/institution match (weight: 0.2)
        pos_score = 0.0
        if record.title and existing.positions:
            for pos in existing.positions:
                title_sim = fuzz.token_sort_ratio(
                    record.title, pos.get("title", "")
                ) / 100.0
                inst_sim = fuzz.token_sort_ratio(
                    record.institution, pos.get("institution", "")
                ) / 100.0
                combined = max(title_sim, inst_sim)
                if combined > pos_score:
                    pos_score = combined

        # Compute weighted composite
        # If DOB is missing, redistribute weight to name
        if not record.date_of_birth or not existing.date_of_birth:
            composite = name_score * 0.7 + pos_score * 0.3
        else:
            composite = (name_score * NAME_WEIGHT +
                         dob_score * DOB_WEIGHT +
                         pos_score * POSITION_WEIGHT)

        return composite

    def _merge_into(self, entity_id: str, record: NormalisedRecord,
                    pep_tier: int, source: dict, position: dict):
        """Merge new record data into existing entity."""
        entity = self.entities[entity_id]

        # Add new name variants
        for variant in record.name_variants:
            if variant not in entity.name_variants:
                entity.name_variants.append(variant)
        if record.full_name not in entity.name_variants:
            entity.name_variants.append(record.full_name)

        # Keep most complete DOB
        if record.date_of_birth and not entity.date_of_birth:
            entity.date_of_birth = str(record.date_of_birth)

        # Keep highest (most restrictive) PEP tier
        if pep_tier < entity.pep_tier:
            entity.pep_tier = pep_tier

        if record.extra_fields.get("date_of_death") and not entity.date_of_death:
            entity.date_of_death = record.extra_fields["date_of_death"]

        # Add the position, or fold a repeat term into the one already held.
        if position.get("title"):
            key = self._position_key(position)
            held = next(
                (p for p in entity.positions if self._position_key(p) == key), None
            )
            if held is None:
                entity.positions.append(position)
            else:
                self._merge_term(held, position)
        elif position.get("is_current") and not entity.positions:
            entity.is_active_pep = True

        self._refresh_status(entity)

        # Always add source record
        entity.sources.append(source)

        # Merge extra_fields
        entity.extra_fields.update(record.extra_fields)

    def flush_to_neo4j(self, client: "Neo4jClient") -> int:
        """Write all resolved entities to Neo4j using batched UNWIND writes.

        Collects all persons, positions, organisations, sources, and
        relationships into lists, then writes each category in one (or a
        few) UNWIND operations instead of N individual transactions.
        """
        person_rows: list[dict] = []
        person_country_links: list[dict] = []
        position_rows: list[dict] = []
        person_position_links: list[dict] = []
        org_rows: list[dict] = []
        position_org_links: list[dict] = []
        org_country_links: list[dict] = []
        source_rows: list[dict] = []
        person_source_links: list[dict] = []

        for entity in self.entities.values():
            person_rows.append({
                "id": entity.id,
                "full_name": entity.full_name,
                "name_variants": entity.name_variants,
                "date_of_birth": entity.date_of_birth,
                "nationality": entity.nationality,
                "gender": entity.gender,
                "pep_tier": entity.pep_tier,
                "is_active_pep": entity.is_active_pep,
            })

            person_country_links.append({
                "pid": entity.id,
                "code": entity.nationality,
            })

            for pos in entity.positions:
                pos_id = _content_id(
                    "position",
                    pos.get("title", ""),
                    pos.get("institution", ""),
                    pos.get("country", entity.nationality),
                    pos.get("branch", "EXECUTIVE"),
                )
                position_rows.append({
                    "id": pos_id,
                    "title": pos.get("title", ""),
                    "institution": pos.get("institution", ""),
                    "country": pos.get("country", entity.nationality),
                    "branch": pos.get("branch", "EXECUTIVE"),
                    "start_date": pos.get("start_date"),
                    "end_date": pos.get("end_date"),
                    "is_current": pos.get("is_current", True),
                })
                person_position_links.append({
                    "pid": entity.id,
                    "posid": pos_id,
                    "start": pos.get("start_date"),
                    "end": pos.get("end_date"),
                    "current": pos.get("is_current", True),
                })

                if pos.get("institution"):
                    country = pos.get("country", entity.nationality)
                    org_id = _content_id("organisation", pos["institution"], country)
                    org_rows.append({
                        "id": org_id,
                        "name": pos["institution"],
                        "org_type": _infer_org_type(pos["institution"]),
                        "country": country,
                        "registration_number": "",
                    })
                    position_org_links.append({
                        "posid": pos_id,
                        "oid": org_id,
                    })
                    org_country_links.append({
                        "oid": org_id,
                        "code": country,
                    })

            for src in _collapse_sources(entity.sources):
                # Content-derived id: one provenance node per person and
                # source URL, refreshed on every run. A random id here made
                # MERGE behave like CREATE and minted a new node per row per
                # run (the same bug class as #24 and #32).
                src_id = _content_id(
                    "source", entity.id,
                    src.get("source_url", ""), src.get("source_type", ""),
                )
                source_rows.append({
                    "id": src_id,
                    "source_url": src.get("source_url", ""),
                    "source_type": src.get("source_type", ""),
                    "scraped_at": src.get("scraped_at")
                    or datetime.now(timezone.utc).isoformat(),
                    "raw_text": src.get("raw_text", "")[:5000],
                    "country": src.get("country", entity.nationality),
                })
                person_source_links.append({
                    "pid": entity.id,
                    "sid": src_id,
                })

        # Content-derived ids repeat when entities share a position or
        # organisation; write each node once per flush.
        position_rows = list({row["id"]: row for row in position_rows}.values())
        org_rows = list({row["id"]: row for row in org_rows}.values())

        # ── Batch write all collected data ──
        # Errors propagate. They used to be caught here and reported as zero
        # entities written, which let the scheduler log a failed scrape as
        # SUCCESS.
        written = len(person_rows)
        if person_rows:
            client.upsert_person_batch(person_rows)
        if position_rows:
            client.batch_upsert_positions(position_rows)
        if org_rows:
            client.batch_upsert_organisations(org_rows)
        if source_rows:
            client.batch_create_source_records(source_rows)

        # Relationships (order matters: nodes must exist first)
        if person_country_links:
            client.batch_link_person_country(person_country_links)
        if person_position_links:
            client.batch_link_person_position(person_position_links)
        if position_org_links:
            client.batch_link_position_org(position_org_links)
        if org_country_links:
            client.batch_link_org_country(org_country_links)
        if person_source_links:
            client.batch_link_person_source(person_source_links)

        log.info("resolver_flush_complete", entities=written,
                 duplicates=len(self.duplicates))
        return written

    def get_stats(self) -> dict:
        """Return resolver statistics."""
        return {
            "total_entities": len(self.entities),
            "potential_duplicates": len(self.duplicates),
            "blocks": len(self._blocks),
        }


def _collapse_sources(sources: list[dict]) -> list[dict]:
    """One entry per (source_url, source_type), keeping the latest scrape.

    A person seen in several rows of one source (one row per position) has
    one provenance record for that source, not one per row. The distinct raw
    snippets are kept, joined, so no evidence text is lost.
    """
    merged: dict[tuple[str, str], dict] = {}
    for src in sources:
        key = (src.get("source_url", ""), src.get("source_type", ""))
        kept = merged.get(key)
        if kept is None:
            merged[key] = dict(src, _texts=[src.get("raw_text", "")])
            continue
        if (src.get("scraped_at") or "") > (kept.get("scraped_at") or ""):
            kept["scraped_at"] = src.get("scraped_at")
        text = src.get("raw_text", "")
        if text and text not in kept["_texts"]:
            kept["_texts"].append(text)
    result = []
    for kept in merged.values():
        texts = kept.pop("_texts")
        kept["raw_text"] = "; ".join(t for t in texts if t)[:5000]
        result.append(kept)
    return result


def _infer_org_type(institution: str) -> str:
    """Infer organisation type from name."""
    inst_lower = institution.lower()
    if any(w in inst_lower for w in ["parliament", "assembly", "senate", "house of"]):
        return "PARLIAMENT"
    if any(w in inst_lower for w in ["court", "judiciary", "tribunal"]):
        return "GOVT"
    if any(w in inst_lower for w in ["party", "congress", "democratic"]):
        return "PARTY"
    if any(w in inst_lower for w in ["military", "army", "navy", "air force", "defence", "defense"]):
        return "MILITARY"
    if any(w in inst_lower for w in ["corporation", "authority", "board", "company", "limited"]):
        return "SOE"
    return "GOVT"
