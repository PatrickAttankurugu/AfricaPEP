# AfricaPEP API Guide

This guide explains how to use the AfricaPEP REST API to screen names, perform batch screening, search the database, retrieve detailed Politically Exposed Person (PEP) profiles, and understand authentication and rate limiting.

## Base URL

```
https://api-pep.102-37-18-200.sslip.io/api/v1
```

> **Temporary base URL (October 2026)**
>
> The previous host `api-pep.patrickaiafrica.com` no longer resolves because its domain lapsed. The base URL above is the temporary replacement. Paths, payloads and responses are unchanged, so integrations only need the host updated. Do not keep calling the old hostname: a lapsed domain can be registered by a third party.

## Authentication

The following read-only endpoints are publicly accessible and **do not require** an API key:

- `POST /screen`
- `POST /screen/batch`
- `GET /search`
- `GET /pep/{pep_id}`
- `GET /pep/{pep_id}/graph`
- `GET /pep/{pep_id}/ftm`
- `GET /stats`
- `GET /countries`
- `GET /coverage`

All other endpoints require an `X-API-Key` request header.

> **Note**
>
> Swagger UI (`/docs`, `/redoc`, and `/openapi.json`) is intentionally disabled in production. This document serves as the public API reference. Developers running the project locally can access the interactive API documentation.

## Content Type

All POST requests should include:

```http
Content-Type: application/json
```

---

## Screening Endpoint

Screen an individual name against the AfricaPEP database using fuzzy matching.

## Endpoint

```http
POST /screen
```

## Request Body

| Field | Type | Required | Description |
|------|------|----------|-------------|
| name | string | ✅ | Name to screen |
| threshold | float | No | Minimum similarity score used for matching |
| country | string | No | Restrict matching to a specific ISO country code |
| date_of_birth | string | No | Subject's date of birth, `YYYY-MM-DD` or `YYYY` |
| exclude_dob_mismatch | boolean | No | Drop matches whose known birth year contradicts `date_of_birth` (default `false`) |

### Validation

- `name` must be between **2 and 200 characters**.
- `threshold` defaults to **0.75** when omitted.
- `date_of_birth` must be `YYYY-MM-DD` or `YYYY`; anything else returns HTTP 400.

### Date of birth matching

Name matching alone cannot separate two people who share a name. When you supply `date_of_birth`, each match carries `explanation.dob_match`:

| Value | Meaning |
|------|---------|
| `exact` | Full date of birth agrees. Strong confirmation. |
| `year` | Birth year agrees. Either you supplied only a year, or the source knows only the year (Wikidata reports a year-only birth as 1 January). |
| `mismatch` | Birth years differ. Probably a different person. |
| `unknown` | The profile has no date of birth, so it cannot be confirmed or ruled out. |

Results with an `exact` match are listed first and `mismatch` results last. `match_score` is the name score and is not changed by the date of birth. Mismatches are still returned by default, because a source date can be wrong and a missed PEP costs more than a reviewed false positive. Set `exclude_dob_mismatch` to `true` to drop them.

### Match explanation

Every match includes an `explanation` object:

| Field | Description |
|------|-------------|
| name_similarity | Score against the profile's primary name |
| best_variant_score | Highest score across the primary name and all aliases |
| matched_variant | The alias that scored best, when it beat the primary name |
| orthographic | Spelling similarity of the best-scoring form |
| phonetic | Sound-alike similarity of the best-scoring form |
| dob_match | See above. `null` when no `date_of_birth` was supplied |

## Example Request

```bash
curl -X POST https://api-pep.102-37-18-200.sslip.io/api/v1/screen \
  -H "Content-Type: application/json" \
  -d '{
    "name": "John Mahama",
    "threshold": 0.75
  }'
```

## Example Response

```json
{
  "query": "John Mahama",
  "threshold": 0.75,
  "total_matches": 2,
  "matches": [
    {
      "pep_id": "wd:Q50678",
      "matched_name": "John Mahama",
      "match_score": 1.0,
      "pep_tier": 1,
      "risk_level": "high",
      "is_active": false,
      "nationality": "GH"
    }
  ],
  "screening_id": "4820731b-862d-462f-87f1-90a9d1ce768d",
  "screened_at": "2026-07-12T17:44:39Z"
}
```

## Response Fields

| Field | Description |
|------|-------------|
| query | Original search term |
| threshold | Matching threshold used |
| total_matches | Number of matches found |
| matches | Matching PEP profiles |
| screening_id | Unique screening identifier |
| screened_at | Timestamp of the screening |

