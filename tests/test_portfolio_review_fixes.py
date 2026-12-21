"""Regression tests for faults found in the December 2026 review of the live demo.

1. A second term of the same office was dropped by the scraper, so a person
   re-elected to an office they held before (John Mahama, President of Ghana
   2012-2017 and again from 7 January 2025) kept only whichever term Wikidata
   returned first.
2. Screening ranked a different person above the right one because whole-string
   Jaro-Winkler rewards a shared first name ("John Mahama" scored 0.95 against
   "John Marnham").
3. Institution names were title-cased with str.title(), which writes "4Th".
4. A person holding a current office could be flagged inactive, because the
   flag was stored from one scrape run while positions accumulate across runs.
"""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch


def _binding(start=None, end=None, position="President of Ghana"):
    b = {
        "person": {"value": "http://www.wikidata.org/entity/Q50678"},
        "personLabel": {"value": "John Mahama"},
        "positionLabel": {"value": position},
        "institutionLabel": {"value": "Cabinet of Ghana"},
    }
    if start:
        b["start"] = {"value": f"{start}T00:00:00Z"}
    if end:
        b["end"] = {"value": f"{end}T00:00:00Z"}
    return b


class TestRepeatTermsReachTheResolver:
    def test_both_terms_of_the_same_office_are_emitted(self):
        from africapep.scraper.spiders.wikidata_scraper import WikidataScraper

        scraper = WikidataScraper(country_code="GH")
        now = datetime.now(timezone.utc)
        seen: set = set()
        old = scraper._binding_to_record(_binding("2012-07-24", "2017-01-07"), now, seen)
        new = scraper._binding_to_record(_binding("2025-01-07"), now, seen)
        assert old is not None and new is not None
        assert new.extra_fields["is_current"] is True

    def test_the_same_term_from_two_query_branches_is_still_emitted_once(self):
        from africapep.scraper.spiders.wikidata_scraper import WikidataScraper

        scraper = WikidataScraper(country_code="GH")
        now = datetime.now(timezone.utc)
        seen: set = set()
        assert scraper._binding_to_record(_binding("2025-01-07"), now, seen) is not None
        assert scraper._binding_to_record(_binding("2025-01-07"), now, seen) is None

    def test_resolver_keeps_the_current_term_whichever_arrives_first(self):
        from africapep.pipeline.normaliser import normalise_record
        from africapep.pipeline.resolver import EntityResolver
        from africapep.scraper.spiders.wikidata_scraper import WikidataScraper

        for order in ((("2012-07-24", "2017-01-07"), ("2025-01-07", None)),
                      (("2025-01-07", None), ("2012-07-24", "2017-01-07"))):
            scraper = WikidataScraper(country_code="GH")
            now = datetime.now(timezone.utc)
            seen: set = set()
            resolver = EntityResolver()
            for start, end in order:
                raw = scraper._binding_to_record(_binding(start, end), now, seen)
                resolver.add(normalise_record(raw), pep_tier=1)
            (entity,) = resolver.entities.values()
            assert entity.is_active_pep is True
            (office,) = entity.positions
            assert office["is_current"] is True


class TestScreeningScore:
    def test_a_shared_first_name_does_not_outrank_the_right_person(self):
        from africapep.pipeline.scoring import screening_components

        right = screening_components("John Mahama", "John Dramani Mahama").best
        other_john = screening_components("John Mahama", "John Marnham").best
        assert right > other_john
        assert other_john < 0.85

    def test_order_initials_and_punctuation_still_match(self):
        from africapep.pipeline.scoring import screening_components

        for a, b in [("John Mahama", "Mahama, John"), ("John Mahama", "J. Mahama"),
                     ("Félix Tshisekedi", "Felix Tshisekedi")]:
            assert screening_components(a, b).best >= 0.9, (a, b)

    def test_a_fuller_name_ranks_above_a_partial_one_at_the_same_score(self):
        from africapep.pipeline.scoring import screening_components

        exact = screening_components("John Mahama", "John Mahama")
        partial = screening_components("John", "John Mahama")
        assert exact.best == partial.best == 1.0
        assert exact.coverage > partial.coverage

    def test_unrelated_and_empty_names(self):
        from africapep.pipeline.scoring import screening_components

        assert screening_components("Nelson Mandela", "Paul Kagame").best < 0.6
        assert screening_components("", "Paul Kagame").best == 0.0

    def test_resolver_scores_are_unchanged(self):
        # Entity resolution keeps its precision-first scorer.
        from africapep.pipeline.scoring import hybrid_name_score, name_match_components

        assert hybrid_name_score("John Mahama", "John Marnham") > 0.9
        assert name_match_components("John Mahama", "John Marnham").orthographic > 0.9


def test_institution_casing_keeps_ordinals_lower_case():
    from africapep.pipeline.normaliser import normalise_institution

    assert (normalise_institution("member of the 4th parliament of the 4th republic of ghana")
            == "Member of the 4th Parliament of the 4th Republic of Ghana")
    assert normalise_institution("cabinet of ghana") == "Cabinet of Ghana"
    assert normalise_institution("ECOWAS commission") == "ECOWAS Commission"


class TestActiveFlagFollowsCurrentPositions:
    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_sync_marks_a_holder_of_a_current_office_active(self, mock_neo4j, mock_get_db):
        from africapep.database.sync import sync_all

        person = {
            "id": "wd:Q50678", "full_name": "John Mahama", "name_variants": [],
            "date_of_birth": "1958-11-29", "nationality": "GH", "pep_tier": 1,
            "is_active_pep": False,
            "current_positions": [{"title": "President of Ghana", "institution": "Cabinet of Ghana",
                                   "country": "GH", "branch": "EXECUTIVE"}],
        }
        mock_neo4j.run.side_effect = [[person], []]
        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        sync_all()
        params = db.execute.call_args_list[0].args[1]
        assert params["is_active"] is True

    @patch("africapep.database.sync.get_db")
    @patch("africapep.database.sync.neo4j_client")
    def test_sync_keeps_a_person_with_no_current_office_inactive(self, mock_neo4j, mock_get_db):
        from africapep.database.sync import sync_all

        person = {
            "id": "wd:Q1", "full_name": "Former Minister", "name_variants": [],
            "date_of_birth": None, "nationality": "GH", "pep_tier": 1,
            "is_active_pep": False, "current_positions": [],
        }
        mock_neo4j.run.side_effect = [[person], []]
        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = db

        sync_all()
        assert db.execute.call_args_list[0].args[1]["is_active"] is False
