"""
Phase II: News signal ingestion — 5 AI news sources, 24hr freshness guarantee.
Sources: VentureBeat AI, The Verge AI, MIT Tech Review, Wired AI, TechCrunch AI.

Freshness guarantee:
- Primary: published_at from meta tags / JSON-LD / time elements
- Secondary: pubdate HTTP header
- Tertiary: heuristic (first-run vs re-run delta)
- Discard if freshness cannot be verified AND no date found
"""
import asyncio
import aiohttp
import logging
import re
from datetime import datetime, timezone
from bs4 import BeautifulSoup
from typing import Optional

import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from src.utils.http_client import make_session, fetch_html
from src.utils.date_parser import extract_date_from_html, parse_date, is_within_hours
from src.db.store import upsert_news, is_seen, mark_seen
from config.settings import NEWS_FRESHNESS_HOURS

log = logging.getLogger(__name__)

NEWS_SOURCES = [
    {
        "name": "VentureBeat AI",
        "rss":  "https://venturebeat.com/category/ai/feed/",
        "url":  "https://venturebeat.com/category/ai/",
    },
    {
        "name": "The Verge AI",
        "rss":  "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
        "url":  "https://www.theverge.com/ai-artificial-intelligence",
    },
    {
        "name": "MIT Technology Review",
        "rss":  "https://www.technologyreview.com/feed/",
        "url":  "https://www.technologyreview.com/topic/artificial-intelligence/",
    },
    {
        "name": "Wired AI",
        "rss":  "https://www.wired.com/feed/tag/ai/latest/rss",
        "url":  "https://www.wired.com/tag/artificial-intelligence/",
    },
    {
        "name": "TechCrunch AI",
        "rss":  "https://techcrunch.com/category/artificial-intelligence/feed/",
        "url":  "https://techcrunch.com/category/artificial-intelligence/",
    },
]

def parse_rss_feed(xml: str, source_name: str, source_url: str) -> list[dict]:
    """Parse RSS/Atom feed XML — extract title, link, pubDate verbatim."""
    articles = []
    try:
        from xml.etree import ElementTree as ET
        root = ET.fromstring(xml)

        # Handle both RSS and Atom
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        items = root.findall(".//item") or root.findall(".//atom:entry", ns)

        for item in items:
            title = (
                (item.findtext("title") or item.findtext("atom:title", namespaces=ns) or "").strip()
            )
            link = (
                item.findtext("link") or
                (item.find("atom:link", ns) or {}).get("href", "") or ""  # type: ignore
            ).strip()
            pub_date = (
                item.findtext("pubDate") or
                item.findtext("published") or
                item.findtext("atom:published", namespaces=ns) or
                item.findtext("dc:date") or ""
            ).strip()

            if not title or not link:
                continue

            parsed_date = parse_date(pub_date) if pub_date else None

            articles.append({
                "title":       title,
                "url":         link,
                "source_name": source_name,
                "source_url":  source_url,
                "raw_date":    pub_date,
                "published_at": parsed_date,
            })
    except Exception as e:
        log.warning(f"[news] RSS parse error for {source_name}: {e}")

    return articles


async def fetch_full_text(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    """Fetch and extract main article text from URL."""
    html = await fetch_html(session, url)
    if not html:
        return None

    soup = BeautifulSoup(html, "lxml")

    # Remove nav, footer, ads, scripts
    for tag in soup(["nav", "footer", "script", "style", "aside", "header",
                     "form", "iframe", "noscript", "ads"]):
        tag.decompose()

    # Try article-specific containers first
    for selector in [
        soup.find("article"),
        soup.find("main"),
        soup.find(class_=re.compile(r"article[_-]?body|post[_-]?content|entry[_-]?content|story[_-]?body")),
    ]:
        if selector:
            text = selector.get_text(separator="\n", strip=True)
            if len(text) > 200:  # sanity check — real article has substance
                return text[:5000]  # cap for LLM context

    # Fallback: body text
    body = soup.find("body")
    if body:
        return body.get_text(separator="\n", strip=True)[:5000]

    return None


async def process_article(
    session: aiohttp.ClientSession,
    article: dict,
    source: dict,
) -> Optional[dict]:
    """
    Process a single article:
    1. Check if already seen (dedup)
    2. Verify 24hr freshness
    3. Fetch full text
    4. Extract/verify date from HTML if RSS didn't have one
    5. Final freshness check — discard if not verifiable
    """
    url = article["url"]

    if await is_seen(url):
        return None

    # Fetch article HTML
    html = await fetch_html(session, url)
    if not html:
        return None

    # Date resolution — RSS date → HTML extraction → None
    pub_date = article.get("published_at")
    freshness_verified = False

    if not pub_date:
        pub_date = extract_date_from_html(html, url)

    if pub_date:
        freshness_verified = is_within_hours(pub_date, NEWS_FRESHNESS_HOURS)
        if not freshness_verified:
            log.debug(f"[news] Article too old (>{NEWS_FRESHNESS_HOURS}h): {url}")
            await mark_seen(url, "NEWS_OLD")  # don't re-check old articles
            return None
    else:
        # No date found — discard per spec ("guaranteed 24hr freshness")
        log.debug(f"[news] No date found, discarding: {url}")
        return None

    # Extract full text
    full_text = await fetch_full_text(session, url)

    record = {
        "title":              article["title"],
        "url":                url,
        "source_name":        source["name"],
        "source_url":         source["url"],
        "published_at":       pub_date,
        "full_text":          full_text,
        "freshness_verified": freshness_verified,
        "collected_at":       datetime.now(timezone.utc).isoformat(),
    }

    await upsert_news(record)
    await mark_seen(url, "NEWS")
    return record


async def ingest_news() -> int:
    """Ingest fresh news from all 5 sources."""
    log.info("[news] Starting news ingestion")
    total = 0

    async with make_session() as session:
        for source in NEWS_SOURCES:
            log.info(f"[news] Fetching RSS: {source['name']}")

            rss_html = await fetch_html(session, source["rss"])
            if not rss_html:
                log.warning(f"[news] Could not fetch RSS for {source['name']}")
                continue

            articles = parse_rss_feed(rss_html, source["name"], source["url"])
            log.info(f"[news] {source['name']}: {len(articles)} articles in feed")

            tasks = [process_article(session, a, source) for a in articles]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            count = sum(1 for r in results if r is not None and not isinstance(r, Exception))
            total += count
            log.info(f"[news] {source['name']}: {count} fresh articles stored")

            await asyncio.sleep(2)

    log.info(f"[news] Done — {total} total fresh articles")
    return total
