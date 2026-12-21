"""Endpoint behaviour through the real FastAPI app, with databases mocked."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.conftest import sample_pep_row


def _rows(api, rows):
    api.db.execute.return_value.fetchall.return_value = rows


# ── Screening ──────────────────────────────────────────────────────────────

class TestScreenExplanation:
    def test_components_are_reported(self, api):
        _rows(api, [sample_pep_row(full_name="Kwame Mensah")])
        resp = api.client.post("/api/v1/screen", json={"name": "Kwame Mensah"})
        assert resp.status_code == 200
        explanation = resp.json()["matches"][0]["explanation"]
        assert explanation["orthographic"] == 1.0
        assert explanation["phonetic"] == 1.0
        assert explanation["method"] == "token_aligned_phonetic_best"
        assert explanation["dob_match"] is None

    def test_alias_arm_is_part_of_candidate_retrieval(self, api):
        _rows(api, [])
        api.client.post("/api/v1/screen", json={"name": "Kwame Mensah"})
        sql = str(api.db.execute.call_args_list[0][0][0])
        assert "name_variants @>" in sql


class TestScreenDateOfBirth:
    def _screen(self, api, **body):
        _rows(api, [
            sample_pep_row(neo4j_id="wd:Q1", full_name="Kwame Mensah",
                           date_of_birth="1965-03-12"),
            sample_pep_row(neo4j_id="wd:Q2", full_name="Kwame Mensah",
                           date_of_birth="1988-07-01"),
            sample_pep_row(neo4j_id="wd:Q3", full_name="Kwame Mensah",
                           date_of_birth=None),
        ])
        return api.client.post("/api/v1/screen", json={"name": "Kwame Mensah", **body})

    def test_exact_match_leads_and_mismatch_trails(self, api):
        matches = self._screen(api, date_of_birth="1988-07-01").json()["matches"]
        assert [(m["pep_id"], m["explanation"]["dob_match"]) for m in matches] == [
            ("wd:Q2", "exact"), ("wd:Q3", "unknown"), ("wd:Q1", "mismatch"),
        ]

    def test_year_only_query(self, api):
        matches = self._screen(api, date_of_birth="1965").json()["matches"]
        by_id = {m["pep_id"]: m["explanation"]["dob_match"] for m in matches}
        assert by_id == {"wd:Q1": "year", "wd:Q2": "mismatch", "wd:Q3": "unknown"}

    def test_mismatches_are_kept_unless_excluded(self, api):
        assert len(self._screen(api, date_of_birth="1988-07-01").json()["matches"]) == 3
        kept = self._screen(api, date_of_birth="1988-07-01",
                            exclude_dob_mismatch=True).json()["matches"]
        assert [m["pep_id"] for m in kept] == ["wd:Q2", "wd:Q3"]

    def test_scores_are_not_altered_by_dob(self, api):
        matches = self._screen(api, date_of_birth="1988-07-01").json()["matches"]
        assert {m["match_score"] for m in matches} == {1.0}

    @pytest.mark.parametrize("bad", ["12/03/1965", "1965-13-40", "65", "next year"])
    def test_invalid_date_is_rejected(self, api, bad):
        resp = api.client.post("/api/v1/screen",
                               json={"name": "Kwame Mensah", "date_of_birth": bad})
        assert resp.status_code == 400
        assert resp.json()["code"] == "VALIDATION_ERROR"


class TestBatchFailuresAreVisible:
    def test_failed_name_is_marked_not_reported_clear(self, api, monkeypatch):
        from africapep.api.routers import screen

        def find(name, *args, **kwargs):
            if name == "Broken Name":
                raise ValueError("unexpected row shape")
            return []

        monkeypatch.setattr(screen, "_find_matches", find)
        resp = api.client.post("/api/v1/screen/batch", json={
            "names": [{"name": "Kwame Mensah"}, {"name": "Broken Name"}]})
        assert resp.status_code == 200
        body = resp.json()
        assert body["failed_queries"] == 1
        ok, failed = body["results"]
        assert (ok["status"], ok["error"]) == ("ok", None)
        assert failed["status"] == "error"
        assert failed["error"]
        assert "unexpected row shape" not in resp.text  # no internals leaked

    def test_clean_batch_reports_no_failures(self, api):
        _rows(api, [])
        body = api.client.post("/api/v1/screen/batch", json={
            "names": [{"name": "Kwame Mensah", "date_of_birth": "1965"}]}).json()
        assert body["failed_queries"] == 0
        assert body["results"][0]["status"] == "ok"

    def test_oversized_batch_is_a_validation_error(self, api):
        names = [{"name": f"Person {i}"} for i in range(51)]
        resp = api.client.post("/api/v1/screen/batch", json={"names": names})
        assert resp.status_code == 400
        assert resp.json()["code"] == "VALIDATION_ERROR"


# ── Error envelope ─────────────────────────────────────────────────────────

class TestErrorEnvelope:
    def test_not_found_carries_a_code(self, api):
        api.neo4j.get_person.return_value = []
        resp = api.client.get("/api/v1/pep/wd:Q0")
        assert resp.status_code == 404
        assert resp.json() == {"detail": "PEP not found", "code": "NOT_FOUND"}

    def test_unknown_route_carries_a_code(self, api):
        resp = api.client.get("/api/v1/nope")
        assert resp.status_code == 404
        assert resp.json()["code"] == "NOT_FOUND"

    def test_unhandled_error_is_generic(self, api):
        api.neo4j.get_person.side_effect = RuntimeError("bolt://secret-host:7687 refused")
        resp = api.client.get("/api/v1/pep/wd:Q1")
        assert resp.status_code == 500
        assert resp.json() == {"detail": "An internal server error occurred.",
                               "code": "INTERNAL_ERROR"}

    def test_malformed_content_length_is_a_400(self, api):
        resp = api.client.post("/api/v1/screen", content=b'{"name": "Kwame Mensah"}',
                               headers={"content-type": "application/json",
                                        "content-length": "abc"})
        assert resp.status_code == 400
        assert resp.json()["code"] == "BAD_REQUEST"


# ── Profile and graph ──────────────────────────────────────────────────────

def _person_record(**person):
    base = {"id": "wd:Q57553", "full_name": "Mohammed VI of Morocco",
            "name_variants": ["Mohammed VI"], "date_of_birth": "1963-08-21",
            "nationality": "MA", "gender": "", "pep_tier": 1, "is_active_pep": True}
    base.update(person)
    return base


class TestProfile:
    def test_term_dates_come_from_the_relationship_only(self, api):
        """The shared Position node carries another holder's dates."""
        api.neo4j.get_person.return_value = [{
            "p": _person_record(),
            "positions": [{
                "position": {"id": "pos-1", "title": "King of Morocco",
                             "institution": "Monarchy", "country": "MA",
                             "branch": "EXECUTIVE",
                             "start_date": "1957-08-14", "end_date": "1961-02-26",
                             "is_current": False},
                "held": {"start_date": "1999-07-23", "end_date": None, "is_current": True},
                "org": None,
            }],
            "sources": [],
        }]
        position = api.client.get("/api/v1/pep/wd:Q57553").json()["positions"][0]
        assert position["start_date"] == "1999-07-23"
        assert position["end_date"] is None
        assert position["is_current"] is True

    def test_repeated_sources_collapse_to_the_latest(self, api):
        url = "https://www.wikidata.org/wiki/Q57553"
        api.neo4j.get_person.return_value = [{
            "p": _person_record(),
            "positions": [],
            "sources": [
                {"source_url": url, "source_type": "WIKIDATA", "country": "MA",
                 "scraped_at": f"2026-11-{day:02d}T02:00:00Z"}
                for day in (1, 8, 15)
            ] + [{"source_url": "https://www.parlement.ma/x", "source_type": "PARLIAMENT",
                  "country": "MA", "scraped_at": "2026-10-01T02:00:00Z"}],
        }]
        sources = api.client.get("/api/v1/pep/wd:Q57553").json()["sources"]
        assert [(s["source_type"], s["scraped_at"]) for s in sources] == [
            ("WIKIDATA", "2026-11-15T02:00:00Z"),
            ("PARLIAMENT", "2026-10-01T02:00:00Z"),
        ]

    def test_null_tier_and_aliases_do_not_500(self, api):
        api.neo4j.get_person.return_value = [{
            "p": _person_record(pep_tier=None, name_variants=None, is_active_pep=None,
                                gender=None),
            "positions": [], "sources": [],
        }]
        resp = api.client.get("/api/v1/pep/wd:Q57553")
        assert resp.status_code == 200
        assert resp.json()["pep_tier"] == 2
        assert resp.json()["aliases"] == []

    def test_current_positions_are_listed_first(self, api):
        def held(title, start, end, current):
            return {"position": {"id": title, "title": title, "institution": "",
                                 "country": "GH", "branch": "EXECUTIVE"},
                    "held": {"start_date": start, "end_date": end, "is_current": current},
                    "org": None}

        api.neo4j.get_person.return_value = [{
            "p": _person_record(),
            "positions": [held("Old", "2001-01-01", "2005-01-01", False),
                          held("Now", "2021-01-01", None, True),
                          held("Recent", "2009-01-01", "2017-01-01", False)],
            "sources": [],
        }]
        titles = [p["title"] for p in api.client.get("/api/v1/pep/x").json()["positions"]]
        assert titles == ["Now", "Recent", "Old"]


