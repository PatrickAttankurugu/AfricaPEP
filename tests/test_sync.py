"""Tests for sync_all() and helpers in africapep.database.sync."""
import sys
import json
import uuid as uuid_mod
from unittest.mock import MagicMock, patch

from tests.conftest import sample_person_neo4j

# Mock the neo4j driver before importing sync (not installed in test env)
if "neo4j" not in sys.modules:
    sys.modules["neo4j"] = MagicMock()

_mock_neo4j_client_mod = MagicMock()
sys.modules.setdefault("africapep.database.neo4j_client", _mock_neo4j_client_mod)

from africapep.database.sync import _deterministic_id, _parse_date, sync_all  # noqa: E402


def _person_upsert_params(db):
    """Bound parameters of the pep_profiles upsert (not simply the last call)."""
    for call in db.execute.call_args_list:
        if "INSERT INTO pep_profiles" in str(call[0][0]):
            return call[0][1]
    raise AssertionError("no pep_profiles upsert was executed")


class TestDeterministicId:
    def test_returns_valid_uuid(self):
        result = _deterministic_id("person-001")
        parsed = uuid_mod.UUID(result)
        assert str(parsed) == result

    def test_same_input_same_output(self):
        assert _deterministic_id("person-001") == _deterministic_id("person-001")

    def test_different_input_different_output(self):
        assert _deterministic_id("person-001") != _deterministic_id("person-002")

    def test_idempotent_across_calls(self):
        results = {_deterministic_id("some-stable-id") for _ in range(50)}
        assert len(results) == 1


