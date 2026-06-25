"""
Phase I: Startup + Product scraping
Sources:
- Crunchbase (public search pages)
- Product Hunt (public API + pages)
- YCombinator company directory
- TheresAnAIForThat (AI product directory)

All extraction via LLM chain — structured from raw HTML.
Anti-bot: browser headers + random delays + session rotation.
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
from config.settings import SCHEMA_VERSION
from src.utils.http_client import make_session, fetch_html
from src.llm.chain import llm_extract
from src.entity.resolver import resolve_and_log
from src.db.store import upsert_startup, upsert_product, is_seen, mark_seen

log = logging.getLogger(__name__)

# ── YCombinator company directory ─────────────────────────────────────────────
YC_API = "https://api.ycombinator.com/v0.1/companies"

async def scrape_yc_companies(session: aiohttp.ClientSession, target: int = 500) -> int:
    """
    YC company directory — structured JSON API, no scraping needed.
    Paginated, returns AI/ML companies.
    """
    inserted = 0
    page = 1

    while inserted < target:
        url = f"{YC_API}?page={page}&q=AI"
        source_url = url
        log.info(f"[yc] Fetching page {page}")

        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status != 200:
                    log.warning(f"[yc] Status {resp.status} on page {page}")
                    break
                data = await resp.json(content_type=None)
        except Exception as e:
            log.warning(f"[yc] Error on page {page}: {e}")
            break

        companies = data.get("companies", [])
        if not companies:
            break

        for company in companies:
            if inserted >= target:
                break

            name = (company.get("name") or "").strip()
            if not name:
                continue

            company_url = company.get("url") or f"https://www.ycombinator.com/companies/{company.get('slug', '')}"

            if await is_seen(company_url):
                continue

            canonical = await resolve_and_log(name, "STARTUP", source_url)

            record = {
                "entity_name": canonical,
                "raw_name":    name,
                "source_name": "YCombinator",
                "source_url":  company_url,
                "data": {
                    "description":   (company.get("one_liner") or "")[:500],
                    "website":        company.get("website") or "",
                    "location":       company.get("location") or "",
                    "batch":          company.get("batch") or "",
                    "founded":        str(company.get("launched_at", "")) or "",
                    "employeeCount":  None,  # not in API
                    "tags":           company.get("tags", []),
                },
                "collected_at": datetime.now(timezone.utc).isoformat(),
            }

            await upsert_startup(record)
            await mark_seen(company_url, "STARTUP")
            inserted += 1

        page += 1
        await asyncio.sleep(1)

    log.info(f"[yc] Done — inserted {inserted} startups")
    return inserted


# ── Product Hunt scraping ─────────────────────────────────────────────────────
PH_POSTS_API = "https://www.producthunt.com/frontend/graphql"

PH_QUERY = """
query {
  posts(order: NEWEST, first: 50) {
    edges {
      node {
        id
        name
        tagline
        url
        website
        votesCount
        makers { name }
        topics { name }
        pricingPlans { name price }
        createdAt
      }
    }
  }
}
"""

async def scrape_product_hunt(session: aiohttp.ClientSession, target: int = 500) -> int:
    """Scrape Product Hunt for AI products."""
    inserted = 0

    # PH public pages — iterate through category pages
    for page_num in range(1, 20):
        if inserted >= target:
            break

        url = f"https://www.producthunt.com/topics/artificial-intelligence?page={page_num}"

        html = await fetch_html(session, url)
        if not html:
            log.warning(f"[ph] Failed to fetch page {page_num}")
            break

        soup = BeautifulSoup(html, "lxml")

        # Extract product cards
        product_cards = soup.find_all("div", attrs={"data-test": re.compile(r"post-item")})
        if not product_cards:
            # Try alternate selectors
            product_cards = soup.find_all("li", class_=re.compile(r"post"))

        if not product_cards:
            log.info(f"[ph] No product cards found on page {page_num} — trying LLM extraction")
            # Fallback: LLM extract product list from HTML
            extracted = await llm_extract(
                prompt="Extract a list of AI products from this page. Each item needs: name, tagline, url, maker/company name, pricing (FREE/FREEMIUM/PAID/ENTERPRISE if mentioned).",
                content=html[:8000],
                schema_hint='[{"name": "string", "tagline": "string", "url": "string", "company": "string", "pricing": "string"}]',
            )
            if extracted and isinstance(extracted, list):
                for item in extracted:
                    if inserted >= target:
                        break
                    await _store_product(item, url, inserted)
                    inserted += 1
            await asyncio.sleep(2)
            continue

        for card in product_cards:
            if inserted >= target:
                break

            try:
                name_el = card.find(["h3", "h2", "a"], class_=re.compile(r"name|title|product"))
                name = name_el.get_text(strip=True) if name_el else ""

                link_el = card.find("a", href=True)
                product_url = ""
                if link_el:
                    href = link_el["href"]
                    product_url = href if href.startswith("http") else f"https://www.producthunt.com{href}"

                if not name or not product_url:
                    continue

                if await is_seen(product_url):
                    continue

                # Extract company/maker
                maker_el = card.find(class_=re.compile(r"maker|author|by"))
                company_raw = maker_el.get_text(strip=True) if maker_el else "Unknown"

                # Detect pricing from text
                card_text = card.get_text().lower()
                pricing = detect_pricing(card_text)

                canonical_company = await resolve_and_log(company_raw, "STARTUP", product_url)

                record = {
                    "product_name":  name,
                    "startup_name":  canonical_company,
                    "raw_startup":   company_raw,
                    "pricing_model": pricing,
                    "source_name":   "Product Hunt",
                    "source_url":    product_url,
                    "data": {
                        "tagline": card.find(class_=re.compile(r"tagline|desc")).get_text(strip=True)[:300] if card.find(class_=re.compile(r"tagline|desc")) else "",
                    },
                    "collected_at": datetime.now(timezone.utc).isoformat(),
                }

                await upsert_product(record)
                await mark_seen(product_url, "PRODUCT")
                inserted += 1

            except Exception as e:
                log.debug(f"[ph] card parse error: {e}")

        log.info(f"[ph] Page {page_num}: total inserted {inserted}")
        await asyncio.sleep(2)

    return inserted


async def _store_product(item: dict, source_url: str, idx: int) -> None:
    company_raw = item.get("company") or item.get("maker") or "Unknown"
    canonical   = await resolve_and_log(company_raw, "STARTUP", source_url)
    pricing     = detect_pricing(str(item.get("pricing", "")))

    record = {
        "product_name":  item.get("name", f"Product_{idx}"),
        "startup_name":  canonical,
        "raw_startup":   company_raw,
        "pricing_model": pricing,
        "source_name":   "Product Hunt",
        "source_url":    item.get("url", source_url),
        "data":          {"tagline": item.get("tagline", "")},
        "collected_at":  datetime.now(timezone.utc).isoformat(),
    }
    await upsert_product(record)
    await mark_seen(item.get("url", source_url), "PRODUCT")


def detect_pricing(text: str) -> str:
    t = text.lower()
    if any(k in t for k in ["enterprise", "contact us", "custom pricing", "talk to sales"]):
        return "ENTERPRISE"
    if any(k in t for k in ["freemium", "free plan", "free tier", "free + paid"]):
        return "FREEMIUM"
    if any(k in t for k in ["$", "paid", "subscription", "per month", "/mo", "pricing"]):
        return "PAID"
    if any(k in t for k in ["free", "open source", "no credit card"]):
        return "FREE"
    return "UNKNOWN"


# ── theresanaiforthat.com ─────────────────────────────────────────────────────
async def scrape_taaft(session: aiohttp.ClientSession, target: int = 300) -> int:
    """Scrape theresanaiforthat.com AI tool directory."""
    inserted = 0

    for page in range(1, 15):
        if inserted >= target:
            break

        url = f"https://theresanaiforthat.com/ai/?page={page}"
        html = await fetch_html(session, url)
        if not html:
            break

        soup = BeautifulSoup(html, "lxml")
        cards = soup.find_all("div", class_=re.compile(r"ai[_-]?card|tool[_-]?card|product"))

        if not cards:
            extracted = await llm_extract(
                "Extract AI tools list. Each item: name, description, url, pricing type (FREE/FREEMIUM/PAID/ENTERPRISE/UNKNOWN).",
                html[:8000],
                '[{"name":"string","description":"string","url":"string","pricing":"string"}]',
            )
            if extracted and isinstance(extracted, list):
                for item in extracted:
                    if inserted >= target:
                        break
                    name = item.get("name", "")
                    if not name:
                        continue
                    item_url = item.get("url", url)
                    if await is_seen(item_url):
                        continue
                    canonical = await resolve_and_log(name, "STARTUP", url)
                    await upsert_product({
                        "product_name":  name,
                        "startup_name":  canonical,
                        "raw_startup":   name,
                        "pricing_model": item.get("pricing", "UNKNOWN"),
                        "source_name":   "TheresAnAIForThat",
                        "source_url":    item_url,
                        "data":          {"description": item.get("description", "")[:300]},
                        "collected_at":  datetime.now(timezone.utc).isoformat(),
                    })
                    await mark_seen(item_url, "PRODUCT")
                    inserted += 1

        await asyncio.sleep(1.5)

    return inserted


async def ingest_startups_and_products(
    startup_target: int = 1000,
    product_target: int = 1000,
) -> tuple[int, int]:
    """Main entry: scrape startups and products concurrently."""
    log.info(f"[startups] Target: {startup_target} startups, {product_target} products")

    async with make_session() as session:
        startup_count, product_count = 0, 0

        # Startups: YC directory
        yc = await scrape_yc_companies(session, min(500, startup_target))
        startup_count += yc

        # Products: Product Hunt + TAAFT
        ph    = await scrape_product_hunt(session, min(700, product_target))
        taaft = await scrape_taaft(session, product_target - ph)
        product_count += ph + taaft

        log.info(f"[startups] Final: {startup_count} startups, {product_count} products")
        return startup_count, product_count
