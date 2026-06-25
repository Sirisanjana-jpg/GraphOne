# GraphOne Intelligence Pipeline

A production-grade data intelligence pipeline that ingests AI research papers, startups, products, news, and jobs from primary sources into a structured SQLite database and exports to Google Sheets.

---

## Architecture

```
                        ┌─────────────────────────────────┐
                        │         Orchestrator (main.py)   │
                        └──┬──────────┬──────────┬─────────┘
                           │          │          │
              ┌────────────┘    ┌─────┘    ┌─────┘
              ▼                 ▼          ▼
       ┌─────────────┐  ┌──────────┐  ┌──────────┐
       │ arXiv API   │  │ YC API   │  │ RSS/Jobs │
       │ + GitHub    │  │ + PH     │  │ 5 sources│
       └──────┬──────┘  └────┬─────┘  └────┬─────┘
              │               │             │
              └───────────────┴─────────────┘
                              │
                      ┌───────▼────────┐
                      │  LLM Chain     │
                      │  Gemini Flash  │
                      │  → Groq Llama3 │
                      │  → DeepSeek    │
                      └───────┬────────┘
                              │
                      ┌───────▼────────┐
                      │ Entity Resolver │
                      │ (RapidFuzz)    │
                      └───────┬────────┘
                              │
                      ┌───────▼────────┐
                      │  SQLite (WAL)  │
                      └───────┬────────┘
                              │
                      ┌───────▼────────┐
                      │ Google Sheets  │
                      │   (6 tabs)     │
                      └────────────────┘
```

**Data sources:**
- arXiv Atom API → research papers with GitHub star enrichment via Papers with Code
- YCombinator API → AI startups
- Product Hunt + TheresAnAIForThat → AI products
- VentureBeat, The Verge, MIT Tech Review, Wired, TechCrunch → news (RSS)
- RemoteOK, AIJobs.net, Greenhouse, Lever → jobs

**Zero hallucination policy:** Every database record has a `source_url` field pointing to the exact API endpoint it was fetched from. The LLM extraction chain is instructed to return `null` for any field not explicitly present in the source content — it never infers or fabricates. Dates that cannot be verified are discarded (for news/jobs) or stored as `null` (for papers/startups).

---

## Stack

| Layer | Technology |
|-------|-----------|
| Runtime | Python 3.10+ |
| Async I/O | `asyncio` + `aiohttp` |
| Database | SQLite with WAL mode + FTS5 |
| Schema validation | Pydantic v2 |
| LLM clients | `google-generativeai`, `groq` |
| Entity resolution | `rapidfuzz` |
| HTML parsing | `beautifulsoup4` + `lxml` |
| Sheets export | `google-api-python-client` |
| Retry logic | `tenacity` |

---

## Prerequisites

- Python 3.10+
- `pip install -r requirements.txt`
- API keys for Gemini (primary LLM) and Groq (fallback) — both free tier
- GitHub token for star count enrichment (optional, strongly recommended)
- Google Cloud OAuth credentials for Sheets export

---

## Configuration

```bash
cp .env.example .env
```

