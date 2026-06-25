"""
Phase I: Research Papers — arXiv + Papers with Code
Extracts 1000+ papers with GitHub stars.

Sources:
- arXiv API (official XML feed) — primary for paper metadata
- Papers with Code API — for GitHub repo links
- GitHub API — for live star counts

Zero hallucination: every field sourced directly from API responses.
"""
import asyncio
import aiohttp
import json
import logging
import re
from datetime import datetime, timezone
from typing import Optional
from xml.etree import ElementTree as ET

import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from config.settings import GITHUB_TOKEN, SCHEMA_VERSION
from src.utils.http_client import make_session, fetch_json, fetch_json_list
from src.db.store import upsert_paper, is_seen, mark_seen

log = logging.getLogger(__name__)

ARXIV_API = "https://export.arxiv.org/api/query"
PWC_API   = "https://paperswithcode.com/api/v1"
GITHUB_API = "https://api.github.com/repos"

AI_CATEGORIES = [
    "cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.NE",
    "cs.RO", "stat.ML", "eess.IV", "eess.SP",
]

NS = {"atom": "http://www.w3.org/2005/Atom",
      "arxiv": "http://arxiv.org/schemas/atom"}


def parse_arxiv_xml(xml_text: str, source_url: str) -> list[dict]:
    """Parse arXiv Atom XML — every field verbatim from the feed."""
    papers = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        log.error(f"[arxiv] XML parse error: {e}")
        return papers

    for entry in root.findall("atom:entry", NS):
        try:
            # ID — strip version suffix for stable PK
            raw_id = (entry.findtext("atom:id", "", NS) or "").strip()
            arxiv_id = re.sub(r'v\d+$', '', raw_id.split("/abs/")[-1])
            if not arxiv_id:
                continue

            title = (entry.findtext("atom:title", "", NS) or "").strip()
            title = re.sub(r'\s+', ' ', title)
            if not title:
                continue

            abstract = (entry.findtext("atom:summary", "", NS) or "").strip()
            abstract = re.sub(r'\s+', ' ', abstract)

            # Authors — verbatim list
            authors = [
                (a.findtext("atom:name", "", NS) or "").strip()
                for a in entry.findall("atom:author", NS)
                if (a.findtext("atom:name", "", NS) or "").strip()
            ]

            # Dates — exact from feed
            published = (entry.findtext("atom:published", "", NS) or "").strip()
            updated   = (entry.findtext("atom:updated",   "", NS) or "").strip()
            if not published:
                continue  # skip if no date — never fabricate

            # Categories
            categories = [
                c.get("term", "")
                for c in entry.findall("atom:category", NS)
                if c.get("term")
            ]

            # URLs — computed deterministically from arxiv_id
            abs_url = f"https://arxiv.org/abs/{arxiv_id}"
            pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"

            papers.append({
                "arxiv_id":       arxiv_id,
                "title":          title,
                "abstract":       abstract,
                "authors":        authors,
                "published_date": published,
                "updated_date":   updated,
                "paper_url":      abs_url,
                "pdf_url":        pdf_url,
                "categories":     categories,
                "source_url":     source_url,
                "github_url":     None,
                "github_stars":   None,
                "collected_at":   datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            log.warning(f"[arxiv] entry parse error: {e}")

    return papers


async def fetch_arxiv_batch(
    session: aiohttp.ClientSession,
    category: str,
    start: int,
    max_results: int = 100,
) -> tuple[list[dict], str]:
    """Fetch one batch from arXiv API. Returns (papers, source_url)."""
    params = {
        "search_query": f"cat:{category}",
        "start": str(start),
        "max_results": str(max_results),
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    }
    url = f"{ARXIV_API}?" + "&".join(f"{k}={v}" for k, v in params.items())

    html = await fetch_html_raw(session, url)
    if not html:
        return [], url

    papers = parse_arxiv_xml(html, url)
    return papers, url


async def fetch_html_raw(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    """Fetch raw HTML/XML without JSON parsing."""
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            if resp.status == 200:
                return await resp.text()
            elif resp.status == 429:
                await asyncio.sleep(10)
                return None
            return None
    except Exception as e:
        log.warning(f"[http] fetch error {url}: {e}")
        return None


async def fetch_github_stars(
    session: aiohttp.ClientSession,
    repo_url: str,
) -> Optional[int]:
    """
    Fetch live GitHub star count from GitHub API.
    Returns None if unavailable — never fabricates.
    """
    # Extract owner/repo from URL
    match = re.search(r'github\.com/([^/]+/[^/\s#?]+)', repo_url)
    if not match:
        return None

    repo_path = match.group(1).rstrip("/").replace(".git", "")
    api_url   = f"https://api.github.com/repos/{repo_path}"

    headers = {"Accept": "application/vnd.github.v3+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"

    try:
        async with session.get(
            api_url, headers=headers,
            timeout=aiohttp.ClientTimeout(total=10)
        ) as resp:
            if resp.status == 200:
                data = await resp.json()
                stars = data.get("stargazers_count")
                return int(stars) if stars is not None else None
            elif resp.status == 404:
                return None
            elif resp.status == 429:
                log.warning("[github] rate limited on stars fetch")
                await asyncio.sleep(60)
                return None
            return None
    except Exception as e:
        log.debug(f"[github] stars fetch error for {repo_url}: {e}")
        return None


async def find_github_repo_for_paper(
    session: aiohttp.ClientSession,
    arxiv_id: str,
) -> Optional[str]:
    """
    Find GitHub repo for a paper via Papers with Code API.
    Returns URL or None — never guesses.
    """
    url = f"{PWC_API}/papers/?arxiv_id={arxiv_id}"
    try:
        async with session.get(
            url, timeout=aiohttp.ClientTimeout(total=10)
        ) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
            results = data.get("results", [])
            if not results:
                return None

            paper = results[0]
            # Check repositories field
            repos = paper.get("repositories", [])
            if repos:
                # Sort by stars descending to get most popular repo
                repos_sorted = sorted(
                    [r for r in repos if r.get("url")],
                    key=lambda r: r.get("stars", 0),
                    reverse=True,
                )
                if repos_sorted:
                    return repos_sorted[0]["url"]

            # Check direct github_url field
            return paper.get("github_url") or None
    except Exception as e:
        log.debug(f"[pwc] repo lookup error for {arxiv_id}: {e}")
        return None


async def enrich_with_github(
    session: aiohttp.ClientSession,
    paper: dict,
    semaphore: asyncio.Semaphore,
) -> dict:
    """Add github_url and github_stars to a paper record."""
    async with semaphore:
        arxiv_id = paper.get("arxiv_id", "")

        # Try Papers with Code first
        github_url = await find_github_repo_for_paper(session, arxiv_id)

        if github_url:
            paper["github_url"]   = github_url
            paper["github_stars"] = await fetch_github_stars(session, github_url)
        else:
            paper["github_url"]   = None
            paper["github_stars"] = None

        await asyncio.sleep(0.1)  # polite delay
    return paper


async def ingest_arxiv_papers(target: int = 1000) -> int:
    """
    Main ingestion function. Fetches up to `target` unique papers.
    Returns count of papers inserted.
    """
    log.info(f"[arxiv] Starting ingestion — target: {target} papers")
    inserted = 0
    batch_size = 100
    github_semaphore = asyncio.Semaphore(5)  # limit concurrent GitHub calls

    async with make_session() as session:
        for category in AI_CATEGORIES:
            if inserted >= target:
                break

            start = 0
            while inserted < target:
                papers, source_url = await fetch_arxiv_batch(
                    session, category, start, batch_size
                )

                if not papers:
                    log.info(f"[arxiv] No more papers for {category} at start={start}")
                    break

                log.info(f"[arxiv] {category} start={start}: fetched {len(papers)} papers")

                # Enrich with GitHub in parallel
                enrich_tasks = [
                    enrich_with_github(session, p, github_semaphore)
                    for p in papers
                    if not await is_seen(p["paper_url"])
                ]
                enriched = await asyncio.gather(*enrich_tasks, return_exceptions=True)

                for result in enriched:
                    if isinstance(result, Exception):
                        log.warning(f"[arxiv] enrich error: {result}")
                        continue
                    if isinstance(result, dict):
                        try:
                            await upsert_paper(result)
                            await mark_seen(result["paper_url"], "RESEARCH_PAPER")
                            inserted += 1
                            if inserted % 100 == 0:
                                log.info(f"[arxiv] Progress: {inserted}/{target} papers")
                        except Exception as e:
                            log.warning(f"[arxiv] upsert error: {e}")

                start += batch_size
                await asyncio.sleep(3.1)  # arXiv rate limit: 1 req/3s

                if len(papers) < batch_size:
                    break  # exhausted this category

    log.info(f"[arxiv] Done — inserted {inserted} papers")
    return inserted