---

## Batch Screening

Screen multiple names in a single request.

## Endpoint

```http
POST /screen/batch
```

A batch request accepts a list of **objects**, not plain strings.


### Constraints

- Maximum **50 names** per request. Exceeding the limit returns **HTTP 400** with code `VALIDATION_ERROR`.
- `threshold` defaults to **0.65** if omitted.
- Each entry may carry its own `country` and `date_of_birth`. `exclude_dob_mismatch` is set once for the whole batch.

### Failed entries

Each result has a `status`. When screening one name fails, that entry is returned with `status: "error"`, an `error` message and an empty `matches` list, and the response's `failed_queries` counts such entries. **An error is not a clear result.** Check `failed_queries` and screen those names again.

## Example Request

```bash
curl -X POST https://api-pep.102-37-18-200.sslip.io/api/v1/screen/batch \
  -H "Content-Type: application/json" \
  -d '{
    "threshold": 0.65,
    "names": [
      {
        "name": "John Mahama"
      },
      {
        "name": "Ngozi Okonjo-Iweala",
        "country": "NG"
      }
    ]
  }'
```

## Example Response

```json
{
  "results": [
    {
      "query_name": "John Mahama",
      "match_count": 2,
      "matches": [
        {
          "pep_id": "wd:Q50678",
          "matched_name": "John Mahama",
          "match_score": 1.0
        }
      ]
    },
    {
      "query_name": "Ngozi Okonjo-Iweala",
      "match_count": 0,
      "matches": [],
      "status": "ok",
      "error": null
    }
  ],
  "total_queries": 2,
  "total_matches": 2,
  "failed_queries": 0,
  "screening_id": "48807620-8c97-4d80-8310-ae53ac757d77",
  "screened_at": "2026-07-12T17:45:07Z",
  "threshold": 0.65
}
```

---

## Search

Search the AfricaPEP database using full-text search with optional filters.

## Endpoint

```http
GET /search
```

## Query Parameters

| Parameter | Type | Description |
|----------|------|-------------|
| q | string | Search query (required) |
| country | string | Filter by ISO country code |
| tier | integer | Filter by PEP tier |
| active | boolean | Filter by active status |
| page | integer | Page number |
| limit | integer | Number of results per page |


### Parameter Constraints

- `limit` defaults to **20**.
- Maximum `limit` is **100**.
- `tier` accepts values **1**, **2**, or **3**.

## Example Requests

Search by name:

```bash
curl "https://api-pep.102-37-18-200.sslip.io/api/v1/search?q=mahama"
```

Filter by country:

```bash
curl "https://api-pep.102-37-18-200.sslip.io/api/v1/search?q=mahama&country=GH"
```

Filter by tier:

```bash
curl "https://api-pep.102-37-18-200.sslip.io/api/v1/search?q=mahama&tier=1"
```

## Example Response

```json
{
  "query": "mahama",
  "total": 24,
  "page": 1,
  "limit": 20,
  "results": [
    {
      "id": "wd:Q50678",
      "full_name": "John Mahama",
      "pep_tier": 1,
      "risk_level": "high",
      "is_active": false,
      "nationality": "GH"
    }
  ]
}
```

---

## Profile Detail

Retrieve the complete profile for a Politically Exposed Person.

## Endpoint

```http
GET /pep/{pep_id}
```

Use the `id` returned from the Search endpoint or the `pep_id` returned from the Screening endpoint.

## Example Request

```bash
curl "https://api-pep.102-37-18-200.sslip.io/api/v1/pep/wd:Q50678"
```

## Example Response

```json
{
  "id": "wd:Q50678",
  "full_name": "John Mahama",
  "aliases": [
    "John Mahama",
    "Mahama, John",
    "J. Mahama"
  ],
  "date_of_birth": "1958-11-29",
  "nationality": "GH",
  "pep_tier": 1,
  "risk_level": "high",
  "is_active_pep": false,
  "positions": [
    {
      "title": "President of Ghana",
      "country": "GH",
      "is_current": false
    }
  ],
  "sources": [
    {
      "source_type": "WIKIDATA"
    }
  ]
}
```

The profile endpoint returns detailed information including:

- Personal information
- Known aliases
- Date of birth
- Nationality
- PEP tier
- Risk level
- Current and previous positions
- Source references
- Active status

---

## Coverage and Data Quality

Per-country coverage, completeness and freshness. Use it to judge how much weight a "no match" carries for a given country.

```http
GET /coverage
```

