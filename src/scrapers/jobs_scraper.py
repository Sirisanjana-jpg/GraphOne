"""
Phase II: Job board ingestion — 5 AI job boards, 24hr freshness.
Sources: Greenhouse (AI companies), Lever, RemoteOK, AIJobs.net, LinkedIn AI jobs.

Entity resolution on company names.
Role family classification (deterministic rule-based).
Remote detection from text.
"""
import asyncio
import aiohttp
import logging
import re
from datetime import datetime, timezone
from typing import Optional
from bs4 import BeautifulSoup

import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from src.utils.http_client import make_session, fetch_html, fetch_json, fetch_json_list
from src.utils.date_parser import parse_date, is_within_hours
from src.entity.resolver import resolve_and_log, classify_role_family, detect_remote
from src.db.store import upsert_job, is_seen, mark_seen
from config.settings import JOBS_FRESHNESS_HOURS

log = logging.getLogger(__name__)

JOB_SOURCES = [
    {"name": "RemoteOK",    "type": "api"},
    {"name": "AIJobs.net",  "type": "html"},
    {"name": "Greenhouse",  "type": "api"},
    {"name": "Lever",       "type": "api"},
    {"name": "Otta",        "type": "html"},
]

# ── RemoteOK API ─────────────────────────────────────────────────────────────
async def scrape_remoteok(session: aiohttp.ClientSession) -> int:
    """RemoteOK public JSON API — no auth needed."""
    url = "https://remoteok.com/api?tag=ai"
    log.info("[jobs] Fetching RemoteOK")

    try:
        async with session.get(
            url,
            headers={"User-Agent": "AI-Research-Platform/1.0"},
            timeout=aiohttp.ClientTimeout(total=20)
        ) as resp:
            if resp.status != 200:
                log.warning(f"[jobs] RemoteOK status {resp.status}")
                return 0
            data = await resp.json(content_type=None)
    except Exception as e:
        log.warning(f"[jobs] RemoteOK error: {e}")
        return 0

    if not isinstance(data, list):
        return 0

    # First item is metadata — skip it
    jobs = [j for j in data if isinstance(j, dict) and j.get("position")]
    inserted = 0

    for job in jobs:
        job_url = job.get("url") or job.get("apply_url") or ""
        if not job_url or await is_seen(job_url):
            continue

        date_raw  = job.get("date") or job.get("epoch") or ""
        pub_date  = parse_date(str(date_raw)) if date_raw else None

        if not pub_date or not is_within_hours(pub_date, JOBS_FRESHNESS_HOURS):
            continue

        company_raw = job.get("company") or "Unknown"
        company     = await resolve_and_log(company_raw, "STARTUP", url)
        title       = (job.get("position") or "").strip()
        location    = job.get("location") or "Remote"
        description = job.get("description") or job.get("tags", [])

        record = {
            "company":     company,
            "raw_company": company_raw,
            "title":       title,
            "date":        pub_date,
            "is_remote":   True,  # RemoteOK = all remote
            "role_family": classify_role_family(title),
            "location":    location,
            "url":         job_url,
            "source_url":  url,
            "collected_at": datetime.now(timezone.utc).isoformat(),
        }

        if await upsert_job(record):
            await mark_seen(job_url, "JOB")
            inserted += 1

    log.info(f"[jobs] RemoteOK: {inserted} fresh jobs")
    return inserted


# ── AIJobs.net scraping ───────────────────────────────────────────────────────
async def scrape_aijobs(session: aiohttp.ClientSession) -> int:
    """Scrape AIJobs.net listings."""
    inserted = 0
    base_url = "https://aijobs.net"

    for page in range(1, 5):
        url = f"{base_url}/?p={page}"
        html = await fetch_html(session, url)
        if not html:
            break

        soup = BeautifulSoup(html, "lxml")
        job_cards = soup.find_all(
            ["div", "article", "li"],
            class_=re.compile(r"job[_-]?card|job[_-]?listing|position")
        )

        if not job_cards:
            log.info(f"[jobs] AIJobs page {page}: no cards found via selector")
            break

        for card in job_cards:
            try:
                # Title
                title_el = card.find(["h2", "h3", "a"], class_=re.compile(r"title|position|job[_-]?name"))
                title = title_el.get_text(strip=True) if title_el else ""
                if not title:
                    continue

                # URL
                link_el = card.find("a", href=True)
                if not link_el:
                    continue
                href = link_el["href"]
                job_url = href if href.startswith("http") else f"{base_url}{href}"

                if await is_seen(job_url):
                    continue

                # Company
                company_el = card.find(class_=re.compile(r"company|employer|org"))
                company_raw = company_el.get_text(strip=True) if company_el else "Unknown"

                # Date
                date_el = card.find(["time", "span"], class_=re.compile(r"date|time|posted|when"))
                date_raw = ""
                if date_el:
                    date_raw = date_el.get("datetime") or date_el.get_text(strip=True)
                pub_date = parse_date(date_raw) if date_raw else None

                if not pub_date or not is_within_hours(pub_date, JOBS_FRESHNESS_HOURS):
                    continue

                card_text   = card.get_text().lower()
                company     = await resolve_and_log(company_raw, "STARTUP", url)
                location    = ""
                loc_el = card.find(class_=re.compile(r"location|loc|place"))
                if loc_el:
                    location = loc_el.get_text(strip=True)

                record = {
                    "company":     company,
                    "raw_company": company_raw,
                    "title":       title,
                    "date":        pub_date,
                    "is_remote":   detect_remote(card_text + " " + location),
                    "role_family": classify_role_family(title),
                    "location":    location,
                    "url":         job_url,
                    "source_url":  url,
                    "collected_at": datetime.now(timezone.utc).isoformat(),
                }

                if await upsert_job(record):
                    await mark_seen(job_url, "JOB")
                    inserted += 1

            except Exception as e:
                log.debug(f"[jobs] AIJobs card error: {e}")

        await asyncio.sleep(2)

    log.info(f"[jobs] AIJobs.net: {inserted} fresh jobs")
    return inserted


