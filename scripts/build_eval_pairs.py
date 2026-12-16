"""Build the labelled entity-resolution pairs used by the evaluation harness.

Two steps, kept apart so the scored fixture is reproducible offline:

1. ``--fetch`` queries the public Wikidata SPARQL endpoint for people who held
   a position tied to a sample of African countries, and writes a snapshot of
   their QID, names (English, French and Portuguese labels plus aliases),
   birth year and country to ``tests/fixtures/er_source_snapshot.json.gz``.
   Nothing else about the person is stored.
2. The default step reads that snapshot and writes
   ``tests/fixtures/name_match_pairs.json``. It is deterministic: the same
   snapshot always gives the same pairs.

How each pair is labelled (the ``rule`` field of every generated pair):

- ``same_qid``: both names are attached to the same Wikidata item (a label and
  an alias, or labels in two languages). Wikidata asserts they name one
  person, so the pair is a match.
- ``distinct_qid``: the names belong to two different Wikidata items. Wikidata
  asserts two people, so the pair is a non-match.

Which pairs are drawn: positives are every usable same-QID name pair, grouped
by the kind of variation (diacritics, honorific, initials, name order,
transliteration, dropped token, mixed) and sampled with a fixed seed up to a
cap per group. Negatives are drawn inside one country (the resolver's block)
from pairs that share a surname, share a given name, or have surnames with the
same phonetic key. Half of each negative group is the most name-similar
candidates by rapidfuzz token_sort_ratio, so the set is deliberately
adversarial; the other half is a seeded random draw.

Pairs that the rule cannot settle with confidence are kept in the file with
``"scored": false`` and an ``exclude_reason``, and the harness leaves them out
of every metric:

- ``no_shared_name_evidence``: a same-QID alias shares no token, prefix or
  phonetic key with the label (a nickname such as "JJ" or a title used as a
  name). Same person, but no name matcher should be expected to find it.
- ``initials_only``: one side is initials alone ("G.E.J."). Same person, but
  there is nothing for a name matcher to compare.
- ``identical_names_distinct_qid``: two items with the same folded name. They
  are different people (or a Wikidata duplicate), and only date of birth or
  position can separate them, never the name.
- ``possible_wikidata_duplicate``: two items whose birth years agree, whose
  names differ only by an added or dropped token, or whose names are similar
  (token_sort_ratio 80 or more, or three quarters of the shorter name's
  tokens matching the longer one phonetically) while
  either birth year is missing. A similar-name non-match is scored only when
  both birth years are known and differ (a father and son, say). Wikidata sometimes holds two
  items for one person, so the non-match label is not certain.

The 23 pairs from the first version of the fixture are kept with rule
``hand_labelled_v1``. They are name-variant pairs labelled by hand, not tied
to specific records.

Usage:
    python scripts/build_eval_pairs.py --fetch   # refresh snapshot (network)
    python scripts/build_eval_pairs.py           # rebuild pairs from snapshot
"""
from __future__ import annotations

import argparse
import functools
import gzip
import json
import os
import random
import re
import sys
import time
import unicodedata
from collections import defaultdict
from itertools import combinations

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rapidfuzz import fuzz  # noqa: E402

from africapep.pipeline.phonetic import phonetic_keys as _phonetic_keys  # noqa: E402

# The builder compares the same tokens many times; cache their phonetic keys.
phonetic_keys = functools.lru_cache(maxsize=None)(_phonetic_keys)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAPSHOT = os.path.join(ROOT, "tests", "fixtures", "er_source_snapshot.json.gz")
PAIRS = os.path.join(ROOT, "tests", "fixtures", "name_match_pairs.json")
LEGACY = os.path.join(ROOT, "tests", "fixtures", "name_match_pairs_v1.json")

SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"
USER_AGENT = "AfricaPEP-eval/1.0 (https://github.com/PatrickAttankurugu/AfricaPEP)"

# A spread of Anglophone, Francophone, Lusophone and Arabic-speaking countries,
# so transliteration and naming conventions from each region are represented.
SAMPLE_COUNTRIES = {
    "GH": "Q117", "NG": "Q1033", "KE": "Q114", "SN": "Q1041", "ML": "Q912",
    "CI": "Q1008", "GN": "Q1006", "MA": "Q1028", "DZ": "Q262", "MZ": "Q1029",
    "AO": "Q916", "GW": "Q1007", "CM": "Q1009", "ET": "Q115", "TZ": "Q924",
    "SL": "Q1044",
}

