"""FollowTheMoney export: mapping, identifiers and schema conformance."""
import importlib.util
import io
import json
import os

from africapep.export.ftm import (
    OCCUPANCY_PROPERTIES, PERSON_PROPERTIES, POSITION_PROPERTIES,
    iter_entities, occupancy_id, person_id, position_id, profile_to_entities,
    write_ftm_json,
)


def _load_export_script():
    """Load scripts/export_ftm.py by path (scripts/ is not a package)."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "scripts", "export_ftm.py")
    spec = importlib.util.spec_from_file_location("export_ftm", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _profile(**overrides):
    profile = {
        "id": "wd:Q57553",
        "full_name": "Mohammed VI of Morocco",
        "aliases": ["Mohammed VI", "Mohammed VI of Morocco", ""],
        "date_of_birth": "1963-08-21",
        "nationality": "MA",
        "gender": "male",
        "pep_tier": 1,
        "positions": [
            {"title": "King of Morocco", "institution": "Monarchy of Morocco",
             "country": "MA", "branch": "EXECUTIVE",
             "start_date": "1999-07-23", "end_date": None, "is_current": True},
            {"title": "Crown Prince of Morocco", "institution": "Monarchy of Morocco",
             "country": "MA", "branch": "EXECUTIVE",
             "start_date": "1963-08-21", "end_date": "1999-07-23", "is_current": False},
        ],
        "sources": [{"source_url": "https://www.wikidata.org/wiki/Q57553"},
                    {"source_url": ""}],
    }
    profile.update(overrides)
    return profile


def _by_schema(entities):
    grouped = {}
    for entity in entities:
        grouped.setdefault(entity["schema"], []).append(entity)
    return grouped


class TestIdentifiers:
    def test_wikidata_person_uses_the_bare_qid(self):
        assert person_id("wd:Q57553") == "Q57553"

    def test_person_without_qid_gets_a_stable_africapep_id(self):
        first = person_id("3f1e0c1a-0000-4000-8000-000000000001")
        assert first.startswith("africapep-")
        assert first == person_id("3f1e0c1a-0000-4000-8000-000000000001")
        assert first != person_id("3f1e0c1a-0000-4000-8000-000000000002")

    def test_malformed_wikidata_id_is_not_passed_through(self):
        assert person_id("wd:not-a-qid").startswith("africapep-")

    def test_position_id_ignores_case_and_spacing(self):
        assert position_id("King of Morocco", "Monarchy", "MA") == \
            position_id(" king of morocco ", "MONARCHY", "ma")

    def test_ids_are_valid_ftm_identifiers(self):
        import re

        valid = re.compile(r"^[0-9A-Za-z]([0-9A-Za-z.\-]*[0-9A-Za-z])?$")
        post = position_id("King of Morocco")
        for value in (person_id("wd:Q1"), person_id("x"), post,
                      occupancy_id("Q1", post, "1999-07-23")):
            assert valid.match(value), value


class TestPerson:
    def test_core_properties(self):
        person = _by_schema(profile_to_entities(_profile()))["Person"][0]
        props = person["properties"]
        assert person["id"] == "Q57553"
        assert props["name"] == ["Mohammed VI of Morocco"]
        assert props["alias"] == ["Mohammed VI"]  # the primary name and blanks dropped
        assert props["birthDate"] == ["1963-08-21"]
        assert props["nationality"] == ["ma"]
        assert props["gender"] == ["male"]
        assert props["topics"] == ["role.pep"]
        assert props["wikidataId"] == ["Q57553"]
        assert props["sourceUrl"] == ["https://www.wikidata.org/wiki/Q57553"]
        assert props["position"] == ["King of Morocco", "Crown Prince of Morocco"]
        assert props["classification"][0].startswith("AfricaPEP tier 1")

    def test_missing_values_are_omitted_not_emitted_empty(self):
        person = profile_to_entities(_profile(
            id="local-1", aliases=None, date_of_birth=None, nationality="",
            gender="", pep_tier=None, positions=[], sources=None))[0]
        assert set(person["properties"]) == {"name", "topics"}

    def test_bad_date_and_country_are_dropped(self):
        props = profile_to_entities(_profile(
            date_of_birth="circa 1963", nationality="Morocco"))[0]["properties"]
        assert "birthDate" not in props and "nationality" not in props

    def test_profile_without_a_name_exports_nothing(self):
        assert profile_to_entities(_profile(full_name="  ")) == []


class TestPositionsAndOccupancies:
    def test_each_office_gets_a_position_and_an_occupancy(self):
        grouped = _by_schema(profile_to_entities(_profile()))
        assert len(grouped["Position"]) == 2
        assert len(grouped["Occupancy"]) == 2

    def test_occupancy_links_holder_to_post_with_term(self):
        grouped = _by_schema(profile_to_entities(_profile()))
        position_ids = {p["properties"]["name"][0]: p["id"] for p in grouped["Position"]}
        current = next(o for o in grouped["Occupancy"]
                       if o["properties"]["post"] == [position_ids["King of Morocco"]])
        assert current["properties"]["holder"] == ["Q57553"]
        assert current["properties"]["startDate"] == ["1999-07-23"]
        assert current["properties"]["status"] == ["current"]
        assert "endDate" not in current["properties"]

    def test_ended_term_keeps_its_end_date(self):
        grouped = _by_schema(profile_to_entities(_profile()))
        ended = next(o for o in grouped["Occupancy"]
                     if o["properties"]["status"] == ["ended"])
        assert ended["properties"]["endDate"] == ["1999-07-23"]

    def test_unknown_currency_is_reported_as_unknown(self):
        profile = _profile()
        profile["positions"][0]["is_current"] = None
        statuses = {o["properties"]["status"][0]
                    for o in _by_schema(profile_to_entities(profile))["Occupancy"]}
        assert statuses == {"unknown", "ended"}

    def test_position_topics_follow_the_branch(self):
        position = _by_schema(profile_to_entities(_profile()))["Position"][0]
        assert position["properties"]["topics"] == ["gov.national", "gov.executive"]
        assert position["properties"]["country"] == ["ma"]

    def test_military_branch_adds_no_branch_topic(self):
        profile = _profile()
        profile["positions"] = [dict(profile["positions"][0], branch="MILITARY")]
        position = _by_schema(profile_to_entities(profile))["Position"][0]
        assert position["properties"]["topics"] == ["gov.national"]

    def test_untitled_positions_are_skipped(self):
        profile = _profile()
        profile["positions"].append({"title": " ", "is_current": True})
        assert len(_by_schema(profile_to_entities(profile))["Occupancy"]) == 2


class TestSchemaConformance:
    def test_only_declared_properties_are_emitted(self):
        allowed = {"Person": PERSON_PROPERTIES, "Position": POSITION_PROPERTIES,
                   "Occupancy": OCCUPANCY_PROPERTIES}
        for entity in profile_to_entities(_profile()):
            assert set(entity["properties"]) <= allowed[entity["schema"]], entity
            assert set(entity) == {"id", "schema", "properties"}
            for values in entity["properties"].values():
                assert isinstance(values, list) and values
                assert all(isinstance(v, str) for v in values)


class TestStream:
    def test_shared_position_is_written_once(self):
        king = _profile()
        predecessor = _profile(id="wd:Q69103", full_name="Hassan II of Morocco",
                               aliases=[], date_of_birth="1929-07-09")
        predecessor["positions"] = [dict(king["positions"][0], start_date="1961-02-26",
                                         end_date="1999-07-23", is_current=False)]
        entities = list(iter_entities([king, predecessor]))
        kings = [e for e in entities
                 if e["schema"] == "Position" and e["properties"]["name"] == ["King of Morocco"]]
        assert len(kings) == 1
        assert len([e for e in entities if e["schema"] == "Person"]) == 2
        assert len([e for e in entities if e["schema"] == "Occupancy"]) == 3

    def test_writes_one_json_object_per_line(self):
        handle = io.StringIO()
        count = write_ftm_json([_profile()], handle)
        lines = handle.getvalue().splitlines()
        assert count == len(lines) == 5
        assert all(json.loads(line)["schema"] for line in lines)

    def test_export_is_deterministic(self):
        first, second = io.StringIO(), io.StringIO()
        write_ftm_json([_profile()], first)
        write_ftm_json([_profile()], second)
        assert first.getvalue() == second.getvalue()


class TestNeo4jRowMapping:
    def test_term_data_is_read_from_the_relationship(self):
        record_to_profile = _load_export_script().record_to_profile

        profile = record_to_profile({
            "p": {"id": "wd:Q57553", "full_name": "Mohammed VI of Morocco",
                  "name_variants": None, "nationality": "MA", "pep_tier": 1},
            "positions": [{
                "position": {"title": "King of Morocco", "institution": "Monarchy",
                             "country": "MA", "branch": "EXECUTIVE",
                             "end_date": "1961-02-26", "is_current": False},
                "held": {"start_date": "1999-07-23", "end_date": None, "is_current": True},
            }],
            "source_urls": ["https://www.wikidata.org/wiki/Q57553",
                            "https://www.wikidata.org/wiki/Q57553", None],
        })
        assert profile["positions"][0]["is_current"] is True
        assert profile["positions"][0]["end_date"] is None
        assert profile["sources"] == [{"source_url": "https://www.wikidata.org/wiki/Q57553"}]
        assert profile["aliases"] == []

    def test_pages_until_empty(self):
        from unittest.mock import MagicMock

        iter_profiles = _load_export_script().iter_profiles

        row = {"p": {"id": "wd:Q1", "full_name": "A"}, "positions": [], "source_urls": []}
        client = MagicMock()
        client.run.side_effect = [[row, row], [row], []]
        assert len(list(iter_profiles(client, country="GH", page_size=2))) == 3
        assert [c[0][1]["skip"] for c in client.run.call_args_list] == [0, 2, 4]
        assert client.run.call_args_list[0][0][1]["country"] == "GH"


class TestEndpoint:
    def test_profile_as_ftm(self, api):
        api.neo4j.get_person.return_value = [{
            "p": {"id": "wd:Q57553", "full_name": "Mohammed VI of Morocco",
                  "name_variants": ["Mohammed VI"], "date_of_birth": "1963-08-21",
                  "nationality": "MA", "gender": "male", "pep_tier": 1,
                  "is_active_pep": True},
            "positions": [{
                "position": {"id": "p1", "title": "King of Morocco",
                             "institution": "Monarchy", "country": "MA",
                             "branch": "EXECUTIVE"},
                "held": {"start_date": "1999-07-23", "end_date": None, "is_current": True},
                "org": None,
            }],
            "sources": [{"source_url": "https://www.wikidata.org/wiki/Q57553",
                         "source_type": "WIKIDATA", "country": "MA",
                         "scraped_at": "2026-11-22T02:00:00Z"}],
        }]
        resp = api.client.get("/api/v1/pep/wd:Q57553/ftm")
        assert resp.status_code == 200
        entities = resp.json()["entities"]
        assert [e["schema"] for e in entities] == ["Person", "Position", "Occupancy"]
        assert entities[0]["id"] == "Q57553"
        assert entities[2]["properties"]["status"] == ["current"]

    def test_missing_profile_is_404(self, api):
        api.neo4j.get_person.return_value = []
        resp = api.client.get("/api/v1/pep/wd:Q0/ftm")
        assert resp.status_code == 404
        assert resp.json()["code"] == "NOT_FOUND"
