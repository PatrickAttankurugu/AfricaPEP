"""Evaluate name-matching quality on QID-grounded labeled pairs.

Ground truth comes from Wikidata QIDs: name variants that share a QID are the
same person (positive pairs); names under different QIDs are different people
(negative pairs). The hardest -- and most informative -- negatives are different
people in the *same blocking bucket* (country + surname initial), which is
exactly where entity resolution confuses people.

Reports, for both the orthographic-only baseline and the orthographic+phonetic
policy:
  - precision / recall / F1 at a screening threshold,
  - a precision-recall curve across thresholds,
  - merge-precision: of pairs a merge rule would auto-merge, the fraction that
    are truly the same person. Compares the name-only orthographic merge gate
    against a phonetic-alone gate. On the current fixture neither is precise
    enough to merge on by itself, which is why resolution requires a second
    signal.

Run:
    python -m scripts.eval_name_matching                 # built-in fixture set
    python -m scripts.eval_name_matching pairs.json      # custom labeled pairs
where pairs.json is a list of {"a": str, "b": str, "same": bool}. Optional keys:
"category" (reported per category) and "scored" (false leaves the pair out).
The committed fixture is built by scripts/build_eval_pairs.py, which records
the labelling rule for every pair.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from africapep.pipeline.scoring import name_match_components, screening_components  # noqa: E402

# Thresholds mirrored from the resolver so the harness measures the real rules.
MERGE_THRESHOLD = 0.85
PHONETIC_MERGE_THRESHOLD = 0.90
SCREENING_THRESHOLD = 0.75
# A high precision threshold where transliteration variants fall just below the
# orthographic bar; phonetic recovers them here.
HIGH_THRESHOLD = 0.90


@dataclass
class Pair:
    a: str
    b: str
    same: bool
    category: str = ""


@dataclass
class Metrics:
    precision: float
    recall: float
    f1: float
    tp: int
    fp: int
    fn: int
    tn: int


def _metrics(pairs: list[Pair], predict_same) -> Metrics:
    tp = fp = fn = tn = 0
    for p in pairs:
        pred = predict_same(p.a, p.b)
        if pred and p.same:
            tp += 1
        elif pred and not p.same:
            fp += 1
        elif not pred and p.same:
            fn += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)
          if (precision + recall) else 0.0)
    return Metrics(precision, recall, f1, tp, fp, fn, tn)


def evaluate(pairs: list[Pair]) -> dict:
    """Compute the full metric set used by both the report and the test."""
    ortho = lambda a, b: name_match_components(a, b).orthographic  # noqa: E731
    phon = lambda a, b: name_match_components(a, b).phonetic  # noqa: E731
    best = lambda a, b: name_match_components(a, b).best  # noqa: E731
    screen = lambda a, b: screening_components(a, b).best  # noqa: E731

    return {
        # The screening rule the API runs: token-aligned + phonetic.
        "screening_rule": _metrics(
            pairs, lambda a, b: screen(a, b) >= SCREENING_THRESHOLD),
        "screening_rule_high": _metrics(
            pairs, lambda a, b: screen(a, b) >= HIGH_THRESHOLD),
        # The previous screening rule (whole-string orthographic + phonetic),
        # kept for comparison. Entity resolution still uses these scores.
        "screening_orthographic": _metrics(
            pairs, lambda a, b: ortho(a, b) >= SCREENING_THRESHOLD),
        "screening_best": _metrics(
            pairs, lambda a, b: best(a, b) >= SCREENING_THRESHOLD),
        # At a high precision threshold, phonetic recovers transliteration
        # variants that fall just below the orthographic bar.
        "high_orthographic": _metrics(
            pairs, lambda a, b: ortho(a, b) >= HIGH_THRESHOLD),
        "high_best": _metrics(
            pairs, lambda a, b: best(a, b) >= HIGH_THRESHOLD),
        # Merge gates: orthographic name gate vs phonetic-alone gate.
        "merge_orthographic": _metrics(
            pairs, lambda a, b: ortho(a, b) >= MERGE_THRESHOLD),
        "merge_phonetic_alone": _metrics(
            pairs, lambda a, b: phon(a, b) >= PHONETIC_MERGE_THRESHOLD),
    }


def _pr_curve(pairs: list[Pair], score_fn) -> list[tuple[float, float, float]]:
    out = []
    for t in [i / 20 for i in range(10, 21)]:  # 0.50 .. 1.00
        m = _metrics(pairs, lambda a, b: score_fn(a, b) >= t)
        out.append((t, m.precision, m.recall))
    return out


FIXTURE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "tests", "fixtures", "name_match_pairs.json",
)


def load_pairs(path: str = FIXTURE, include_unscored: bool = False) -> list[Pair]:
    """Load labelled pairs. Pairs marked ``"scored": false`` are left out.

    See scripts/build_eval_pairs.py for how each pair was labelled and why
    some are set aside as uncertain.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return [Pair(d["a"], d["b"], d["same"], d.get("category", ""))
            for d in data if include_unscored or d.get("scored", True)]