# Per-category caps so no single kind of variation dominates the scored set.
POSITIVE_CAPS = {
    "diacritics": 20, "honorific": 20, "initials": 20, "name_order": 20,
    "transliteration": 30, "token_dropped": 30, "mixed_variation": 20,
}
NEGATIVE_CAPS = {
    "shared_surname": 60, "shared_given_name": 30, "phonetic_surname": 25,
}
EXCLUDED_CAP = 30  # per exclude_reason, enough to show what was set aside
SEED = 20261216

HONORIFICS = {
    "nana", "alhaji", "alhassan", "el", "hadj", "elhadj", "el-hadj", "hajia",
    "sheikh", "cheikh", "chief", "sir", "dr", "dr.", "prof", "prof.", "hon",
    "hon.", "mr", "mrs", "general", "gen.", "colonel", "col.", "captain",
    "capt.", "lieutenant", "major", "his", "her", "excellency", "maître",
    "maitre", "me", "dom", "mallam", "malam", "oba", "togbe", "naa",
}
# "alhassan" is a personal name, not an honorific; keep it out of the set.
HONORIFICS.discard("alhassan")
HONORIFICS |= {"brig", "gen", "eng", "eng.", "engr", "alh", "lt", "amb", "amb."}

# Words that mark an alias as a title or description, not a name.
TITLE_WORDS = {
    "of", "the", "former", "president", "minister", "senate", "governor",
    "speaker", "king", "queen", "emperor", "sultan", "prince", "princess",
    "née", "nee", "ier", "solver",
}
ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"}

_LATIN = re.compile(r"^[A-Za-zÀ-ɏ\s.'\-]+$")