class TestGraph:
    def test_organisation_is_connected_to_its_position(self, api):
        api.neo4j.run.return_value = [{
            "p": _person_record(),
            "positions": [{
                "pos": {"id": "pos-1", "title": "King of Morocco", "institution": "Monarchy",
                        "is_current": False},
                "held": {"start_date": "1999-07-23", "end_date": None, "is_current": True},
                "org": {"id": "org-1", "name": "Monarchy", "org_type": "GOVT"},
            }],
            "family": [], "associates": [],
            "countries": [{"code": "MA", "name": "Morocco", "region": "North"}],
        }]
        body = api.client.get("/api/v1/pep/wd:Q57553/graph").json()
        edges = {(e["source"], e["target"], e["type"]) for e in body["edges"]}
        assert ("pos-1", "org-1", "AT_ORGANISATION") in edges
        assert ("wd:Q57553", "pos-1", "HELD_POSITION") in edges
        position = next(n for n in body["nodes"] if n["id"] == "pos-1")
        assert position["properties"]["is_current"] is True  # from the relationship

    def test_missing_person_is_404(self, api):
        api.neo4j.run.return_value = []
        assert api.client.get("/api/v1/pep/wd:Q0/graph").status_code == 404


# ── Search ─────────────────────────────────────────────────────────────────