| Variable | Source | Required |
|----------|--------|----------|
| `GEMINI_API_KEY` | [aistudio.google.com/app/apikey](https://aistudio.google.com/app/apikey) | Yes |
| `GROQ_API_KEY` | [console.groq.com/keys](https://console.groq.com/keys) | Yes |
| `DEEPSEEK_API_KEY` | [platform.deepseek.com](https://platform.deepseek.com) | No |
| `GITHUB_TOKEN` | [github.com/settings/tokens](https://github.com/settings/tokens) | Recommended |
| `GOOGLE_SHEETS_ID` | Set automatically by `setup_sheets.py` | Yes (for export) |

All LLM keys are free tier — no credit card required.

---

## Google Sheets Setup

```bash
# 1. Create project at console.cloud.google.com
# 2. Enable "Google Sheets API"
# 3. OAuth consent screen → External → add your email as test user
# 4. Credentials → OAuth Client ID → Desktop App → Download JSON
# 5. Place the file at config/google_credentials.json

python setup_sheets.py
```

The script opens a browser for one-time OAuth authorization, creates the spreadsheet, and writes `GOOGLE_SHEETS_ID` to your `.env`. Subsequent runs use a cached token at `config/token.json`.

---

## Running the Pipeline

```bash
# Full pipeline — all phases sequentially, exports to Sheets on completion
python main.py

# Individual phases
python main.py --phase papers     # arXiv ingestion (~45–90 min for 1000 papers)
python main.py --phase startups   # YC + Product Hunt
python main.py --phase news       # RSS feeds, 24hr freshness filter
python main.py --phase jobs       # Job boards, 24hr freshness filter

# Utilities
python main.py --export           # Export current DB state to Sheets
python main.py --stats            # Print record counts per table
```

**Parallelizing phases** (recommended to save time):

```bash
# Run these in separate terminals simultaneously
python main.py --phase papers &
python main.py --phase startups &
python main.py --phase news &
python main.py --phase jobs
```

---

## Expected Runtime

| Phase | Records | Time |
|-------|---------|------|
| Papers (arXiv, 9 categories) | 1,000+ | 45–90 min |
| Startups (YC API) | 500+ | 10–15 min |
| Products (Product Hunt + TAAFT) | 500+ | 15–20 min |
| News (5 RSS sources) | varies | 3–5 min |
| Jobs (4 API sources) | varies | 5–10 min |
| Sheets export | all tables | 2–3 min |

arXiv enforces a 3-second inter-request rate limit — the slow pace is expected and respected.

---

## Output Schema

### Startups
| Field | Type | Source |
|-------|------|--------|
| `schemaVersion` | `"1.0"` | static |
| `recordType` | `"STARTUP"` | static |
| `source.name` | string | scraper |
| `source.url` | string | verbatim |
| `content.entityName` | string | resolved via seed list |
| `content.employeeCount` | integer \| null | source API |
| `collectedAt` | ISO-8601 | runtime |

### Research Papers
| Field | Type | Source |
|-------|------|--------|
| `content.title` | string | arXiv `<title>` |
| `content.authors` | string[] | arXiv `<author>` |
| `content.paper_url` | string | computed from arXiv ID |
| `content.github_url` | string \| null | Papers with Code API |
| `content.github_stars` | integer \| null | GitHub REST API |
| `content.published_date` | ISO-8601 | arXiv `<published>` verbatim |

### Jobs
| Field | Type | Source |
|-------|------|--------|
| `content.company` | string | resolved canonical name |
| `content.date` | ISO-8601 | source API, verified <24hr |
| `content.is_remote` | boolean | keyword detection |
| `content.role_family` | string | rule-based classifier |

Full schema definitions: `src/db/models.py`

---

## Entity Resolution

Canonical name resolution runs in four tiers:

1. **Exact match** — against a seed list of 50 known AI companies (`src/entity/resolver.py`)
2. **Normalized exact** — lowercase + punctuation stripped (`"OpenAI, Inc."` → `"openai"` → `"OpenAI"`)
3. **Fuzzy match** — `rapidfuzz.partial_ratio` then `token_sort_ratio` at threshold 85
4. **Unresolved** — raw name returned as-is, logged with `match_score: 0`

Every resolution is written to the `entity_mapping_log` table and exported to the Entity Mapping Log tab in Sheets, including the method and confidence score.

---

## LLM Extraction Chain

```
Gemini 1.5 Flash (primary, 15 RPM free)
    → on 429/failure: Groq Llama3-70B (30 RPM free)
        → on 429/failure: DeepSeek Chat (60 RPM free)
```

**Rate limit handling:** exponential backoff with jitter on 429 responses. Each provider gets 3 attempts before cascading.

**Context overflow (413):** content is chunked at 12,000 characters (~3k tokens) with 500-character overlap before the first LLM call — the pipeline never sends an oversized payload.

**Anti-hallucination prompt engineering:** every extraction prompt explicitly instructs the model to return `null` for fields not present in the content, and the JSON extraction layer validates structure before storage.

---

## Freshness Guarantee (News + Jobs)

Date resolution runs in priority order:

1. Meta tags (`article:published_time`, `datePublished`, `og:published_time`)
2. JSON-LD structured data (`datePublished`, `dateCreated`)
3. HTML `<time datetime="">` elements
4. URL date patterns (`/2024/06/25/`)
5. Byline text scanning

Records are discarded (not stored) if no date can be extracted or if the verified date exceeds 24 hours. The `seen_urls` table prevents re-fetching URLs already processed in prior runs.

---

## Scaling to 500k Records

The current architecture scales horizontally without code changes:

**Database:** swap `aiosqlite` for `asyncpg` and point `DB_PATH` at a PostgreSQL connection string. The schema is identical. `seen_urls` in a shared DB provides distributed deduplication across crawler nodes.

**Throughput:** replace `asyncio.gather` task lists with a Celery + Redis queue. Each scraper function is already a pure async coroutine — wrapping it as a Celery task requires no refactoring.

**arXiv alone contains 2M+ papers.** With `max_results=100` across 9 AI categories, 500k records is achievable in approximately 5 days of continuous crawling at the rate limit.

**Anti-bot at scale:** add proxy rotation (Bright Data / Oxylabs) by replacing the `aiohttp.TCPConnector` in `src/utils/http_client.py`. The rest of the pipeline is unaffected.

---

## Project Structure

```
graphone-pipeline/
├── main.py                        # CLI orchestrator
├── setup_sheets.py                # One-time OAuth + spreadsheet creation
├── requirements.txt
├── .env.example
├── config/
│   └── settings.py                # Centralized env-var config
├── src/
│   ├── scrapers/
│   │   ├── arxiv_scraper.py       # arXiv XML parsing + GitHub enrichment
│   │   ├── startup_scraper.py     # YC API + Product Hunt + TAAFT
│   │   ├── news_scraper.py        # RSS ingestion + freshness verification
│   │   └── jobs_scraper.py        # RemoteOK + AIJobs + Greenhouse + Lever
│   ├── llm/
│   │   └── chain.py               # Fallback chain + chunking + JSON extraction
│   ├── entity/
│   │   └── resolver.py            # Fuzzy canonical name resolution
│   ├── db/
│   │   ├── models.py              # Pydantic schemas
│   │   ├── store.py               # Async SQLite with UNIQUE deduplication
│   │   └── ingestion-log.py       # Per-run audit trail
│   ├── sheets/
│   │   └── exporter.py            # 6-tab Google Sheets export
│   └── utils/
│       ├── http_client.py         # Async HTTP, retry, per-host rate limiting
│       └── date_parser.py         # Multi-strategy date extraction + normalization
├── data/
│   └── graphone.db                # SQLite (auto-created on first run)
└── logs/
    └── pipeline_<timestamp>.log
```

---

## Delivery Checklist

- [ ] `python main.py --stats` shows ≥1000 papers, ≥1000 startups, ≥1000 products
- [ ] Google Sheet has 6 populated tabs with headers matching the schema above
- [ ] Every row in Research Papers has a non-null `content.paper_url` starting with `https://arxiv.org/abs/`
- [ ] Every row in News has `content.freshness_verified = True`
- [ ] Entity Mapping Log tab shows raw → canonical mappings with method and score
- [ ] `.env` is not committed to git (`git status` shows no `.env`)
