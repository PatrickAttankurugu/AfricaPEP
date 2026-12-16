"""The legacy exact-name Neo4j dedup must respect Wikidata identity.

scripts/dedup_neo4j.py groups Person nodes by full_name + nationality. Two
different people can share a name (Wikidata holds several "Ibrahim Abdullahi"
items for Nigeria), so a group that holds more than one distinct QID must not
be merged, and a QID-derived node must survive as the primary.
"""
import importlib.util
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load():
    path = os.path.join(_ROOT, "scripts", "dedup_neo4j.py")
    spec = importlib.util.spec_from_file_location("dedup_neo4j", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


plan_group = _load().plan_group


def test_two_distinct_qids_are_never_merged():
    assert plan_group([("wd:Q35538057", 3), ("wd:Q84712546", 1)]) is None


def test_two_distinct_qids_with_an_unidentified_node_are_skipped():
    # Which person the no-QID node belongs to is ambiguous: leave all three.
    assert plan_group([("wd:Q1", 2), ("wd:Q2", 2), ("uuid-1", 5)]) is None


def test_qid_node_is_kept_as_primary_even_with_fewer_positions():
    assert plan_group([("uuid-1", 5), ("wd:Q7", 1)]) == ("wd:Q7", ["uuid-1"])


def test_without_qids_the_node_with_most_positions_wins():
    assert plan_group([("uuid-1", 1), ("uuid-2", 4), ("uuid-3", 2)]) == (
        "uuid-2", ["uuid-1", "uuid-3"])


def test_repeated_same_qid_is_one_identity():
    assert plan_group([("wd:Q7", 1), ("wd:Q7", 1)]) is None  # nothing to merge


def test_dry_run_is_the_default():
    module = _load()
    assert module.parse_args([]).apply is False
    assert module.parse_args(["--apply"]).apply is True
