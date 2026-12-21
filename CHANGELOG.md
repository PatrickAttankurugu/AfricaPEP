# Changelog

All notable changes to AfricaPEP will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- A second term of the same office no longer disappears. The Wikidata scraper deduplicated rows on name and office title alone, so a person re-elected to an office they held before kept whichever term the endpoint returned first. John Mahama, President of Ghana again since 7 January 2025, was stored with only his 2012-2017 term and shown as inactive. The term's dates are now part of the key, and the resolver folds repeat terms with the current one first
- A person who holds a current office is active in search, screening and profiles, whatever the latest scrape run's flag says (the flag came from one run; positions accumulate across runs)
- Institution names keep ordinals lower case ("4th Parliament", not "4Th Parliament") and short joining words lower case
- Screening no longer lets a shared first name carry the score. "John Mahama" scored 0.95 against "John Marnham" under whole-string Jaro-Winkler; the new token-aligned screening score is 0.79 for that pair. On the 298-pair fixture at 0.75, precision rises from 0.675 to 0.805 and recall from 0.895 to 0.913; "mixed variation" matches fall from 12 to 7 of 20. Entity resolution scores are unchanged

### Added
- Date-of-birth matching in screening: pass `date_of_birth` (`YYYY` or `YYYY-MM-DD`) to `/screen` or a batch entry, and each match reports `explanation.dob_match` (`exact`, `year`, `mismatch`, `unknown`). Exact matches sort first; scores are unchanged; mismatches are kept unless `exclude_dob_mismatch` is set
- `GET /api/v1/coverage`: per-country profile counts by tier, date-of-birth completeness, freshness, last scrape status and data-quality flags
- FollowTheMoney export (#51): `GET /api/v1/pep/{id}/ftm`, and `scripts/export_ftm.py` for a whole-database or per-country `.ftm.json` file
- Match explanations include the orthographic and phonetic component scores
- Screening also retrieves profiles that carry the query as an exact alias
- `scripts/dedup_source_records.py` to remove historical duplicate source rows (report-only by default)
- Rate limits on `/search`, `/pep/{id}` and `/pep/{id}/graph` (120 per minute)
- Labelled entity-resolution fixture grown from 23 to 401 pairs (298 scored, 103 set aside as uncertain), built from Wikidata labels and aliases by `scripts/build_eval_pairs.py`, with the labelling rule recorded on every pair. Precision, recall and F1 with n and thresholds are published in the README

### Fixed
- Entity resolution merged people with different Wikidata QIDs when their names were similar. In production the sitting King Mohammed VI had been absorbed into Mohammed V. Name matching now only applies when at least one record has no QID
- `is_active_pep` stayed true after every position had ended; it is now derived from the positions held, and a known date of death ends every position
- A repeat term of the same office was dropped as a duplicate, which could lose the current term
- Source records were duplicated on every scrape and every sync (29.7 million rows for 48,000+ profiles). Source ids are now content-derived and the Postgres sync is idempotent and incremental
- Wikidata provenance pointed at the country's item; it now points at the person's own item
- Name casing: `Ndung'U`, `Ng'Ang'A` and `Mohammed Vi Of Morocco` are no longer produced. Mixed-case names are left as they arrive
- Honorific stripping matched inside words (`Obasanjo` became `Sanjo`), and removed `Nana` from `Nana Akufo-Addo`
- A batch entry that failed was returned as an empty match list, which reads as a clear result. It now has `status: "error"` and is counted in `failed_queries`
- Rate limits were shared by every caller behind the reverse proxy; they are now counted per client address
- `/pep/{id}` showed another holder's term dates for a shared position, returned a 500 for a null tier, and listed the same source dozens of times
- `/pep/{id}/graph` returned organisations with no edge connecting them
- Error responses raised by routers (404, 503) lacked the documented `code` field
- The search `Link` header did not URL-encode the query, and pointed at page 0 for an empty result
- Unknown country names were turned into wrong ISO codes (`Germany` became `GE`)
- The Splink dedup pass could auto-merge two different Wikidata QIDs when position corroborated the name (Mohammed V and Mohammed VI both held "King of Morocco"). Such pairs now go to review
- `scripts/dedup_neo4j.py` merged every group of Person nodes sharing a name and nationality, including different people with different QIDs. Groups with more than one QID are now skipped, a QID node is always kept as the primary, and the script is a dry run unless `--apply` is passed
- The scrape job logged `SUCCESS` when countries or the graph write had failed; it now logs `PARTIAL` or `FAILED` and names what failed

### Changed
- Name-matching regression floors lowered to the values measured on the larger fixture (screening recall 0.88, merge-gate precision 0.73), replacing floors set on the 23-pair fixture that the larger set does not meet
- Record count stated as 48,000+ everywhere; the PEP badge is static (it read a temporary API host) and the tests badge says 300+
- The default CORS origin is `https://africapep-frontend.vercel.app`. The lapsed `pep.patrickaiafrica.com` is no longer trusted
- API tests no longer carry the `integration` marker (they need no database) and now run in CI; `httpx` is pinned in `requirements-dev.txt` so the test client works

## [1.1.0] - 2026-07-13

### Added
- Phonetic name matching (Double Metaphone via jellyfish) alongside orthographic scoring, with a QID-grounded evaluation harness (#26)
- Offline Splink probabilistic dedup pass with AML-safe merge policy: auto-merge only at >=0.99 probability with corroboration, review queue below (#27)
- Expanded Wikidata catchment for low-coverage countries via three isolated SPARQL branches (country, jurisdiction, citizenship) (#23)
- Comprehensive public API guide at docs/API.md, covering auth, validation rules, rate limits, and error formats (#30, contributed by @Atharv-AC)
- Bundled offline sample dataset (510 real records, Seychelles + Gambia) and `make seed-sample` for a populated local API in under a minute (#35)
- ROADMAP.md, CONTRIBUTING-DATA.md (non-code contribution guide), and a country data validation issue template (#33)
- requirements-dev.txt for development tooling (#34)

### Fixed
- Cross-run Person node duplication: node ids now derive deterministically from Wikidata QIDs (#24)
- Per-run Position/Organisation node duplication: content-derived ids (#32)
- Splink false-merging non-Latin names that produced empty metaphone keys (#28)
- Scraper SPARQL timeout too low for the citizenship catchment branch (#25)
- CI red on every push due to two lint errors; entity resolution tests (20) were silently excluded from the default pytest run and now run in CI (#31)

### Changed
- Public claims reconciled with reality: 34,000+ profiles and 170+ tests stated consistently across README, badges, and the OpenAPI description (#33)
- README states plainly that Wikidata is the sole current data source via one parameterized scraper; national sources are framed as contribution opportunities (#33)
- Removed dead scaffolding never wired into the pipeline (Playwright utils, proxy rotator, PDF parser, spaCy NER extractor and relationship builder, unused ORM models) and pruned seven unused dependencies; Docker image loses two spaCy models and tesseract, CI runs ~40% faster (#34)

### Security
- requests bumped to 2.32.3 (CVE-2024-35195) (#33)
- Production docker-compose now fails loudly when database passwords are unset instead of defaulting to `changeme` (#33)
- API key comparison uses constant-time `secrets.compare_digest` (#33)
- Per-worker in-memory rate limit behaviour documented as a known caveat (#33, tracked for Redis in #38)

## [1.0.0] - 2026-03-08

### Added
- Wikidata SPARQL scraper covering all 54 African Union member states
- NLP pipeline: name normalisation, FATF tier classification, entity resolution
- Neo4j graph database as source of truth with full relationship modelling
- PostgreSQL search index with pg_trgm fuzzy matching and tsvector full-text search
- FastAPI with industry-standard screening response format
  - `POST /api/v1/screen`: single name screening with fuzzy matching
  - `POST /api/v1/screen/batch`: batch screening (up to 50 names)
  - `GET /api/v1/search`: full-text search with country/tier/active filters
  - `GET /api/v1/stats`: database statistics
  - `GET /api/v1/countries`: country coverage information
  - `GET /health`: health check
- Match explanation in screening responses (scoring breakdown)
- FATF Recommendation 12 compliant tier classification (Tier 1/2/3)
- Full audit trail: every screening logged to `screening_log` table
- Docker Compose setup for all services
- Next.js frontend with screening UI, batch screening, and statistics dashboard
- 79 unit and integration tests
- CI pipeline with GitHub Actions
- 32,000+ verified PEP profiles from Wikidata
