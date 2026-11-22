"""Identity, active-status and provenance invariants of the entity resolver.

These cover defects observed in production in November 2026:

- Two people with different Wikidata QIDs and similar names were fuzzy-merged
  (the sitting King Mohammed VI was absorbed into Mohammed V, who died in
  1961), leaving one profile "active" with no current position and the other
  frozen at its last independent scrape.
- ``is_active_pep`` was sticky: once any merged row was current it stayed
  true, even when every held position had ended.
- A repeat term of the same office was dropped as a duplicate, losing the
  current term when the ended one was seen first.
- SourceRecord ids were random, so every flush minted a new provenance node
  per row (29.7 million source rows for 52 thousand profiles).
"""
from datetime import datetime, timezone
from unittest.mock import MagicMock

from africapep.pipeline.normaliser import NormalisedRecord, generate_name_variants
from africapep.pipeline.resolver import EntityResolver


def _record(name, *, qid="", title="King of Morocco", institution="Monarchy of Morocco",
            country="MA", is_current=True, start=None, end=None, dod=None,
            source_type="WIKIDATA", source_url=None):
    extra = {
        "is_current": is_current,
        "start_date": start,
        "end_date": end,
        "date_of_death": dod,
    }
    if qid:
        extra["wikidata_qid"] = qid
    return NormalisedRecord(
        full_name=name,
        name_variants=generate_name_variants(name),
        title=title,
        institution=institution,
        branch="EXECUTIVE",
        country_code=country,
        date_of_birth=None,
        source_url=source_url or (
            f"https://www.wikidata.org/wiki/{qid}" if qid else "https://example.org/members"
        ),
        source_type=source_type,
        raw_text=f"{name} - {title}",
        scraped_at=datetime(2026, 11, 22, tzinfo=timezone.utc),
        extra_fields=extra,
    )


class TestDistinctQidsNeverMerge:
    def test_similar_names_with_different_qids_stay_separate(self):
        resolver = EntityResolver()
        grandfather = resolver.add(_record(
            "Mohammed V of Morocco", qid="Q193874", is_current=False,
            start="1957-08-14", end="1961-02-26", dod="1961-02-26"), 1)
        grandson = resolver.add(_record(
            "Mohammed VI of Morocco", qid="Q57553", start="1999-07-23"), 1)

        assert grandfather == "wd:Q193874"
        assert grandson == "wd:Q57553"
        assert len(resolver.entities) == 2

    def test_second_qid_keeps_its_own_positions_and_status(self):
        resolver = EntityResolver()
        resolver.add(_record(
            "Mohammed V of Morocco", qid="Q193874", is_current=False,
            start="1957-08-14", end="1961-02-26", dod="1961-02-26"), 1)
        resolver.add(_record(
            "Mohammed VI of Morocco", qid="Q57553", start="1999-07-23"), 1)

        dead = resolver.entities["wd:Q193874"]
        living = resolver.entities["wd:Q57553"]
        assert dead.is_active_pep is False
        assert living.is_active_pep is True
        assert [p["is_current"] for p in living.positions] == [True]
        assert "Mohammed VI of Morocco" not in dead.name_variants

    def test_distinct_qids_are_not_queued_as_potential_duplicates(self):
        """Wikidata already asserts these are two people; do not flag them."""
        resolver = EntityResolver()
        resolver.add(_record("Mohammed V of Morocco", qid="Q193874"), 1)
        resolver.add(_record("Mohammed VI of Morocco", qid="Q57553"), 1)
        assert resolver.duplicates == []

    def test_record_without_qid_still_merges_into_qid_entity(self):
        """A national-source row (no QID) corroborates an existing person."""
        resolver = EntityResolver()
        first = resolver.add(_record(
            "Kwame Mensah", qid="Q1", title="Member of Parliament",
            institution="Parliament of Ghana", country="GH"), 2)
        second = resolver.add(_record(
            "Kwame Mensah", title="Member of Parliament",
            institution="Parliament of Ghana", country="GH",
            source_type="PARLIAMENT"), 2)
        assert first == second == "wd:Q1"
        assert len(resolver.entities) == 1

    def test_qid_record_adopts_matching_entity_without_qid(self):
        """Later QID rows for an adopted entity take the QID fast path."""
        resolver = EntityResolver()
        national = resolver.add(_record(
            "Kwame Mensah", title="Member of Parliament",
            institution="Parliament of Ghana", country="GH",
            source_type="PARLIAMENT"), 2)
        wikidata = resolver.add(_record(
            "Kwame Mensah", qid="Q1", title="Member of Parliament",
            institution="Parliament of Ghana", country="GH"), 2)
        assert national == wikidata
        # A different person with a near-identical name and another QID must
        # not be folded into the adopted entity.
        other = resolver.add(_record(
            "Kwame Mensa", qid="Q2", title="Member of Parliament",
            institution="Parliament of Ghana", country="GH"), 2)
        assert other == "wd:Q2"
        assert len(resolver.entities) == 2