def builtin_pairs() -> list[Pair]:
    """Load the committed scored fixture pairs shared with the regression test."""
    return load_pairs()


def category_recall(pairs: list[Pair], threshold: float = SCREENING_THRESHOLD) -> dict:
    """Per-category accuracy of the screening rule (screening score >= threshold).

    For match categories this is recall; for non-match categories it is the
    share correctly kept apart (1 - false positive rate).
    """
    out: dict[tuple[str, bool], tuple[int, int]] = {}
    for p in pairs:
        pred = screening_components(p.a, p.b).best >= threshold
        key = (p.category, p.same)
        ok, n = out.get(key, (0, 0))
        out[key] = (ok + (pred == p.same), n + 1)
    return out


def _print_metrics(label: str, m: Metrics) -> None:
    print(f"  {label:24} P={m.precision:.3f} R={m.recall:.3f} "
          f"F1={m.f1:.3f}  (tp={m.tp} fp={m.fp} fn={m.fn} tn={m.tn})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pairs", nargs="?", help="JSON file of labeled pairs")
    args = parser.parse_args()

    pairs = load_pairs(args.pairs) if args.pairs else builtin_pairs()
    if not args.pairs:
        unscored = len(load_pairs(include_unscored=True)) - len(pairs)
        print(f"Fixture: {FIXTURE}\n{unscored} uncertain pairs set aside (not scored)")

    pos = sum(1 for p in pairs if p.same)
    print(f"Evaluating {len(pairs)} pairs ({pos} same, {len(pairs) - pos} different)\n")

    res = evaluate(pairs)
    print("Screening rule (recall-first, token-aligned + phonetic):")
    _print_metrics(f"threshold {SCREENING_THRESHOLD:.2f}", res["screening_rule"])
    _print_metrics(f"threshold {HIGH_THRESHOLD:.2f}", res["screening_rule_high"])

    print("\nPrevious screening rule, threshold {:.2f} (still the resolver's scores):"
          .format(SCREENING_THRESHOLD))
    _print_metrics("orthographic only", res["screening_orthographic"])
    _print_metrics("orthographic+phonetic", res["screening_best"])

    print("\nHigh threshold {:.2f} (phonetic recovers transliteration variants):"
          .format(HIGH_THRESHOLD))
    _print_metrics("orthographic only", res["high_orthographic"])
    _print_metrics("orthographic+phonetic", res["high_best"])

    print("\nMerge gates (precision-first):")
    _print_metrics("orthographic >= 0.85", res["merge_orthographic"])
    _print_metrics("phonetic-alone >= 0.90", res["merge_phonetic_alone"])
    print("  -> neither name signal alone is precise enough to merge on; the resolver")
    print("     requires distinct QIDs to stay apart and a second signal (DOB, position).")

    if any(p.category for p in pairs):
        print("\nScreening rule by category (correct / n):")
        for (cat, same), (ok, n) in sorted(category_recall(pairs).items(),
                                           key=lambda kv: (not kv[0][1], kv[0][0])):
            kind = "match" if same else "non-match"
            print(f"  {cat:24} {kind:9} {ok:3d}/{n:<3d} ({ok / n:.2f})")

    print("\nPR curve (screening rule):")
    for t, p, r in _pr_curve(pairs, lambda a, b: screening_components(a, b).best):
        print(f"  t={t:.2f}  P={p:.3f}  R={r:.3f}")


if __name__ == "__main__":
    main()