class TestSearchLinks:
    def test_query_is_url_encoded_in_link_header(self, api):
        resp = api.client.get("/api/v1/search", params={"q": "n'diaye & co", "limit": 10})
        assert resp.status_code == 200
        link = resp.headers["Link"]
        assert "q=n%27diaye+%26+co" in link
        assert " & " not in link

    def test_empty_result_has_a_valid_last_page(self, api):
        link = api.client.get("/api/v1/search", params={"q": "zzz"}).headers["Link"]
        assert 'page=1&limit=20>; rel="last"' in link
        assert "page=0" not in link

    def test_active_filter_round_trips_as_a_boolean(self, api):
        link = api.client.get("/api/v1/search",
                              params={"q": "a", "active": "true"}).headers["Link"]
        assert "active=true" in link


# ── Rate-limit keying ──────────────────────────────────────────────────────

class TestClientIp:
    def _request(self, peer, forwarded=None):
        headers = {"x-forwarded-for": forwarded} if forwarded else {}
        return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)

    def test_proxy_peer_uses_rightmost_forwarded_entry(self):
        from africapep.api.limits import client_ip

        assert client_ip(self._request("172.18.0.1", "203.0.113.9")) == "203.0.113.9"
        # A caller-supplied entry sits to the left of the one nginx appended.
        assert client_ip(self._request("172.18.0.1", "1.1.1.1, 203.0.113.9")) == "203.0.113.9"
        assert client_ip(self._request("127.0.0.1", "203.0.113.9")) == "203.0.113.9"

    def test_public_peer_cannot_spoof(self):
        from africapep.api.limits import client_ip

        assert client_ip(self._request("8.8.8.8", "1.1.1.1")) == "8.8.8.8"

    def test_no_header_falls_back_to_peer(self):
        from africapep.api.limits import client_ip

        assert client_ip(self._request("172.18.0.1")) == "172.18.0.1"
        assert client_ip(SimpleNamespace(client=None, headers={})) == "unknown"

    def test_two_clients_behind_the_proxy_have_separate_buckets(self, api, monkeypatch):
        """Before: every caller shared the proxy's address and one bucket."""
        from africapep.api.routers import screen

        monkeypatch.setattr(screen, "_find_matches", lambda *a, **k: [])
        monkeypatch.setattr(screen, "_log_screening", lambda *a, **k: None)
        # TestClient's peer is the literal "testclient"; make it look proxied.
        monkeypatch.setattr("africapep.api.limits._is_proxy_address", lambda host: True)

        def post(ip):
            return api.client.post("/api/v1/screen", json={"name": "Kwame Mensah"},
                                   headers={"X-Forwarded-For": ip}).status_code

        assert [post("203.0.113.1") for _ in range(60)] == [200] * 60
        assert post("203.0.113.1") == 429
        assert post("203.0.113.2") == 200


