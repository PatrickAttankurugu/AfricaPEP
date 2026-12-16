"""FollowTheMoney (FtM) export.

Maps AfricaPEP profiles to the entity format used by OpenSanctions, Aleph and
the ``followthemoney`` tooling, so the data can be loaded there directly.
See https://followthemoney.tech and issue #51.

Each profile becomes:

- one ``Person`` entity, tagged ``role.pep``;
- one ``Position`` entity per distinct office (shared by all its holders);
- one ``Occupancy`` entity per office held, carrying the term dates and a
  ``current`` / ``ended`` status. This is how FtM models end-dated terms: the
  office persists, the occupancy is what ends.

Identifiers are stable across exports, so a re-export updates entities in
place instead of creating new ones:

- A person with a Wikidata item uses the bare QID (``Q57553``). OpenSanctions
  uses the same convention, so these entities line up with theirs.
- Everything else gets an ``africapep-`` id derived from its content.

Output is one JSON object per line (``.ftm.json``), the format the
``followthemoney`` CLI and Aleph ingest natively. This module has no
dependency on the ``followthemoney`` package; the property and topic names
below were checked against its 4.11 schema definitions.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Iterable, Iterator, Optional

# Properties this exporter may emit, per schema. A test asserts nothing else
# is ever produced, so a typo cannot silently create an invalid entity.
PERSON_PROPERTIES = frozenset({
    "name", "alias", "birthDate", "nationality", "gender", "topics",
    "wikidataId", "sourceUrl", "position", "classification",
})
POSITION_PROPERTIES = frozenset({"name", "country", "topics", "sourceUrl"})
OCCUPANCY_PROPERTIES = frozenset({"holder", "post", "startDate", "endDate", "status"})

TOPIC_PEP = "role.pep"
TOPIC_NATIONAL = "gov.national"
# Branch to topic. MILITARY is left out on purpose: the branch classifier
# files several civilian "... General" offices under it.
_BRANCH_TOPICS = {
    "EXECUTIVE": "gov.executive",
    "LEGISLATIVE": "gov.legislative",
    "JUDICIAL": "gov.judicial",
}

_TIER_LABELS = {
    1: "AfricaPEP tier 1: head of state or government level",
    2: "AfricaPEP tier 2: senior official",
    3: "AfricaPEP tier 3: other politically exposed person",
}

_QID = re.compile(r"^Q[1-9]\d*$")
_PARTIAL_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_GENDERS = {"male": "male", "m": "male", "female": "female", "f": "female"}


def _digest(*parts: Optional[str]) -> str:
    key = "|".join((p or "").strip().lower() for p in parts)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]


def _clean_date(value) -> Optional[str]:
    """ISO date prefix (YYYY, YYYY-MM or YYYY-MM-DD), or None."""
    if not value:
        return None
    text = str(value)[:10]
    return text if _PARTIAL_DATE.match(text) else None


def _country(code: Optional[str]) -> Optional[str]:
    """FtM country codes are lower-case ISO 3166-1 alpha-2."""
    code = (code or "").strip()
    return code.lower() if len(code) == 2 and code.isalpha() else None


def _entity(entity_id: str, schema: str, properties: dict) -> dict:
    """Build an FtM entity, dropping empty values and de-duplicating."""
    cleaned = {}
    for name, values in properties.items():
        if not isinstance(values, (list, tuple, set)):
            values = [values]
        unique = []
        for value in values:
            if value in (None, "") or value in unique:
                continue
            unique.append(value)
        if unique:
            cleaned[name] = unique
    return {"id": entity_id, "schema": schema, "properties": cleaned}


def person_id(profile_id: str) -> str:
    """Stable FtM id for a profile: the bare QID when there is one."""
    profile_id = (profile_id or "").strip()
    if profile_id.startswith("wd:") and _QID.match(profile_id[3:]):
        return profile_id[3:]
    return f"africapep-{_digest('person', profile_id)}"


def position_id(title: str, institution: str = "", country: str = "") -> str:
    return f"africapep-pos-{_digest('position', title, institution, country)}"


def occupancy_id(holder: str, post: str, start_date: Optional[str]) -> str:
    return f"africapep-occ-{_digest('occupancy', holder, post, start_date)}"


def profile_to_entities(profile: dict) -> list[dict]:
    """Convert one profile to its FtM entities: Person, Positions, Occupancies.

    ``profile`` uses the field names of the ``/pep/{id}`` response:
    ``id``, ``full_name``, ``aliases``, ``date_of_birth``, ``nationality``,
    ``gender``, ``pep_tier``, ``positions`` (each with ``title``,
    ``institution``, ``country``, ``branch``, ``start_date``, ``end_date``,
    ``is_current``) and ``sources`` (each with ``source_url``).
    """
    profile_id = profile.get("id") or ""
    holder = person_id(profile_id)
    name = (profile.get("full_name") or "").strip()
    if not name:
        return []

    source_urls = [
        s.get("source_url") for s in profile.get("sources") or []
        if isinstance(s, dict) and (s.get("source_url") or "").startswith("http")
    ]
    positions = [p for p in profile.get("positions") or [] if (p.get("title") or "").strip()]

    person = _entity(holder, "Person", {
        "name": name,
        "alias": [a for a in profile.get("aliases") or [] if a and a != name],
        "birthDate": _clean_date(profile.get("date_of_birth")),
        "nationality": _country(profile.get("nationality")),
        "gender": _GENDERS.get((profile.get("gender") or "").strip().lower()),
        "topics": TOPIC_PEP,
        "wikidataId": holder if _QID.match(holder) else None,
        "sourceUrl": source_urls,
        "position": [p["title"].strip() for p in positions],
        "classification": _TIER_LABELS.get(profile.get("pep_tier")),
    })

    entities = [person]
    seen: set[str] = set()
    for pos in positions:
        title = pos["title"].strip()
        institution = (pos.get("institution") or "").strip()
        country = pos.get("country") or profile.get("nationality") or ""
        post = position_id(title, institution, country)

        if post not in seen:
            seen.add(post)
            entities.append(_entity(post, "Position", {
                "name": title,
                "country": _country(country),
                "topics": [TOPIC_NATIONAL, _BRANCH_TOPICS.get((pos.get("branch") or "").upper())],
            }))

        start = _clean_date(pos.get("start_date"))
        end = _clean_date(pos.get("end_date"))
        is_current = pos.get("is_current")
        if is_current is None:
            status = "unknown"
        else:
            status = "current" if is_current else "ended"
        occupancy = occupancy_id(holder, post, start)
        if occupancy in seen:
            continue
        seen.add(occupancy)
        entities.append(_entity(occupancy, "Occupancy", {
            "holder": holder,
            "post": post,
            "startDate": start,
            "endDate": end,
            "status": status,
        }))

    return entities


def iter_entities(profiles: Iterable[dict]) -> Iterator[dict]:
    """Yield FtM entities for many profiles, each shared Position only once."""
    emitted_positions: set[str] = set()
    for profile in profiles:
        for entity in profile_to_entities(profile):
            if entity["schema"] == "Position":
                if entity["id"] in emitted_positions:
                    continue
                emitted_positions.add(entity["id"])
            yield entity


def write_ftm_json(profiles: Iterable[dict], handle) -> int:
    """Write entities to *handle* as newline-delimited JSON. Returns the count."""
    count = 0
    for entity in iter_entities(profiles):
        handle.write(json.dumps(entity, ensure_ascii=False, sort_keys=True))
        handle.write("\n")
        count += 1
    return count