def _query(sparql: str) -> list[dict]:
    import requests

    resp = requests.get(
        SPARQL_ENDPOINT,
        params={"query": sparql, "format": "json"},
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json()["results"]["bindings"]


def _country_query(country_qid: str) -> str:
    return f"""
SELECT DISTINCT ?person ?name ?dob WHERE {{
  ?person wdt:P31 wd:Q5 ; wdt:P39 ?pos .
  ?pos wdt:P17 wd:{country_qid} .
  {{ ?person rdfs:label ?name . FILTER(LANG(?name) IN ("en", "fr", "pt")) }}
  UNION
  {{ ?person skos:altLabel ?name . FILTER(LANG(?name) IN ("en", "fr", "pt")) }}
  OPTIONAL {{ ?person wdt:P569 ?dob }}
}}
"""


def fetch() -> None:
    people: dict[str, dict] = {}
    for code, qid in SAMPLE_COUNTRIES.items():
        try:
            rows = _query(_country_query(qid))
        except Exception as exc:  # noqa: BLE001 - record and continue
            print(f"  {code}: failed ({exc})")
            time.sleep(5)
            continue
        for r in rows:
            pid = r["person"]["value"].rsplit("/", 1)[-1]
            entry = people.setdefault(pid, {
                "qid": pid, "country": code, "names": [], "birth_year": None,
            })
            name = r["name"]["value"].strip()
            if name and name not in entry["names"]:
                entry["names"].append(name)
            dob = r.get("dob", {}).get("value", "")
            if dob[:4].isdigit() and entry["birth_year"] is None:
                entry["birth_year"] = int(dob[:4])
        print(f"  {code}: {len(rows)} rows")
        time.sleep(2)  # polite delay between countries

    for entry in people.values():
        entry["names"].sort()
    snapshot = {
        "source": "Wikidata SPARQL (query.wikidata.org), labels and aliases in en/fr/pt",
        "captured": time.strftime("%Y-%m-%d"),
        "countries": sorted(SAMPLE_COUNTRIES),
        "people": sorted(people.values(), key=lambda e: e["qid"]),
    }
    with gzip.open(SNAPSHOT, "wt", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Wrote {len(people)} people to {SNAPSHOT}")


# ── Labelling helpers (pure) ──

@functools.lru_cache(maxsize=None)
def fold(name: str) -> str:
    """Lower-case, strip accents, collapse punctuation and spaces."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"['\u2019]", "", text)
    text = re.sub(r"[.\-]", " ", text)
    return " ".join(text.split())


def tokens(name: str) -> list[str]:
    return fold(name).split()


def usable(name: str) -> bool:
    """Latin-script person names only, with at least two tokens.

    Titles, descriptions ("Former President of ..."), regnal numbers and
    married-name markers are left out: they are not name variants.
    """
    t = tokens(name)
    return (bool(_LATIN.match(name)) and len(t) >= 2 and len(name) <= 60
            and not (set(t) & TITLE_WORDS) and t[-1] not in ROMAN)


def _has_honorific(name: str) -> bool:
    raw = [t.lower() for t in name.replace(",", " ").split()]
    return any(t in HONORIFICS for t in raw)


def _strip_honorifics(name: str) -> list[str]:
    folded = _folded_honorifics()
    return [t for t in tokens(name) if t not in folded]


@functools.lru_cache(maxsize=1)
def _folded_honorifics() -> frozenset:
    return frozenset(fold(h) for h in HONORIFICS)


def _token_evidence(ta: list[str], tb: list[str]) -> bool:
    """True if any token pair shares a 3-letter prefix, an initial or a phonetic key."""
    for x in ta:
        for y in tb:
            if x == y or (len(x) >= 3 and len(y) >= 3 and x[:3] == y[:3]):
                return True
            if (len(x) == 1 or len(y) == 1) and x[0] == y[0]:
                return True
            kx, ky = phonetic_keys(x), phonetic_keys(y)
            if kx and ky and (kx[0][0] and kx[0][0] == ky[0][0]):
                return True
    return False


def positive_category(a: str, b: str) -> str | None:
    """Classify a same-QID pair, or None when there is no name evidence."""
    ta, tb = tokens(a), tokens(b)
    if ta == tb:
        return "diacritics" if a != b and fold(a) == fold(b) and a.lower() != b.lower() else None
    if _has_honorific(a) != _has_honorific(b):
        sa, sb = _strip_honorifics(a), _strip_honorifics(b)
        if sa and sb and set(sa) & set(sb):
            return "honorific"
    if any(len(t) == 1 for t in ta + tb):
        if _token_evidence(ta, tb):
            return "initials"
    if sorted(ta) == sorted(tb):
        return "name_order"
    if set(ta) < set(tb) or set(tb) < set(ta):
        return "token_dropped"
    if len(ta) == len(tb) and all(_token_evidence([x], tb) for x in ta):
        return "transliteration"
    if _token_evidence(ta, tb):
        return "mixed_variation"
    return None


def positive_exclusion(a: str, b: str) -> str | None:
    """Same-QID pairs a name matcher cannot be expected to find."""
    ta, tb = tokens(a), tokens(b)
    if all(len(t) == 1 for t in ta) or all(len(t) == 1 for t in tb):
        return "initials_only"
    return None


def _surname_key(t: str) -> str:
    keys = phonetic_keys(t)
    return keys[0][0] if keys else ""


def negative_category(a: str, b: str) -> str | None:
    ta, tb = tokens(a), tokens(b)
    if ta[-1] == tb[-1] and ta[0] != tb[0]:
        return "shared_surname"
    if ta[0] == tb[0] and ta[-1] != tb[-1]:
        return "shared_given_name"
    ka, kb = _surname_key(ta[-1]), _surname_key(tb[-1])
    if ta[-1] != tb[-1] and ka and ka == kb:
        return "phonetic_surname"
    return None


def phonetic_containment(a: str, b: str) -> float:
    """Share of the shorter name's tokens that phonetically match the longer one."""
    ka, kb = phonetic_keys(a), phonetic_keys(b)
    if not ka or not kb:
        return 0.0
    short, long_ = (ka, list(kb)) if len(ka) <= len(kb) else (kb, list(ka))
    matched = 0
    for x in short:
        for i, y in enumerate(long_):
            if (x[0] and x[0] == y[0]) or (x[1] and x[1] == y[1]):
                matched += 1
                long_.pop(i)
                break
    return matched / len(short)


def negative_exclusion(a: str, b: str, ya, yb) -> str | None:
    if fold(a) == fold(b):
        return "identical_names_distinct_qid"
    if ya is not None and yb is not None and ya == yb:
        return "possible_wikidata_duplicate"
    sa, sb = set(tokens(a)), set(tokens(b))
    if sa < sb or sb < sa:
        return "possible_wikidata_duplicate"
    # Near-identical names are only a certain non-match when both birth years
    # are known and differ (a father and son, say). Otherwise the two items may
    # be one person entered twice.
    if ya is None or yb is None:
        similar = (fuzz.token_sort_ratio(fold(a), fold(b)) >= 80
                   or phonetic_containment(a, b) >= 0.75)
        if similar:
            return "possible_wikidata_duplicate"
    return None


def build() -> list[dict]:
    with gzip.open(SNAPSHOT, "rt", encoding="utf-8") as f:
        snapshot = json.load(f)
    people = snapshot["people"]
    rng = random.Random(SEED)

    pos_buckets: dict[str, list[dict]] = defaultdict(list)
    excluded: dict[str, list[dict]] = defaultdict(list)

    for p in people:
        names = [n for n in p["names"] if usable(n)]
        for a, b in combinations(names, 2):
            cat = positive_category(a, b)
            pair = {
                "a": a, "b": b, "same": True, "qid_a": p["qid"], "qid_b": p["qid"],
                "country": p["country"], "rule": "same_qid", "source": "wikidata",
            }
            reason = positive_exclusion(a, b)
            if reason:
                excluded[reason].append({**pair, "category": reason})
                continue
            if cat is None:
                if fold(a) != fold(b):
                    excluded["no_shared_name_evidence"].append(
                        {**pair, "category": "no_shared_name_evidence"})
                continue
            pos_buckets[cat].append({**pair, "category": cat})

    # Negatives: different QIDs in the same country (the resolver's block).
    by_country: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for p in people:
        primary = next((n for n in p["names"] if usable(n)), None)
        if primary:
            by_country[p["country"]].append((primary, p))
    neg_buckets: dict[str, list[dict]] = defaultdict(list)
    for country, items in sorted(by_country.items()):
        index: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        for name, p in items:
            t = tokens(name)
            index["s:" + t[-1]].append((name, p))
            index["g:" + t[0]].append((name, p))
            key = _surname_key(t[-1])
            if key:
                index["k:" + key].append((name, p))
        seen = set()
        for bucket in index.values():
            if len(bucket) > 40:
                bucket = rng.sample(bucket, 40)
            for (na, pa), (nb, pb) in combinations(bucket, 2):
                if pa["qid"] == pb["qid"]:
                    continue
                key = tuple(sorted((pa["qid"], pb["qid"])))
                if key in seen:
                    continue
                seen.add(key)
                pair = {
                    "a": na, "b": nb, "same": False, "qid_a": pa["qid"],
                    "qid_b": pb["qid"], "country": country,
                    "rule": "distinct_qid", "source": "wikidata",
                }
                reason = negative_exclusion(na, nb, pa["birth_year"], pb["birth_year"])
                if reason:
                    excluded[reason].append({**pair, "category": reason})
                    continue
                cat = negative_category(na, nb)
                if cat:
                    neg_buckets[cat].append({**pair, "category": cat})

    out: list[dict] = []
    qid_uses: dict[str, int] = defaultdict(int)
    for caps, buckets in ((POSITIVE_CAPS, pos_buckets), (NEGATIVE_CAPS, neg_buckets)):
        for cat, cap in caps.items():
            items = sorted(buckets.get(cat, []), key=lambda d: (d["qid_a"], d["qid_b"], d["a"], d["b"]))
            # One pair per person pair, so one prolific item cannot fill a category.
            dedup, used = [], set()
            for d in items:
                k = (d["qid_a"], d["qid_b"])
                if buckets is neg_buckets and (
                        qid_uses[d["qid_a"]] >= 2 or qid_uses[d["qid_b"]] >= 2):
                    continue  # one person appears in at most two non-match pairs
                if k not in used:
                    used.add(k)
                    dedup.append(d)
            if buckets is neg_buckets:
                # Hard negatives: half the cap goes to the most name-similar
                # candidates, the other half is a random draw from the rest.
                ranked = sorted(dedup, key=lambda d: -fuzz.token_sort_ratio(d["a"], d["b"]))
                hardest = ranked[: cap // 2]
                rest = ranked[cap // 2:]
                chosen = hardest + rng.sample(rest, min(cap - len(hardest), len(rest)))
            else:
                chosen = rng.sample(dedup, min(cap, len(dedup)))
            out.extend({**d, "scored": True} for d in chosen)
            if buckets is neg_buckets:
                for d in chosen:
                    qid_uses[d["qid_a"]] += 1
                    qid_uses[d["qid_b"]] += 1
    for reason, items in sorted(excluded.items()):
        items = sorted(items, key=lambda d: (d["qid_a"], d["qid_b"], d["a"], d["b"]))
        chosen = rng.sample(items, min(EXCLUDED_CAP, len(items)))
        out.extend({**d, "scored": False, "exclude_reason": reason} for d in chosen)

    with open(LEGACY, encoding="utf-8") as f:
        legacy = json.load(f)
    for d in legacy:
        out.append({
            "a": d["a"], "b": d["b"], "same": d["same"], "category": "hand_labelled_v1",
            "rule": "hand_labelled_v1", "source": "hand", "note": d.get("note", ""),
            "scored": True,
        })
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--fetch", action="store_true",
                        help="refresh the Wikidata snapshot first (network)")
    args = parser.parse_args()
    if args.fetch:
        fetch()
    pairs = build()
    with open(PAIRS, "w", encoding="utf-8", newline="\n") as f:
        f.write("[\n")
        f.write(",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in pairs))
        f.write("\n]\n")
    scored = [p for p in pairs if p["scored"]]
    print(f"Wrote {len(pairs)} pairs ({len(scored)} scored: "
          f"{sum(p['same'] for p in scored)} match, "
          f"{sum(not p['same'] for p in scored)} non-match) to {PAIRS}")


if __name__ == "__main__":
    main()