# ── Configuration ──────────────────────────────────────────────────────────

class TestConfiguration:
    def test_lapsed_domain_is_not_a_default_cors_origin(self):
        from africapep.api import main

        assert not any("patrickaiafrica.com" in origin for origin in main._default_origins)

    def test_version_has_one_source(self, api):
        import africapep

        assert api.client.get("/").json()["version"] == africapep.__version__
        assert api.client.get("/health").json()["version"] == africapep.__version__


# ── Coverage ───────────────────────────────────────────────────────────────

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)


def _coverage_row(code, **values):
    row = dict(code=code, total=500, active=300, tier_1=50, tier_2=400, tier_3=50,
               active_tier_1=20, with_dob=250, active_without_position=3,
               last_updated=NOW - timedelta(days=1))
    row.update(values)
    return SimpleNamespace(**row)


class TestCoverage:
    def test_healthy_country_has_no_flags(self):
        from africapep.api.routers.coverage import build_coverage

        result = build_coverage([_coverage_row("GH")], None, NOW)
        ghana = next(c for c in result.countries if c.code == "GH")
        assert ghana.flags == []
        assert ghana.with_date_of_birth_pct == 50.0
        assert ghana.active_without_position_pct == 1.0

    def test_every_country_is_listed_even_without_data(self):
        from africapep.api.routers.coverage import build_coverage

        result = build_coverage([_coverage_row("GH")], None, NOW)
        assert result.total_countries == 54
        kenya = next(c for c in result.countries if c.code == "KE")
        assert kenya.total_peps == 0 and kenya.flags == ["no_data"]
        assert result.countries_flagged == 53

    @pytest.mark.parametrize("values,flag", [
        (dict(active_tier_1=0), "no_active_tier_1"),
        (dict(active_without_position=60), "active_without_position"),
        (dict(last_updated=NOW - timedelta(days=30)), "stale"),
        (dict(total=120, active=60), "low_coverage"),
    ])
    def test_flags(self, values, flag):
        from africapep.api.routers.coverage import build_coverage

        result = build_coverage([_coverage_row("GH", **values)], None, NOW)
        assert flag in next(c for c in result.countries if c.code == "GH").flags

    def test_last_scrape_exposes_status_but_not_error_text(self):
        from africapep.api.routers.coverage import build_coverage

        scrape = SimpleNamespace(status="PARTIAL", finished_at=NOW, records_processed=120000,
                                 error_message="could not connect to postgres://user:pw@host")
        result = build_coverage([], scrape, NOW)
        assert result.last_scrape == {"status": "PARTIAL", "finished_at": NOW.isoformat(),
                                      "records_processed": 120000}

    def test_endpoint(self, api):
        result = MagicMock()
        result.fetchall.return_value = [_coverage_row("GH")]
        result.fetchone.return_value = None
        api.db.execute.return_value = result
        resp = api.client.get("/api/v1/coverage")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total_countries"] == 54
        assert body["last_scrape"] is None