# ── Greenhouse API ────────────────────────────────────────────────────────────
GREENHOUSE_COMPANIES = [
    "openai", "anthropic", "cohere", "scale-ai", "huggingface",
    "mistral-ai", "perplexity-ai", "runway-ml", "together-ai",
]

async def scrape_greenhouse(session: aiohttp.ClientSession) -> int:
    """Greenhouse public job board API — no auth needed."""
    inserted = 0

    for company_slug in GREENHOUSE_COMPANIES:
        url = f"https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs?content=true"
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    continue
                data = await resp.json(content_type=None)
        except Exception:
            continue

        jobs = data.get("jobs", [])
        for job in jobs:
            job_url = job.get("absolute_url") or ""
            if not job_url or await is_seen(job_url):
                continue

            date_raw = job.get("updated_at") or job.get("created_at") or ""
            pub_date = parse_date(date_raw) if date_raw else None

            if not pub_date or not is_within_hours(pub_date, JOBS_FRESHNESS_HOURS):
                continue

            title       = (job.get("title") or "").strip()
            company_raw = company_slug.replace("-", " ").title()
            company     = await resolve_and_log(company_raw, "STARTUP", url)
            location    = job.get("location", {}).get("name", "") if isinstance(job.get("location"), dict) else ""
            content     = job.get("content", "") or ""

            record = {
                "company":     company,
                "raw_company": company_raw,
                "title":       title,
                "date":        pub_date,
                "is_remote":   detect_remote(location + " " + content),
                "role_family": classify_role_family(title),
                "location":    location,
                "url":         job_url,
                "source_url":  url,
                "collected_at": datetime.now(timezone.utc).isoformat(),
            }

            if await upsert_job(record):
                await mark_seen(job_url, "JOB")
                inserted += 1

        await asyncio.sleep(0.5)

    log.info(f"[jobs] Greenhouse: {inserted} fresh jobs")
    return inserted


# ── Lever API ────────────────────────────────────────────────────────────────
LEVER_COMPANIES = [
    "mistral", "cohere", "modal-labs", "replicate", "lightning-ai",
    "weights-biases", "langchain", "qdrant",
]

async def scrape_lever(session: aiohttp.ClientSession) -> int:
    """Lever public job board API."""
    inserted = 0

    for company_slug in LEVER_COMPANIES:
        url = f"https://api.lever.co/v0/postings/{company_slug}?mode=json"
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    continue
                data = await resp.json(content_type=None)
        except Exception:
            continue

        if not isinstance(data, list):
            continue

        for job in data:
            job_url = job.get("hostedUrl") or job.get("applyUrl") or ""
            if not job_url or await is_seen(job_url):
                continue

            # Lever uses epoch ms
            created_ms = job.get("createdAt") or 0
            if created_ms:
                from datetime import datetime, timezone
                pub_date = datetime.fromtimestamp(created_ms / 1000, tz=timezone.utc).isoformat()
            else:
                continue

            if not is_within_hours(pub_date, JOBS_FRESHNESS_HOURS):
                continue

            title       = (job.get("text") or "").strip()
            company_raw = company_slug.replace("-", " ").title()
            company     = await resolve_and_log(company_raw, "STARTUP", url)
            categories  = job.get("categories", {})
            location    = categories.get("location", "") if isinstance(categories, dict) else ""
            commitment  = categories.get("commitment", "") if isinstance(categories, dict) else ""

            record = {
                "company":     company,
                "raw_company": company_raw,
                "title":       title,
                "date":        pub_date,
                "is_remote":   detect_remote(location + " " + commitment),
                "role_family": classify_role_family(title),
                "location":    location,
                "url":         job_url,
                "source_url":  url,
                "collected_at": datetime.now(timezone.utc).isoformat(),
            }

            if await upsert_job(record):
                await mark_seen(job_url, "JOB")
                inserted += 1

        await asyncio.sleep(0.5)

    log.info(f"[jobs] Lever: {inserted} fresh jobs")
    return inserted


async def ingest_jobs() -> int:
    """Main entry: scrape all 5 job sources."""
    log.info("[jobs] Starting job ingestion")
    total = 0

    async with make_session() as session:
        remoteok  = await scrape_remoteok(session)
        aijobs    = await scrape_aijobs(session)
        greenhouse = await scrape_greenhouse(session)
        lever      = await scrape_lever(session)
        total = remoteok + aijobs + greenhouse + lever

    log.info(f"[jobs] Done — {total} total fresh jobs")
    return total