class TestActiveStatusFollowsPositions:
    def test_all_positions_ended_means_inactive(self):
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", title="Minister of Health",
                             country="GH", is_current=False, end="2020-01-06"), 1)
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", is_current=False, end="2024-01-06"), 2)
        assert resolver.entities["wd:Q10"].is_active_pep is False

    def test_a_later_current_position_reactivates(self):
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", title="Minister of Health",
                             country="GH", is_current=False, end="2020-01-06"), 1)
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH"), 2)
        assert resolver.entities["wd:Q10"].is_active_pep is True

    def test_death_ends_every_position(self):
        """A row that knows the person died overrides rows that did not."""
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", title="Minister of Health",
                             country="GH"), 1)
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", is_current=False, dod="2021-03-01"), 2)
        entity = resolver.entities["wd:Q10"]
        assert entity.is_active_pep is False
        assert all(p["is_current"] is False for p in entity.positions)


class TestRepeatTermsOfTheSameOffice:
    def test_current_term_survives_when_ended_term_seen_first(self):
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", is_current=False,
                             start="2017-01-07", end="2021-01-06"), 2)
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", start="2021-01-07"), 2)
        entity = resolver.entities["wd:Q10"]
        assert len(entity.positions) == 1
        position = entity.positions[0]
        assert position["is_current"] is True
        assert position["start_date"] == "2021-01-07"
        assert position["end_date"] is None
        assert entity.is_active_pep is True

    def test_current_term_survives_when_ended_term_seen_last(self):
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", start="2021-01-07"), 2)
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", is_current=False,
                             start="2017-01-07", end="2021-01-06"), 2)
        position = resolver.entities["wd:Q10"].positions[0]
        assert position["is_current"] is True
        assert position["start_date"] == "2021-01-07"

    def test_two_ended_terms_keep_the_most_recent(self):
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", is_current=False,
                             start="2009-01-07", end="2013-01-06"), 2)
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH", is_current=False,
                             start="2013-01-07", end="2017-01-06"), 2)
        position = resolver.entities["wd:Q10"].positions[0]
        assert position["end_date"] == "2017-01-06"
        assert position["is_current"] is False

    def test_similar_but_distinct_offices_are_both_kept(self):
        """'7th' and '8th' Parliament differ by one character but are two offices."""
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", country="GH", is_current=False,
                             title="Member of the 7th Parliament of Ghana",
                             end="2021-01-06"), 2)
        resolver.add(_record("Ama Owusu", qid="Q10", country="GH",
                             title="Member of the 8th Parliament of Ghana"), 2)
        entity = resolver.entities["wd:Q10"]
        assert len(entity.positions) == 2
        assert entity.is_active_pep is True


class TestSourceRecordsAreIdempotent:
    def _flush(self, resolver):
        client = MagicMock()
        resolver.flush_to_neo4j(client)
        sources = client.batch_create_source_records.call_args[0][0]
        links = client.batch_link_person_source.call_args[0][0]
        return sources, links

    def _resolver(self):
        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", title="Minister of Health",
                             country="GH"), 1)
        resolver.add(_record("Ama Owusu", qid="Q10", title="Member of Parliament",
                             country="GH"), 2)
        return resolver

    def test_one_source_node_per_person_and_url(self):
        sources, links = self._flush(self._resolver())
        assert len(sources) == 1
        assert len(links) == 1

    def test_source_ids_are_stable_across_runs(self):
        first, _ = self._flush(self._resolver())
        second, _ = self._flush(self._resolver())
        assert first[0]["id"] == second[0]["id"]

    def test_different_urls_stay_separate(self):
        resolver = self._resolver()
        resolver.add(_record("Ama Owusu", title="Member of Parliament", country="GH",
                             institution="Parliament of Ghana", source_type="PARLIAMENT",
                             source_url="https://www.parliament.gh/members"), 2)
        sources, _ = self._flush(resolver)
        assert {s["source_type"] for s in sources} == {"WIKIDATA", "PARLIAMENT"}

    def test_same_url_for_two_people_gives_two_nodes(self):
        """A members list page backs many people; each keeps their own node."""
        resolver = EntityResolver()
        for name in ("Ama Owusu", "Kofi Boateng"):
            resolver.add(_record(name, title="Member of Parliament", country="GH",
                                 institution="Parliament of Ghana",
                                 source_type="PARLIAMENT",
                                 source_url="https://www.parliament.gh/members"), 2)
        sources, links = self._flush(resolver)
        assert len({s["id"] for s in sources}) == 2
        assert len(links) == 2


class TestFlushFailuresAreNotSwallowed:
    def test_write_error_propagates(self):
        import pytest

        resolver = EntityResolver()
        resolver.add(_record("Ama Owusu", qid="Q10", country="GH"), 1)
        client = MagicMock()
        client.upsert_person_batch.side_effect = RuntimeError("neo4j down")
        with pytest.raises(RuntimeError):
            resolver.flush_to_neo4j(client)
