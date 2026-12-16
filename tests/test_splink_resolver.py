"""Tests for the Splink probabilistic dedup pass.

The policy layer is pure Python and always tested. The Splink model layer is
exercised only when Splink is installed (importorskip), since it is an offline
batch dependency kept out of the runtime image.
"""
import pytest

from africapep.pipeline.splink_resolver import (
    PairAction,
    classify_pair,
    is_corroborated,
    decide_pairs,
    metaphone_name_key,
    phonetic_surname_key,
)


# ── Policy layer (always runs) ──

def test_classify_pair_auto_merge_requires_corroboration():
    # High probability + corroboration -> auto-merge
    assert classify_pair(0.995, True, automerge_prob=0.99, review_prob=0.90) \
        == PairAction.AUTO_MERGE
    # High probability WITHOUT corroboration -> review, never auto-merge
    assert classify_pair(0.995, False, automerge_prob=0.99, review_prob=0.90) \
        == PairAction.REVIEW


def test_classify_pair_review_band():
    assert classify_pair(0.95, True, automerge_prob=0.99, review_prob=0.90) \
        == PairAction.REVIEW
    assert classify_pair(0.90, False, automerge_prob=0.99, review_prob=0.90) \
        == PairAction.REVIEW


def test_classify_pair_ignore_below_review():
    assert classify_pair(0.89, True, automerge_prob=0.99, review_prob=0.90) \
        == PairAction.IGNORE
    assert classify_pair(0.10, True) == PairAction.IGNORE


def test_is_corroborated_by_dob():
    a = {"date_of_birth": "1960-01-01", "position": ""}
    b = {"date_of_birth": "1960-01-01", "position": ""}
    assert is_corroborated(a, b) is True


def test_is_corroborated_by_position():
    a = {"date_of_birth": "", "position": "Minister of Finance @ Ministry"}
    b = {"date_of_birth": "", "position": "Minister of Finance @ Ministry"}
    assert is_corroborated(a, b) is True


def test_not_corroborated_when_signals_differ_or_missing():
    assert is_corroborated(
        {"date_of_birth": "1960-01-01", "position": "President @ Govt"},
        {"date_of_birth": "1975-05-05", "position": "Footballer @ Club"},
    ) is False
    # Missing on both sides cannot corroborate
    assert is_corroborated({"date_of_birth": "", "position": ""},
                           {"date_of_birth": "", "position": ""}) is False


def test_decide_pairs_routes_with_corroboration_lookup():
    rows = {
        "a": {"date_of_birth": "1942-12-17", "position": "President @ Govt"},
        "b": {"date_of_birth": "1942-12-17", "position": "President @ Govt"},
        "c": {"date_of_birth": "1990-01-01", "position": "Mayor @ City"},
    }
    decisions = decide_pairs(
        [("a", "b", 0.999), ("a", "c", 0.92)], rows,
        automerge_prob=0.99, review_prob=0.90,
    )
    by_pair = {(d.id_a, d.id_b): d for d in decisions}
    assert by_pair[("a", "b")].action == PairAction.AUTO_MERGE
    assert by_pair[("a", "b")].corroborated is True
    assert by_pair[("a", "c")].action == PairAction.REVIEW  # corro False, mid prob


def test_phonetic_feature_helpers():
    # Same-sounding surnames share a phonetic surname key
    assert phonetic_surname_key("Sory Kaba") == phonetic_surname_key("Sori Kabba")
    assert metaphone_name_key("Mohammed Buhari") == metaphone_name_key("Muhammad Buhari")
    assert phonetic_surname_key("") == ""
    assert metaphone_name_key("") == ""


def test_prepare_dataframe_nulls_blank_keys_for_non_latin():
    """Non-Latin names yield NULL phonetic keys, not '' (prevents false merges).

    jellyfish.metaphone() returns '' for Arabic/Tigrinya names. If stored as
    '', an ExactMatch level treats ''=='' as a phonetic match and fires for
    EVERY such pair -> mass false merges. They must be NULL/None instead.
    """
    pytest.importorskip("pandas")
    from africapep.pipeline.splink_resolver import prepare_dataframe

    rows = [
        {"neo4j_id": "wd:Q1", "full_name": "محفوظ حلمى",
         "date_of_birth": "", "nationality": "EG", "position": ""},
        {"neo4j_id": "wd:Q2", "full_name": "ماهر مهران",
         "date_of_birth": "", "nationality": "EG", "position": ""},
    ]
    df = prepare_dataframe(rows)
    # Arabic names cannot be metaphone-encoded -> keys must be None, not ""
    assert df["metaphone_name"].isna().all()
    assert df["phonetic_surname"].isna().all()
    # Blank DOB must be None, not "" (else ""=="" is a false DOB match)
    assert df["date_of_birth"].isna().all()


# ── Model layer (requires Splink) ──

