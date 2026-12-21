"""Name-matching scorer exposing orthographic and phonetic sub-scores.

Two callers consume this with opposite error costs:
- Screening (AML) is recall-first: a missed PEP is a compliance failure, so it
  uses the *best* of the sub-scores to surface more candidates for review.
- Entity resolution is precision-first at the auto-merge line: it requires
  orthographic agreement, or phonetic agreement corroborated by another signal,
  before merging -- so a phonetic-only coincidence never collapses two distinct
  people.

Exposing the components (rather than one blended number) lets each caller apply
its own policy. ``hybrid_name_score`` is retained, unchanged, as the
orthographic score so existing callers keep their exact behaviour.
"""
import re
from dataclasses import dataclass

from rapidfuzz import fuzz
from rapidfuzz.distance import JaroWinkler, Levenshtein

from africapep.pipeline.normaliser import _transliterate_name
from africapep.pipeline.phonetic import phonetic_similarity


@dataclass(frozen=True)
class NameMatchScore:
    """Component sub-scores for a name pair, each normalised 0.0-1.0."""
    orthographic: float
    phonetic: float

    @property
    def best(self) -> float:
        """Recall-first combined score: the stronger of the two signals."""
        return max(self.orthographic, self.phonetic)


def _orthographic_score(name_a: str, name_b: str) -> float:
    """Best of Levenshtein token-sort and Jaro-Winkler, normalised 0.0-1.0.

    Token-sort handles word reordering; Jaro-Winkler handles prefix typos and
    short-name variation.
    """
    levenshtein = fuzz.token_sort_ratio(name_a, name_b) / 100.0
    jaro_winkler = JaroWinkler.similarity(name_a.lower(), name_b.lower())
    return max(levenshtein, jaro_winkler)


def name_match_components(name_a: str, name_b: str) -> NameMatchScore:
    """Return orthographic and phonetic sub-scores for a name pair."""
    return NameMatchScore(
        orthographic=_orthographic_score(name_a, name_b),
        phonetic=phonetic_similarity(name_a, name_b),
    )


@dataclass(frozen=True)
class ScreeningScore:
    """Screening sub-scores for a query name against a stored name.

    ``coverage`` is the share of the longer name's tokens that were aligned.
    It does not change the score; it breaks ties, so "John Mahama" ranks above
    "John" when both score 1.0 against the query.
    """
    token: float
    phonetic: float
    coverage: float

    @property
    def best(self) -> float:
        return max(self.token, self.phonetic)


def _name_tokens(name: str) -> list[str]:
    """ASCII-folded, lower-case alphabetic tokens. Punctuation splits tokens,
    so "Mahama, John" and "J. Mahama" tokenise cleanly."""
    return re.findall(r"[a-z]+", _transliterate_name(name or "").lower())


def _token_similarity(a: str, b: str) -> float:
    """Similarity of two name tokens. An initial matches a token it begins."""
    if len(a) == 1 or len(b) == 1:
        return 1.0 if a[0] == b[0] else 0.0
    return (JaroWinkler.similarity(a, b) + Levenshtein.normalized_similarity(a, b)) / 2


def _aligned_token_score(name_a: str, name_b: str) -> tuple[float, float]:
    """Align each token of the shorter name to its best unused token in the
    longer name. Returns (score, coverage).

    The score is the mean of the mean and the minimum aligned similarity, so
    one poorly matching token (a different surname) pulls it down: whole-string
    Jaro-Winkler gave "John Mahama" 0.95 against "John Marnham" because the
    shared first name forms a long common prefix. Extra tokens on the longer
    side (a middle name, a dropped honorific) do not lower the score, which
    keeps screening recall-first.
    """
    ta, tb = _name_tokens(name_a), _name_tokens(name_b)
    if not ta or not tb:
        return 0.0, 0.0
    if len(ta) > len(tb):
        ta, tb = tb, ta
    remaining = list(tb)
    sims = []
    for token in ta:
        scores = [_token_similarity(token, other) for other in remaining]
        i = max(range(len(scores)), key=scores.__getitem__)
        sims.append(scores[i])
        remaining.pop(i)
    score = (sum(sims) / len(sims) + min(sims)) / 2
    return score, len(ta) / len(tb)


def screening_components(query: str, candidate: str) -> ScreeningScore:
    """Recall-first screening score: the better of the token-aligned and
    phonetic scores. Entity resolution does not use this; it keeps
    ``name_match_components``."""
    token, coverage = _aligned_token_score(query, candidate)
    return ScreeningScore(token=token, phonetic=phonetic_similarity(query, candidate),
                          coverage=coverage)


def hybrid_name_score(name_a: str, name_b: str) -> float:
    """Orthographic name similarity, 0.0-1.0 (unchanged legacy behaviour).

    Retained for backward compatibility: equal to
    ``name_match_components(a, b).orthographic``.
    """
    return _orthographic_score(name_a, name_b)