class TestSyncAllHappyPath:
    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_sync_persons_calls_upsert(self, mock_neo4j, mock_get_db):
        person = sample_person_neo4j()
        mock_neo4j.run.side_effect = [[person], []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        synced = sync_all()
        assert synced == 1
        assert db.execute.call_count >= 1

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_sync_multiple_persons(self, mock_neo4j, mock_get_db):
        persons = [
            sample_person_neo4j(person_id="p1", full_name="Person One"),
            sample_person_neo4j(person_id="p2", full_name="Person Two"),
            sample_person_neo4j(person_id="p3", full_name="Person Three"),
        ]
        mock_neo4j.run.side_effect = [persons, []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        assert sync_all() == 3

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_sync_returns_zero_for_empty(self, mock_neo4j, mock_get_db):
        mock_neo4j.run.side_effect = [[], []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        assert sync_all() == 0


class TestSyncAllMissingFields:
    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_none_full_name_defaults_to_empty(self, mock_neo4j, mock_get_db):
        person = sample_person_neo4j()
        person["full_name"] = None
        mock_neo4j.run.side_effect = [[person], []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        assert sync_all() == 1
        call_params = _person_upsert_params(db)
        assert call_params["full_name"] == ""

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_none_name_variants_defaults_to_list(self, mock_neo4j, mock_get_db):
        person = sample_person_neo4j()
        person["name_variants"] = None
        mock_neo4j.run.side_effect = [[person], []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        assert sync_all() == 1
        call_params = _person_upsert_params(db)
        assert call_params["name_variants"] == []

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_none_dob_handled(self, mock_neo4j, mock_get_db):
        person = sample_person_neo4j()
        person["date_of_birth"] = None
        mock_neo4j.run.side_effect = [[person], []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        assert sync_all() == 1
        call_params = _person_upsert_params(db)
        assert call_params["dob"] is None

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_duplicate_positions_collapsed(self, mock_neo4j, mock_get_db):
        person = sample_person_neo4j()
        duplicate = {"title": "Minister of Public Health", "institution": "Govt",
                     "country": "TD", "branch": "EXECUTIVE"}
        other = {"title": "Minister of Finance", "institution": "Govt",
                 "country": "TD", "branch": "EXECUTIVE"}
        person["current_positions"] = [duplicate, dict(duplicate), other, dict(duplicate)]
        mock_neo4j.run.side_effect = [[person], []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        assert sync_all() == 1
        call_params = _person_upsert_params(db)
        positions = json.loads(call_params["positions"])
        assert positions == [duplicate, other]

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_positions_without_title_filtered(self, mock_neo4j, mock_get_db):
        person = sample_person_neo4j()
        person["current_positions"] = [
            {"title": "President", "institution": "Govt", "country": "NG", "branch": "EXECUTIVE"},
            {"title": None, "institution": "Unknown", "country": "NG", "branch": ""},
            {"institution": "No Title", "country": "NG"},
        ]
        mock_neo4j.run.side_effect = [[person], []]

        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        assert sync_all() == 1
        call_params = _person_upsert_params(db)
        positions = json.loads(call_params["positions"])
        assert len(positions) == 1
        assert positions[0]["title"] == "President"


class TestParseDate:
    def test_iso_format(self):
        assert _parse_date("1965-03-12") == "1965-03-12"

    def test_datetime_format(self):
        assert _parse_date("1965-03-12T10:00:00") == "1965-03-12"

    def test_none_returns_none(self):
        assert _parse_date(None) is None

    def test_empty_string_returns_none(self):
        assert _parse_date("") is None

    def test_unrecognised_format_returns_none(self):
        assert _parse_date("not-a-date") is None


def _db():
    db = MagicMock()
    db.__enter__ = MagicMock(return_value=db)
    db.__exit__ = MagicMock(return_value=False)
    return db


def _source(**overrides):
    src = {
        "id": "src-1",
        "source_url": "https://www.wikidata.org/wiki/Q1",
        "source_type": "WIKIDATA",
        "country": "GH",
        "scraped_at": "2026-11-22T02:00:00+00:00",
        "raw_text": "Kwame Mensah - Minister of Finance",
    }
    src.update(overrides)
    return src


def _source_statements(db):
    """(sql, params) for every statement that touches source_records."""
    return [
        (str(c[0][0]), c[0][1] if len(c[0]) > 1 else None)
        for c in db.execute.call_args_list
        if "source_records" in str(c[0][0])
    ]


class TestSourceRecordSyncIsIdempotent:
    """Re-syncing must not add a second Postgres row for the same source.

    The old insert used a fresh uuid4 primary key with ON CONFLICT DO NOTHING,
    so the conflict never fired and every sync re-inserted every source node.
    """

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_existing_source_is_updated_not_reinserted(self, mock_neo4j, mock_get_db):
        mock_neo4j.run.side_effect = [[], [_source()]]
        db = _db()
        db.execute.return_value.rowcount = 1  # the UPDATE found the row
        mock_get_db.return_value = db

        sync_all()

        statements = _source_statements(db)
        assert any(sql.lstrip().upper().startswith("UPDATE") for sql, _ in statements)
        assert not any(sql.lstrip().upper().startswith("INSERT") for sql, _ in statements)

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_new_source_is_inserted_with_a_stable_id(self, mock_neo4j, mock_get_db):
        ids = []
        for _ in range(2):
            mock_neo4j.run.side_effect = [[], [_source()]]
            db = _db()
            db.execute.return_value.rowcount = 0  # nothing to update yet
            mock_get_db.return_value = db
            sync_all()
            inserts = [p for sql, p in _source_statements(db)
                       if sql.lstrip().upper().startswith("INSERT")]
            assert len(inserts) == 1
            ids.append(inserts[0]["id"])
        assert ids[0] == ids[1]

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_only_sources_newer_than_the_watermark_are_read(self, mock_neo4j, mock_get_db):
        from datetime import datetime, timezone

        mock_neo4j.run.side_effect = [[], []]
        db = _db()
        db.execute.return_value.scalar.return_value = datetime(
            2026, 11, 15, 2, 0, tzinfo=timezone.utc)
        mock_get_db.return_value = db

        sync_all()

        query, params = mock_neo4j.run.call_args_list[1][0]
        assert "$since" in query
        # 36 hours before the newest mirrored scrape, so a sync that overlapped
        # a scrape still picks up the batches written after it.
        assert params == {"since": "2026-11-13T14:00:00+00:00"}

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_first_sync_reads_every_source(self, mock_neo4j, mock_get_db):
        mock_neo4j.run.side_effect = [[], []]
        db = _db()
        db.execute.return_value.scalar.return_value = None
        mock_get_db.return_value = db

        sync_all()

        assert "$since" not in mock_neo4j.run.call_args_list[1][0][0]

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_null_raw_text_does_not_crash(self, mock_neo4j, mock_get_db):
        mock_neo4j.run.side_effect = [[], [_source(raw_text=None)]]
        db = _db()
        db.execute.return_value.rowcount = 0
        mock_get_db.return_value = db

        sync_all()

        inserts = [p for sql, p in _source_statements(db)
                   if sql.lstrip().upper().startswith("INSERT")]
        assert inserts[0]["text"] == ""