def test_splink_model_clusters_true_duplicates():
    pytest.importorskip("splink")
    from africapep.pipeline.splink_resolver import (
        prepare_dataframe, train_linker, predict_pairs,
    )

    rows = [
        {"neo4j_id": "wd:Q1", "full_name": "Mohammed Buhari",
         "date_of_birth": "1942-12-17", "nationality": "NG", "position": "President @ Govt"},
        {"neo4j_id": "wd:Q2", "full_name": "Muhammadu Buhari",
         "date_of_birth": "1942-12-17", "nationality": "NG", "position": "President @ Govt"},
        {"neo4j_id": "wd:Q3", "full_name": "Sory Kaba",
         "date_of_birth": "1960-01-01", "nationality": "GN", "position": "Director @ Govt"},
        {"neo4j_id": "wd:Q4", "full_name": "Sori Kabba",
         "date_of_birth": "1960-01-01", "nationality": "GN", "position": "Director @ Govt"},
        {"neo4j_id": "wd:Q5", "full_name": "Paul Biya",
         "date_of_birth": "1933-02-13", "nationality": "CM", "position": "President @ Govt"},
        {"neo4j_id": "wd:Q6", "full_name": "Franck Biya",
         "date_of_birth": "1971-01-01", "nationality": "CM", "position": "Businessman @ Co"},
        {"neo4j_id": "wd:Q7", "full_name": "Nelson Mandela",
         "date_of_birth": "1918-07-18", "nationality": "ZA", "position": "President @ Govt"},
        {"neo4j_id": "wd:Q8", "full_name": "Ellen Johnson",
         "date_of_birth": "1938-10-29", "nationality": "LR", "position": "President @ Govt"},
    ]
    import warnings
    warnings.filterwarnings("ignore")
    df = prepare_dataframe(rows)
    linker = train_linker(df)
    pairs = predict_pairs(linker, threshold=0.5)
    matched = {tuple(sorted((a, b))) for a, b, _ in pairs}

    # True cross-spelling duplicates must be linked.
    assert ("wd:Q1", "wd:Q2") in matched, "Buhari variants should link"
    assert ("wd:Q3", "wd:Q4") in matched, "Kaba variants should link"
    # Distinct people must NOT be linked.
    assert ("wd:Q5", "wd:Q6") not in matched, "Paul/Franck Biya must not merge"
    assert ("wd:Q7", "wd:Q8") not in matched, "unrelated must not merge"


def test_splink_does_not_merge_different_non_latin_names():
    """Different Arabic names (un-encodable phonetically) must not link.

    Regression guard for the empty-metaphone false-merge bug found on prod
    data, where every Arabic pair scored as a phonetic match.
    """
    pytest.importorskip("splink")
    from africapep.pipeline.splink_resolver import (
        prepare_dataframe, train_linker, predict_pairs,
    )
    import warnings
    warnings.filterwarnings("ignore")

    rows = [
        {"neo4j_id": "wd:Q1", "full_name": "محفوظ حلمى",
         "date_of_birth": "", "nationality": "EG", "position": ""},
        {"neo4j_id": "wd:Q2", "full_name": "ماهر مهران",
         "date_of_birth": "", "nationality": "EG", "position": ""},
        {"neo4j_id": "wd:Q3", "full_name": "حسن شحاتة",
         "date_of_birth": "", "nationality": "EG", "position": ""},
        # A genuine Latin-script duplicate so the model still has a positive.
        {"neo4j_id": "wd:Q4", "full_name": "Mohammed Buhari",
         "date_of_birth": "1942-12-17", "nationality": "NG", "position": "President @ Govt"},
        {"neo4j_id": "wd:Q5", "full_name": "Muhammadu Buhari",
         "date_of_birth": "1942-12-17", "nationality": "NG", "position": "President @ Govt"},
    ]
    df = prepare_dataframe(rows)
    linker = train_linker(df)
    matched = {tuple(sorted((a, b))) for a, b, _ in predict_pairs(linker, threshold=0.5)}

    # No pair among the three DIFFERENT Arabic names may be linked.
    for pair in [("wd:Q1", "wd:Q2"), ("wd:Q1", "wd:Q3"), ("wd:Q2", "wd:Q3")]:
        assert pair not in matched, f"different Arabic names must not merge: {pair}"


def test_distinct_qids_are_never_auto_merged():
    """Mohammed V and Mohammed VI share an office, so position corroborates
    the name, but Wikidata holds them as two people. Same rule as the
    incremental resolver: distinct QIDs never auto-merge. They go to review,
    where a genuine Wikidata duplicate can be fixed at the source."""
    rows = {
        "wd:Q193874": {"date_of_birth": "1909-08-10", "position": "King of Morocco @ Morocco"},
        "wd:Q57553": {"date_of_birth": "1963-08-21", "position": "King of Morocco @ Morocco"},
    }
    decisions = decide_pairs([("wd:Q193874", "wd:Q57553", 0.999)], rows,
                             automerge_prob=0.99, review_prob=0.90)
    assert decisions[0].corroborated is True
    assert decisions[0].action == PairAction.REVIEW


def test_record_without_qid_can_still_auto_merge_into_qid_record():
    rows = {
        "wd:Q1": {"date_of_birth": "1950-01-01", "position": "Minister @ Govt"},
        "3f1c2a54-0000-0000-0000-000000000000": {"date_of_birth": "1950-01-01",
                                                 "position": "Minister @ Govt"},
    }
    decisions = decide_pairs([("wd:Q1", "3f1c2a54-0000-0000-0000-000000000000", 0.999)],
                             rows, automerge_prob=0.99, review_prob=0.90)
    assert decisions[0].action == PairAction.AUTO_MERGE
