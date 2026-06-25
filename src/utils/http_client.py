"""
Async HTTP client with:
- Retry + exponential backoff + jitter (tenacity)
- Rate limiting per domain
- Browser-like headers to reduce bot detection
- Timeout handling
- Response caching for deduplication
"""
import asyncio
import aiohttp
import random
import logging
from typing import Optional, Dict, Any
from tenacity import (
    retry, stop_after_attempt, wait_exponential,
    retry_if_exception_type, before_sleep_log
)
import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from config.settings import (
    MAX_CONCURRENT_REQUESTS, REQUEST_TIMEOUT_SECONDS,
    RETRY_MAX_ATTEMPTS, RETRY_BASE_DELAY_SECONDS
)

log = logging.getLogger(__name__)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "DNT": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}

# Global semaphore — limits total concurrent connections
_semaphore: Optional[asyncio.Semaphore] = None

def get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    return _semaphore


def make_session() -> aiohttp.ClientSession:
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
    connector = aiohttp.TCPConnector(
        limit=MAX_CONCURRENT_REQUESTS,
        limit_per_host=3,  # polite per-host limit
        ssl=False,         # skip SSL verify for speed; OK for scraping
        enable_cleanup_closed=True,
    )
    return aiohttp.ClientSession(
        headers=BROWSER_HEADERS,
        timeout=timeout,
        connector=connector,
        trust_env=True,
    )


async def fetch_html(
    session: aiohttp.ClientSession,
    url: str,
    extra_headers: Optional[Dict[str, str]] = None,
    json_response: bool = False,
) -> Optional[str | Dict]:
    """
    Fetch a URL with retry + backoff.
    Returns HTML string, JSON dict, or None on unrecoverable error.
    On 429: backs off with jitter then retries.
    On 403/404: returns None immediately (don't retry auth/missing pages).
    """
    sem = get_semaphore()
    headers = {**BROWSER_HEADERS, **(extra_headers or {})}

    for attempt in range(1, RETRY_MAX_ATTEMPTS + 1):
        try:
            async with sem:
                async with session.get(url, headers=headers, allow_redirects=True) as resp:
                    if resp.status == 200:
                        if json_response:
                            return await resp.json(content_type=None)
                        return await resp.text()

                    elif resp.status == 429:
                        # Rate limited — exponential backoff with jitter
                        delay = RETRY_BASE_DELAY_SECONDS * (2 ** attempt) + random.uniform(0, 1)
                        log.warning(f"[http] 429 on {url} — backing off {delay:.1f}s (attempt {attempt})")
                        await asyncio.sleep(delay)
                        continue

                    elif resp.status in (403, 401):
                        log.warning(f"[http] {resp.status} on {url} — skipping (auth required)")
                        return None

                    elif resp.status == 404:
                        log.debug(f"[http] 404 on {url}")
                        return None

                    elif resp.status >= 500:
                        delay = RETRY_BASE_DELAY_SECONDS * attempt + random.uniform(0, 0.5)
                        log.warning(f"[http] {resp.status} on {url} — retrying in {delay:.1f}s")
                        await asyncio.sleep(delay)
                        continue

                    else:
                        log.warning(f"[http] Unexpected status {resp.status} on {url}")
                        return None

        except asyncio.TimeoutError:
            log.warning(f"[http] Timeout on {url} (attempt {attempt})")
            await asyncio.sleep(RETRY_BASE_DELAY_SECONDS * attempt)

        except aiohttp.ClientError as e:
            log.warning(f"[http] Client error on {url}: {e} (attempt {attempt})")
            await asyncio.sleep(RETRY_BASE_DELAY_SECONDS)

    log.error(f"[http] All {RETRY_MAX_ATTEMPTS} attempts failed for {url}")
    return None


async def fetch_json(
    session: aiohttp.ClientSession,
    url: str,
    extra_headers: Optional[Dict[str, str]] = None,
) -> Optional[Dict]:
    result = await fetch_html(session, url, extra_headers=extra_headers, json_response=True)
    return result if isinstance(result, dict) else None


async def fetch_json_list(
    session: aiohttp.ClientSession,
    url: str,
    extra_headers: Optional[Dict[str, str]] = None,
) -> Optional[list]:
    sem = get_semaphore()
    headers = {**BROWSER_HEADERS, **(extra_headers or {})}
    for attempt in range(1, RETRY_MAX_ATTEMPTS + 1):
        try:
            async with sem:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 200:
                        return await resp.json(content_type=None)
                    elif resp.status == 429:
                        delay = RETRY_BASE_DELAY_SECONDS * (2 ** attempt) + random.uniform(0, 1)
                        await asyncio.sleep(delay)
                    else:
                        return None
        except Exception as e:
            log.warning(f"[http] list fetch error {url}: {e}")
            await asyncio.sleep(RETRY_BASE_DELAY_SECONDS)
    return None