```bash
curl "https://api-pep.102-37-18-200.sslip.io/api/v1/coverage"
```

```json
{
  "generated_at": "2026-11-22T12:00:00+00:00",
  "total_countries": 54,
  "countries_flagged": 9,
  "last_scrape": {
    "status": "SUCCESS",
    "finished_at": "2026-11-22T05:58:10+00:00",
    "records_processed": 118204
  },
  "countries": [
    {
      "code": "GH",
      "name": "Ghana",
      "region": "West",
      "total_peps": 2764,
      "active_peps": 1420,
      "tier_1": 410,
      "tier_2": 2301,
      "tier_3": 53,
      "active_tier_1": 96,
      "with_date_of_birth_pct": 61.4,
      "active_without_position_pct": 0.8,
      "last_updated": "2026-11-22T05:58:10+00:00",
      "flags": []
    }
  ]
}
```

The figures above are illustrative. `last_scrape.status` is `SUCCESS`, `PARTIAL` (some countries or the search-index sync failed) or `FAILED`.

| Flag | Meaning |
|------|---------|
| `no_active_tier_1` | No sitting head of state, minister or top judge is held for this country |
| `active_without_position` | More than 5% of active profiles list no current position |
| `stale` | No profile refreshed in the last 14 days |
| `low_coverage` | Fewer than 200 profiles |
| `no_data` | No profiles at all |

Results are cached for 10 minutes.

---

## FollowTheMoney Export

A profile as [FollowTheMoney](https://followthemoney.tech/) entities, the format used by OpenSanctions and Aleph.

```http
GET /pep/{pep_id}/ftm
```

```bash
curl "https://api-pep.102-37-18-200.sslip.io/api/v1/pep/wd:Q50678/ftm"
```

The response is `{"entities": [...]}` holding one `Person` (tagged `role.pep`), one `Position` per office, and one `Occupancy` per office held with `startDate`, `endDate` and a `status` of `current`, `ended` or `unknown`. A person with a Wikidata item is identified by the bare QID (`Q50678`), the convention OpenSanctions uses.

To export the whole database as a newline-delimited `.ftm.json` file, run `python -m scripts.export_ftm` against your own deployment.

---

## Rate Limits

The API enforces the following rate limits per client IP:

| Endpoint | Limit |
|----------|-------|
| `POST /screen` | 60 requests per minute |
| `POST /screen/batch` | 20 requests per minute |
| `GET /search` | 120 requests per minute |
| `GET /pep/{pep_id}`, `/graph`, `/ftm` | 120 requests per minute each |

When a rate limit is exceeded, the API returns **HTTP 429 Too Many Requests**.

Example response:

```json
{
  "detail": "Rate limit exceeded. Please slow down and retry shortly.",
  "code": "RATE_LIMIT_EXCEEDED"
}
```

Clients should implement retry or exponential backoff when receiving HTTP 429 responses.

> **Note**
>
> Limits are tracked in memory per API worker process, so the effective ceiling can be somewhat higher than the stated values when the API runs with multiple workers, and counters reset when the service restarts. Treat the stated values as the guaranteed floor and do not design clients that depend on exceeding them.

---

## Error Responses

The API uses standard HTTP status codes.

| Status | Meaning                         |
| ------ | ------------------------------- |
| 200    | Request successful              |
| 400    | Invalid request                 |
| 401    | Missing or invalid API key      |
| 404    | Resource not found              |
| 429    | Too many requests               |
| 500    | Internal server error           |
| 503    | Service temporarily unavailable |


Error responses use a consistent format:

```json
{
  "detail": "...",
  "code": "..."
}
```

| Code | Status | When |
|------|--------|------|
| `VALIDATION_ERROR` | 400 | A request field is missing or invalid |
| `BAD_REQUEST` | 400 | The request itself is malformed |
| `UNAUTHORIZED` | 401 | Missing or invalid API key on a protected path |
| `NOT_FOUND` | 404 | Unknown profile id or path |
| `REQUEST_TOO_LARGE` | 413 | Request body over the size limit |
| `RATE_LIMIT_EXCEEDED` | 429 | Too many requests |
| `INTERNAL_ERROR` | 500 | Unexpected server error |
| `DATABASE_UNAVAILABLE` | 503 | A database is temporarily unreachable |



---

## Notes

- Use HTTPS for all requests.
- Send request bodies as JSON.
- Batch screening accepts a list of objects, not plain strings.
- Search supports filtering by country, tier, active status, pagination, and page size.
- This document is the public API reference for production deployments.
