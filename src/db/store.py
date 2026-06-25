"""
SQLite async store — single source of truth for all pipeline data.
Deduplication enforced at DB level via UNIQUE constraints.
Every record has source_url — no orphan records.
"""
import aiosqlite
import json
import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from config.settings import DB_PATH
from datetime import datetime, timezone
import os

os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS startups (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_name  TEXT NOT NULL,
    raw_name     TEXT NOT NULL,
    source_name  TEXT NOT NULL,
    source_url   TEXT NOT NULL,
    data         TEXT NOT NULL,   -- JSON blob
    collected_at TEXT NOT NULL,
    UNIQUE(entity_name, source_url)
);

CREATE TABLE IF NOT EXISTS products (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    product_name   TEXT NOT NULL,
    startup_name   TEXT NOT NULL,
    raw_startup    TEXT NOT NULL,
    pricing_model  TEXT NOT NULL,
    source_name    TEXT NOT NULL,
    source_url     TEXT NOT NULL,
    data           TEXT NOT NULL,
    collected_at   TEXT NOT NULL,
    UNIQUE(product_name, source_url)
);

CREATE TABLE IF NOT EXISTS research_papers (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    arxiv_id       TEXT NOT NULL UNIQUE,
    title          TEXT NOT NULL,
    authors        TEXT NOT NULL,   -- JSON array
    paper_url      TEXT NOT NULL,
    abstract       TEXT,
    github_url     TEXT,
    github_stars   INTEGER,
    published_date TEXT NOT NULL,
    categories     TEXT NOT NULL,   -- JSON array
    source_url     TEXT NOT NULL,
    collected_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company      TEXT NOT NULL,
    raw_company  TEXT NOT NULL,
    title        TEXT NOT NULL,
    date         TEXT NOT NULL,
    is_remote    INTEGER NOT NULL,
    role_family  TEXT NOT NULL,
    location     TEXT,
    url          TEXT NOT NULL UNIQUE,
    source_url   TEXT NOT NULL,
    collected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS news (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    title               TEXT NOT NULL,
    url                 TEXT NOT NULL UNIQUE,
    source_name         TEXT NOT NULL,
    source_url          TEXT NOT NULL,
    published_at        TEXT NOT NULL,
    full_text           TEXT,
    freshness_verified  INTEGER NOT NULL DEFAULT 0,
    collected_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_mapping_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_name       TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    entity_type    TEXT NOT NULL,
    match_score    REAL NOT NULL,
    match_method   TEXT NOT NULL,
    source_url     TEXT NOT NULL,
    collected_at   TEXT NOT NULL,
    UNIQUE(raw_name, entity_type)
);

CREATE TABLE IF NOT EXISTS seen_urls (
    url          TEXT PRIMARY KEY,
    first_seen   TEXT NOT NULL,
    record_type  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_startups_entity  ON startups(entity_name);
CREATE INDEX IF NOT EXISTS idx_papers_date      ON research_papers(published_date DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_date        ON jobs(date DESC);
CREATE INDEX IF NOT EXISTS idx_news_published   ON news(published_at DESC);
"""


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(SCHEMA_SQL)
        await db.commit()


async def is_seen(url: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT 1 FROM seen_urls WHERE url=?", (url,))
        return await cur.fetchone() is not None


async def mark_seen(url: str, record_type: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO seen_urls (url, first_seen, record_type) VALUES (?,?,?)",
            (url, datetime.now(timezone.utc).isoformat(), record_type)
        )
        await db.commit()


async def upsert_startup(record: dict) -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO startups
            (entity_name, raw_name, source_name, source_url, data, collected_at)
            VALUES (?,?,?,?,?,?)
        """, (
            record["entity_name"], record["raw_name"], record["source_name"],
            record["source_url"], json.dumps(record.get("data", {})), record["collected_at"]
        ))
        await db.commit()
    return record["entity_name"]


async def upsert_product(record: dict) -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO products
            (product_name, startup_name, raw_startup, pricing_model, source_name, source_url, data, collected_at)
            VALUES (?,?,?,?,?,?,?,?)
        """, (
            record["product_name"], record["startup_name"], record["raw_startup"],
            record["pricing_model"], record["source_name"], record["source_url"],
            json.dumps(record.get("data", {})), record["collected_at"]
        ))
        await db.commit()
    return record["product_name"]


async def upsert_paper(record: dict) -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO research_papers
            (arxiv_id, title, authors, paper_url, abstract, github_url,
             github_stars, published_date, categories, source_url, collected_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (
            record["arxiv_id"], record["title"],
            json.dumps(record.get("authors", [])), record["paper_url"],
            record.get("abstract"), record.get("github_url"),
            record.get("github_stars"), record["published_date"],
            json.dumps(record.get("categories", [])),
            record["source_url"], record["collected_at"]
        ))
        await db.commit()
    return record["arxiv_id"]


async def upsert_job(record: dict) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute("""
                INSERT OR IGNORE INTO jobs
                (company, raw_company, title, date, is_remote, role_family,
                 location, url, source_url, collected_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (
                record["company"], record["raw_company"], record["title"],
                record["date"], int(record["is_remote"]), record["role_family"],
                record.get("location"), record["url"],
                record["source_url"], record["collected_at"]
            ))
            await db.commit()
            return True
        except Exception:
            return False


async def upsert_news(record: dict) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute("""
                INSERT OR IGNORE INTO news
                (title, url, source_name, source_url, published_at,
                 full_text, freshness_verified, collected_at)
                VALUES (?,?,?,?,?,?,?,?)
            """, (
                record["title"], record["url"], record["source_name"],
                record["source_url"], record["published_at"],
                record.get("full_text"), int(record.get("freshness_verified", False)),
                record["collected_at"]
            ))
            await db.commit()
            return True
        except Exception:
            return False


async def upsert_entity_mapping(record: dict) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO entity_mapping_log
            (raw_name, canonical_name, entity_type, match_score, match_method, source_url, collected_at)
            VALUES (?,?,?,?,?,?,?)
        """, (
            record["raw_name"], record["canonical_name"], record["entity_type"],
            record["match_score"], record["match_method"],
            record["source_url"], record["collected_at"]
        ))
        await db.commit()


async def get_all(table: str) -> list:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(f"SELECT * FROM {table}")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def get_counts() -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        counts = {}
        for table in ["startups", "products", "research_papers", "jobs", "news", "entity_mapping_log"]:
            cur = await db.execute(f"SELECT COUNT(*) FROM {table}")
            row = await cur.fetchone()
            counts[table] = row[0] if row else 0
        return counts
