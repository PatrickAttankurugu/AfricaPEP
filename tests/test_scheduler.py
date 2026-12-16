"""The scrape job must report what actually happened.

It used to log SUCCESS whenever it reached the end of the function, even if
every country failed, the graph write failed, or the Postgres sync failed.
The loop heartbeat reads ``scheduler_log`` to decide whether production is
healthy, so a false SUCCESS hides an outage.
"""
import sys
import types
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from africapep.scraper.base_scraper import RawPersonRecord


def _raw(name="Ama Owusu", qid="Q10"):
    return RawPersonRecord(
        full_name=name,
        title="Minister of Health",
        institution="Government of Ghana",
        country_code="GH",
        source_url=f"https://www.wikidata.org/wiki/{qid}",
        source_type="WIKIDATA",
        raw_text=f"{name} - Minister of Health",
        scraped_at=datetime(2026, 11, 22, tzinfo=timezone.utc),
        extra_fields={"wikidata_qid": qid, "is_current": True},
    )


@pytest.fixture
def job(monkeypatch):
    """run_wikidata_scraper with the network, graph and Postgres replaced."""
    neo4j_mod = types.ModuleType("africapep.database.neo4j_client")
    neo4j_mod.neo4j_client = MagicMock()
    monkeypatch.setitem(sys.modules, "africapep.database.neo4j_client", neo4j_mod)
    # jobs.py imports sync at module import, and sync imports the client.
    monkeypatch.delitem(sys.modules, "africapep.database.sync", raising=False)
    monkeypatch.delitem(sys.modules, "africapep.scheduler.jobs", raising=False)

    from africapep.scheduler import jobs
    from africapep.scraper.spiders import wikidata_scraper

    scrapers = {}

    def make_scraper(country_code):
        scraper = MagicMock()
        scraper.scrape.side_effect = scrapers[country_code]
        return scraper

    monkeypatch.setattr(wikidata_scraper, "COUNTRY_QIDS", {"GH": "Q117", "KE": "Q114"})
    monkeypatch.setattr(wikidata_scraper, "WikidataScraper", make_scraper)
    log_job = MagicMock()
    monkeypatch.setattr(jobs, "_log_job", log_job)
    sync = MagicMock(return_value=1)
    monkeypatch.setattr(jobs, "sync_all", sync)

    return types.SimpleNamespace(
        run=jobs.run_wikidata_scraper, scrapers=scrapers, log_job=log_job,
        sync=sync, neo4j=neo4j_mod.neo4j_client,
    )


def _logged(job):
    """(status, error_message) of the single scheduler_log entry written."""
    assert job.log_job.call_count == 1
    args, kwargs = job.log_job.call_args
    status = args[3]
    error = args[4] if len(args) > 4 else kwargs.get("error")
    return status, error


def test_all_countries_scraped_is_success(job):
    job.scrapers.update(GH=lambda: [_raw()], KE=lambda: [_raw("Jane Wanjiru", "Q11")])
    job.run()
    assert _logged(job) == ("SUCCESS", None)
    assert job.sync.called


def test_one_failed_country_is_partial_and_named(job):
    def boom():
        raise RuntimeError("SPARQL 504")

    job.scrapers.update(GH=lambda: [_raw()], KE=boom)
    job.run()
    status, error = _logged(job)
    assert status == "PARTIAL"
    assert "KE" in error


def test_every_country_failing_is_failed_and_writes_nothing(job):
    def boom():
        raise RuntimeError("SPARQL 504")

    job.scrapers.update(GH=boom, KE=boom)
    job.run()
    status, error = _logged(job)
    assert status == "FAILED"
    assert "GH" in error and "KE" in error
    assert not job.neo4j.upsert_person_batch.called


def test_graph_write_failure_is_failed(job):
    job.scrapers.update(GH=lambda: [_raw()], KE=lambda: [])
    job.neo4j.upsert_person_batch.side_effect = RuntimeError("neo4j down")
    job.run()
    status, error = _logged(job)
    assert status == "FAILED"
    assert "neo4j down" in error
    assert not job.sync.called


def test_sync_failure_after_a_good_scrape_is_partial(job):
    job.scrapers.update(GH=lambda: [_raw()], KE=lambda: [_raw("Jane Wanjiru", "Q11")])
    job.sync.side_effect = RuntimeError("postgres down")
    job.run()
    status, error = _logged(job)
    assert status == "PARTIAL"
    assert "postgres down" in error


def test_empty_scrape_is_not_reported_as_success(job):
    """Zero records from every country means the source was unreachable."""
    job.scrapers.update(GH=lambda: [], KE=lambda: [])
    job.run()
    status, _ = _logged(job)
    assert status == "FAILED"


def test_log_job_uses_patchable_helpers():
    """Guard: the module still exposes the names the fixture replaces."""
    with patch.dict(sys.modules, {"africapep.database.neo4j_client": MagicMock()}):
        sys.modules.pop("africapep.database.sync", None)
        sys.modules.pop("africapep.scheduler.jobs", None)
        from africapep.scheduler import jobs
        assert callable(jobs._log_job) and callable(jobs.sync_all)


def test_sync_job_waits_for_a_running_scrape(job):
    """The standalone sync must not run while the scrape is still writing."""
    from africapep.scheduler import jobs

    seen = []
    job.sync.side_effect = lambda: seen.append(jobs._pipeline_lock.locked()) or 1
    jobs.sync_neo4j_to_postgres()
    assert seen == [True]
    assert not jobs._pipeline_lock.locked()
