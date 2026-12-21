# AfricaPEP: African Politically Exposed Persons Database

[![CI](https://github.com/PatrickAttankurugu/AfricaPEP/actions/workflows/ci.yml/badge.svg)](https://github.com/PatrickAttankurugu/AfricaPEP/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Docker](https://img.shields.io/badge/docker-compose-blue.svg)](https://docs.docker.com/compose/)
[![Tests](https://img.shields.io/badge/tests-300%2B-brightgreen.svg)](#running-tests)
[![Countries](https://img.shields.io/badge/countries-54-orange.svg)](#data-source)
[![PEPs](https://img.shields.io/badge/PEP%20profiles-48%2C000%2B-8A2BE2.svg)](#data-source)
[![Contributing](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

An open-source PEP (Politically Exposed Persons) database covering **all 54 African countries** (the African member states of the United Nations). Built for KYC/AML compliance teams who need reliable PEP screening without expensive third-party data subscriptions.

**Live demo:** [pep.patrickattankurugu.com](https://pep.patrickattankurugu.com) | **API:** `https://api-pep.102-37-18-200.sslip.io/api/v1` ([health](https://api-pep.102-37-18-200.sslip.io/health)) | **Case study:** [patrickattankurugu.com/projects/africapep](https://patrickattankurugu.com/projects/africapep) | **Frontend repo:** [africapep-frontend](https://github.com/PatrickAttankurugu/africapep-frontend)

> **Old addresses.** `pep.patrickaiafrica.com` and `api-pep.patrickaiafrica.com` stopped resolving in October 2026 when that domain lapsed. Treat them as untrusted, because a lapsed domain can be registered by anyone. The web UI has moved to `pep.patrickattankurugu.com`; the API is served at the address above until it gets a permanent name.

## Why AfricaPEP?

- **48,000+ verified PEP profiles**: Sourced from Wikidata's community-maintained, referenced database
- **Complete African coverage**: All 54 African countries
- **Free and open source**: No licensing fees, no API quotas, no vendor lock-in
- **Graph-powered**: Neo4j captures PEP relationships, family ties, and political networks
- **Fuzzy matching**: pg_trgm + rapidfuzz catches name variations, transliterations, and misspellings
- **Risk tiers**: Tier 1/2/3 classification informed by FATF Recommendation 12 and its PEP guidance. FATF does not define tiers; the tier boundaries are this project's
- **Full audit trail**: Every screening logged, every data point traceable to its source

## Data Source

AfricaPEP pulls verified politician data from [Wikidata](https://www.wikidata.org/), a free, collaborative knowledge base maintained by the Wikimedia Foundation. Every record in Wikidata is community-verified and linked to references (Wikipedia, government websites, news sources).

The scraper queries Wikidata's public SPARQL endpoint for all persons who hold or held political positions in African countries. This includes:

- Presidents, Vice Presidents, Prime Ministers
- Cabinet Ministers and Deputy Ministers
- Members of Parliament and Senate
- Judges (Supreme Court, Constitutional Court, Appeals Court)
- Governors, Regional Commissioners
- Central Bank officials
- Military and intelligence leadership
- Electoral commission members
- Heads of state-owned enterprises
- Ambassadors
- Political party leaders

**Re-seeding pulls fresh data**: run `python -m africapep.database.seed` anytime to get the latest from Wikidata.

Wikidata is currently the sole data source, queried through one parameterized SPARQL scraper that runs per country. The scraper framework (rate limiting, retries, per-source isolation) is built to support national sources such as government gazettes, electoral commissions, and judiciary websites: these are open contribution opportunities, tracked as [`new-scraper` issues](https://github.com/PatrickAttankurugu/AfricaPEP/issues?q=is%3Aissue+is%3Aopen+label%3Anew-scraper).

## Architecture

```
+-------------------------------------------------------------+
|                        DATA SOURCE                          |
|              Wikidata SPARQL Endpoint                       |
|    Community-verified | Referenced | 48,000+ African PEPs  |
+-------------------------------------------------------------+
                             |
                             v
+-------------------------------------------------------------+
|                   WIKIDATA SCRAPER                          |
|  SPARQL queries per country | Rate-limited | Deduplication  |
|  Polite 2s delay between countries | 54 country queries     |
+-------------------------------------------------------------+
                             |
                             v
+-------------------------------------------------------------+
|                     NLP PIPELINE                            |
|  Name normalisation | FATF Tier classification              |
|  Entity resolution (rapidfuzz) | Duplicate merging          |
+-------------------------------------------------------------+
                             |
                             v
+-------------------------------------------------------------+
|                  ENTITY RESOLUTION                          |
|  Blocking (country+surname) | rapidfuzz scoring | Auto-merge|
|  >=0.85 merge | 0.70-0.84 review | <0.70 separate          |
+-------------------------------------------------------------+
             |                                |
             v                                v
+----------------------+       +------------------------------+
|      NEO4J           |       |         POSTGRESQL           |
|   (Graph DB)         |------>|      (Search Index)          |
| Source of truth       | sync  | pg_trgm fuzzy match         |
| Relationships         |       | tsvector full-text search    |
| Full provenance       |       | Screening log               |
+----------------------+       +------------------------------+
           |                                   |
           +------------------+----------------+
                              v
+-------------------------------------------------------------+
|                      FASTAPI                                |
|  POST /screen | POST /screen/batch | GET /search            |
|  GET /stats   | GET /countries     | GET /health            |
+-------------------------------------------------------------+
                              |
                              v
+-------------------------------------------------------------+
|                   NEXT.JS FRONTEND                          |
|  Name screening | Batch screening | Country coverage        |
|  PEP search     | Statistics dashboard                     |
+-------------------------------------------------------------+
```

## Quick Start

One command from clone to a working, populated screening API:

```bash
git clone https://github.com/PatrickAttankurugu/AfricaPEP.git && cd AfricaPEP
make quickstart
```

That boots Neo4j + PostgreSQL + the API, applies schema, and seeds the bundled offline sample dataset (2 countries, ~500 real records, no live scraping). Takes 2-3 minutes on a cold clone, most of it the Docker image build.

```bash
# Verify
curl http://localhost:8000/health
curl -X POST http://localhost:8000/api/v1/screen -H "Content-Type: application/json" -d '{"name": "Adama Barrow"}'

# When you want the full dataset: live-seed all 54 countries from Wikidata (48,000+ profiles, takes a while)
make seed
```

## Local Development (Hot-Reload)

To run the API and scraper with instantaneous hot-reloading for local development:

```bash
# First ensure setup was run
make setup

# Stop the original detached containers
docker compose down

# Run the development environment with hot-reloading
make run
```

## API Documentation

Interactive docs at `http://localhost:8000/docs` (Swagger UI) or `/redoc`.

For complete endpoint documentation, authentication details, request and response examples, validation rules, rate limits, and error handling, see:

- [API Guide](docs/API.md)


### Screen a Name

```bash
curl -X POST http://localhost:8000/api/v1/screen \
  -H "Content-Type: application/json" \
  -d '{"name": "William Ruto", "threshold": 0.75}'
```

Response:
```json
{
  "query": "William Ruto",
  "matches": [
    {
      "pep_id": "uuid-here",
      "matched_name": "William Samoei Ruto",
      "match_score": 1.0,
      "pep_tier": 1,
      "is_active": true,
      "positions": [{"title": "President of the Republic of Kenya", "institution": "Office Of The President Of Kenya"}],
      "nationality": "KE"
    }
  ],
  "screening_id": "uuid",
  "screened_at": "2026-03-07T00:00:00Z"
}
```

### Batch Screening (up to 50 names)

```bash
curl -X POST http://localhost:8000/api/v1/screen/batch \
  -H "Content-Type: application/json" \
  -d '{
    "names": [
      {"name": "Bola Tinubu", "country": "NG"},
      {"name": "Paul Kagame"},
      {"name": "Cyril Ramaphosa", "country": "ZA"}
    ],
    "threshold": 0.65
  }'
```

### Search PEPs

```bash
curl "http://localhost:8000/api/v1/search?q=minister&country=GH&tier=1&active=true"
```

### Country Coverage

```bash
curl http://localhost:8000/api/v1/countries
```

### Statistics

```bash
curl http://localhost:8000/api/v1/stats
```

### Screen With a Date of Birth

A date of birth confirms a hit or marks it as a probable false positive. Each match reports `explanation.dob_match`.

```bash
curl -X POST http://localhost:8000/api/v1/screen \
  -H "Content-Type: application/json" \
  -d '{"name": "William Ruto", "date_of_birth": "1966-12-21"}'
```

### Data Quality by Country

```bash
curl http://localhost:8000/api/v1/coverage
```

### FollowTheMoney Export

One profile as [FollowTheMoney](https://followthemoney.tech/) entities (the format used by OpenSanctions and Aleph), or the whole database as a `.ftm.json` file:

```bash
curl http://localhost:8000/api/v1/pep/wd:Q57553/ftm
docker compose exec api python -m scripts.export_ftm --out africapep.ftm.json
```

## Run Scrapers Manually

```bash
# Scrape a single country from Wikidata
python -c "
from africapep.scraper.spiders.wikidata_scraper import WikidataScraper
records = WikidataScraper(country_code='NG').scrape()
print(f'Found {len(records)} PEPs for Nigeria')
"

# Full re-seed (all 54 countries)
python -m africapep.database.seed

# Sync Neo4j -> PostgreSQL
python -c "from africapep.database.sync import sync_all; sync_all()"
```

## Database Schema

### Neo4j Graph Model

**Nodes:** `Person`, `Position`, `Organisation`, `Country`, `SourceRecord`

**Relationships:**
- `(:Person)-[:HELD_POSITION]->(:Position)`
- `(:Position)-[:AT_ORGANISATION]->(:Organisation)`
- `(:Person)-[:FAMILY_OF {type}]->(:Person)`
- `(:Person)-[:ASSOCIATED_WITH {type}]->(:Person)`
- `(:Person)-[:CITIZEN_OF]->(:Country)`
- `(:Person)-[:SOURCED_FROM]->(:SourceRecord)`

### PostgreSQL Tables

- `pep_profiles`: search index with pg_trgm and tsvector
- `screening_log`: audit trail of all screening queries
- `source_records`: synced from Neo4j
- `change_log`: entity change history
- `scheduler_log`: job execution history

## PEP Tier Classification (FATF Rec. 12)

| Tier | Risk Level | Examples |
|------|-----------|---------|
| 1 | Highest | President, Ministers, Chief Justice, Central Bank Governor, Military Chiefs |
| 2 | Elevated | MPs, Senators, Judges, Ambassadors, SOE Heads, Governors |
| 3 | Standard | Mayors, Magistrates, Local Government Chairs |

## Entity Resolution Algorithm

1. **Blocking:** Group candidates by `country_code + surname_initial` to avoid O(n^2)
2. **Scoring:** Weighted composite:
   - Name similarity (rapidfuzz token_sort_ratio): 50%
   - Date of birth match: 30%
   - Position/institution match: 20%
3. **Decision:**
   - Score >= 0.85 -> Auto-merge
   - Score 0.70-0.84 -> Flag for review
   - Score < 0.70 -> Separate entities
4. **Identity guard:** two records with different Wikidata QIDs are never merged, however similar their names. This applies to the resolver, the Splink pass (such pairs go to review) and `scripts/dedup_neo4j.py` (such groups are skipped).
5. **Merging:** All source records preserved. Name variants accumulated. Most restrictive PEP tier kept.

## Matching Quality

Name matching is measured, not asserted. The harness (`scripts/eval_name_matching.py`) scores the production name scorers on labelled pairs of real names: `screening_components`, which `/screen` runs, and `name_match_components`, which entity resolution runs.

**The fixture.** `tests/fixtures/name_match_pairs.json` holds 401 pairs, of which **298 are scored** (172 match, 126 non-match). 275 were drawn from Wikidata labels and aliases of people who held office in 16 African countries (snapshot captured 16 December 2026, committed as `tests/fixtures/er_source_snapshot.json.gz`); the other 23 are the hand-labelled pairs from the first version of the fixture. Every generated pair records the rule that labelled it:

- `same_qid` (match): both names are attached to the same Wikidata item.
- `distinct_qid` (non-match): the names belong to two different Wikidata items in the same country.

Hard positives cover diacritics, honorifics, initials, name order, transliteration and dropped tokens. Hard negatives share a surname, share a given name, or have phonetically equal surnames; half of each negative group is the most name-similar candidates, so the set is deliberately adversarial. 103 pairs are kept in the file but set aside as uncertain and not scored: nicknames with no shared name evidence, initials-only aliases, identical names on two items, and pairs that may be one person entered twice in Wikidata (same birth year, or similar names with a birth year missing). The rules are in `scripts/build_eval_pairs.py`, which rebuilds the fixture deterministically from the snapshot.

**Results** (n = 298 scored pairs: 172 match, 126 non-match). The screening rows were measured on 21 December 2026, the others on 16 December 2026:

| Rule | Threshold | Precision | Recall | F1 |
|------|-----------|-----------|--------|-----|
| Screening, token-aligned + phonetic (the rule `/screen` runs) | 0.75 | 0.805 | 0.913 | 0.856 |
| Screening, token-aligned + phonetic | 0.90 | 0.907 | 0.849 | 0.877 |
| Previous screening rule, whole-string orthographic + phonetic | 0.75 | 0.675 | 0.895 | 0.770 |
| High threshold, orthographic only | 0.90 | 0.800 | 0.581 | 0.673 |
| High threshold, orthographic + phonetic | 0.90 | 0.806 | 0.651 | 0.720 |
| Name-only merge gate (orthographic) | 0.85 | 0.751 | 0.738 | 0.745 |
| Phonetic alone | 0.90 | 0.882 | 0.523 | 0.657 |

**Why the screening rule changed (21 December 2026).** The previous rule took the better of whole-string Jaro-Winkler and token-sort ratio. Jaro-Winkler rewards a long common prefix, so a shared first name carried the score: "John Mahama" scored 0.95 against "John Marnham", and the live demo ranked nineteen other Johns above "Aliu Mahama". The screening rule now aligns each token of the shorter name with its best token in the longer one (Jaro-Winkler and edit distance per token, an initial matching any token it begins) and averages the mean and the minimum aligned similarity, so one wrong surname pulls the score down. Extra tokens on the longer side do not, which keeps screening recall-first. Entity resolution still uses the previous scores, so the merge rows are unchanged.

Read these figures with two cautions. The new scorer was designed after looking at this fixture, so the screening rows are not a held-out measurement. And one category got worse: "mixed variation" matches (several changes at once) fall from 12 of 20 to 7 of 20 at 0.75.

The numbers for the earlier 23-pair fixture (screening precision 0.71, recall 1.00; merge-gate precision 0.92) were higher. The larger set is harder and more realistic, and these are the figures that stand. What they show:

- At the screening threshold, 157 of 172 true matches are surfaced, and 38 of 126 hard non-matches are also surfaced for analyst review (74 under the previous rule). Different people with the same surname or given name are still the main source of false candidates: the rule keeps 65% of shared-surname pairs and 60% of shared-given-name pairs apart.
- Phonetic matching adds recall at the 0.90 threshold (0.581 to 0.651 under the previous rule).
- Name similarity alone is not a safe basis for merging records (precision 0.751). This is why the resolver never merges two different Wikidata QIDs, and requires a second signal (date of birth or position) before a name match can merge a record that has no QID.

What the table does not measure: candidate retrieval (the pg_trgm pre-filter in `/screen`), matching against stored name variants, and the resolver's full decision with date of birth and position. Each row scores one name string against another.

Contributions to the fixture are welcome: if you know name variants from your country that should or should not match, add them to `tests/fixtures/name_match_pairs_v1.json` with a note, then run `python scripts/build_eval_pairs.py` and `python scripts/eval_name_matching.py`.

## Project Structure

```
africapep/
├── api/            # FastAPI routes + Pydantic schemas
├── database/       # Neo4j client, PostgreSQL client, sync, seed
├── pipeline/       # NLP normaliser, FATF classifier, entity resolver
├── scraper/        # BaseScraper + WikidataScraper (SPARQL-based)
└── scheduler/      # APScheduler job definitions
tests/              # 300+ tests covering scraper, pipeline, API and the matching evaluation
docs/               # Design documents and plans
```

## Running Tests

```bash
# All tests
pytest tests/ -v

# Specific test file
pytest tests/test_scrapers.py -v

# With coverage
pytest tests/ --cov=africapep --cov-report=html

# Inside Docker
docker compose exec api python -m pytest tests/ -v
```


## Contributing

We welcome contributions! See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

### Good first issues

New to the project? Look for issues labeled [`good first issue`](https://github.com/PatrickAttankurugu/AfricaPEP/labels/good%20first%20issue). Currently open:

- Add French name transliteration support (#2)
- Improve FATF tier classification for judiciary roles (#3)
- Add party affiliation extraction from Wikidata (#5)
- Add AU, ECOWAS, SADC, and EAC officials as regional PEPs (#7)
- Add Arabic name transliteration for North African countries (#8)
- Add Docker Compose one-command local setup (#14)

You do not need to write code to contribute: compliance professionals can validate country data quality (#15). See [CONTRIBUTING-DATA.md](CONTRIBUTING-DATA.md).

### Other ways to contribute

- **Add supplementary data sources**: Government gazettes, electoral commissions, judiciary websites
- **Improve NLP pipeline**: Better name normalisation, African naming conventions, relationship detection
- **Add regional bodies**: AU Commission, ECOWAS, SADC, EAC officials
- **Frontend**: Improve the Next.js screening UI, add data visualisations
- **Documentation**: Improve docs, add tutorials, translate to French/Arabic/Portuguese
- **Testing**: Add edge cases, performance tests, end-to-end tests

## Design Principles

- **Verified data sources:** All PEP data sourced from Wikidata's referenced, community-maintained database
- **Full source provenance:** Every record links to a `SourceRecord` with source URL + scrape timestamp
- **Never delete:** Positions are end-dated, not deleted. Inactive PEPs are flagged, not removed
- **Polite scraping:** Rate-limited queries, User-Agent identification
- **Graph-first:** Neo4j is the source of truth; PostgreSQL is a search index synced from it
- **Industry-standard API:** Screening responses follow OpenSanctions/ComplyAdvantage patterns

## Community

- [ROADMAP](ROADMAP.md): Where the project is going
- [GitHub Discussions](https://github.com/PatrickAttankurugu/AfricaPEP/discussions): Ask questions, share ideas
- [GitHub Issues](https://github.com/PatrickAttankurugu/AfricaPEP/issues): Report bugs, request features
- [CHANGELOG](CHANGELOG.md): See what's new
- [Security Policy](SECURITY.md): Report vulnerabilities responsibly

## Author

**Patrick Attankurugu**: [LinkedIn](https://www.linkedin.com/in/patrick-ai-africa/) | [X/Twitter](https://x.com/patrickaiafrica) | [Email](mailto:patricka.azuma@gmail.com)

## License

MIT - see [LICENSE](LICENSE) for details.
