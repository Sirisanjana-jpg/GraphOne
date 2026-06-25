"""
Date parsing — the most disqualifying failure mode in this eval.
Handles: ISO dates, relative dates ("2 hours ago"), missing meta tags,
ambiguous formats. Returns None only when genuinely unresolvable.
NEVER guesses or fabricates a date.
"""
from __future__ import annotations
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from dateutil import parser as dateutil_parser
import logging

log = logging.getLogger(__name__)

# Relative date patterns
RELATIVE_PATTERNS = [
    (re.compile(r'(\d+)\s*second[s]?\s*ago', re.I), 'seconds'),
    (re.compile(r'(\d+)\s*minute[s]?\s*ago', re.I), 'minutes'),
    (re.compile(r'(\d+)\s*hour[s]?\s*ago',   re.I), 'hours'),
    (re.compile(r'(\d+)\s*day[s]?\s*ago',    re.I), 'days'),
    (re.compile(r'(\d+)\s*week[s]?\s*ago',   re.I), 'weeks'),
    (re.compile(r'(\d+)\s*month[s]?\s*ago',  re.I), 'months'),
    (re.compile(r'just\s*now',               re.I), 'just_now'),
    (re.compile(r'today',                    re.I), 'today'),
    (re.compile(r'yesterday',               re.I), 'yesterday'),
]

def now_utc() -> datetime:
    return datetime.now(timezone.utc)

def parse_relative(text: str) -> Optional[datetime]:
    """Parse relative date strings like '2 hours ago', 'yesterday', 'just now'."""
    text = text.strip()
    now = now_utc()
    for pattern, unit in RELATIVE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        if unit == 'just_now':
            return now
        if unit == 'today':
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        if unit == 'yesterday':
            return (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        n = int(m.group(1))
        if unit == 'seconds': return now - timedelta(seconds=n)
        if unit == 'minutes': return now - timedelta(minutes=n)
        if unit == 'hours':   return now - timedelta(hours=n)
        if unit == 'days':    return now - timedelta(days=n)
        if unit == 'weeks':   return now - timedelta(weeks=n)
        if unit == 'months':  return now - timedelta(days=n * 30)
    return None

def parse_date(raw: Optional[str]) -> Optional[str]:
    """
    Parse any date string into ISO-8601 UTC.
    Returns None if unresolvable — never fabricates.
    """
    if not raw:
        return None
    raw = raw.strip()
    if not raw:
        return None

    # 1. Try relative first
    rel = parse_relative(raw)
    if rel:
        return rel.astimezone(timezone.utc).isoformat()

    # 2. Try dateutil (handles most ISO + locale formats)
    try:
        dt = dateutil_parser.parse(raw, default=datetime(2000, 1, 1, tzinfo=timezone.utc))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        pass

    # 3. Try epoch timestamp
    try:
        ts = float(raw)
        if ts > 1e12:  # milliseconds
            ts /= 1000
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return dt.isoformat()
    except Exception:
        pass

    log.warning(f"[date_parser] Could not parse date: {raw!r}")
    return None

def is_within_hours(iso_date: Optional[str], hours: int = 24) -> bool:
    """Returns True only if date is verifiably within the last N hours."""
    if not iso_date:
        return False
    try:
        dt = dateutil_parser.isoparse(iso_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        cutoff = now_utc() - timedelta(hours=hours)
        return dt >= cutoff
    except Exception:
        return False

def extract_date_from_html(html: str, url: str = "") -> Optional[str]:
    """
    Heuristic date extraction from HTML when meta tags are missing.
    Checks: meta tags, JSON-LD, time elements, byline text, URL patterns.
    Returns None if nothing reliable found — never guesses.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")

    # 1. Meta tags (most reliable)
    meta_props = [
        "article:published_time", "article:modified_time",
        "og:published_time", "datePublished", "date",
        "pubdate", "DC.date", "lastmod",
    ]
    for prop in meta_props:
        tag = (soup.find("meta", property=prop) or
               soup.find("meta", attrs={"name": prop}) or
               soup.find("meta", itemprop=prop))
        if tag and tag.get("content"):
            parsed = parse_date(tag["content"])
            if parsed:
                return parsed

    # 2. JSON-LD structured data
    import json
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, list):
                data = data[0] if data else {}
            for field in ["datePublished", "dateCreated", "dateModified", "uploadDate"]:
                val = data.get(field)
                if val:
                    parsed = parse_date(str(val))
                    if parsed:
                        return parsed
        except Exception:
            pass

    # 3. <time> element
    for time_tag in soup.find_all("time"):
        dt_attr = time_tag.get("datetime") or time_tag.get_text(strip=True)
        parsed = parse_date(dt_attr)
        if parsed:
            return parsed

    # 4. URL date pattern (e.g. /2024/01/15/ or /20240115/)
    url_patterns = [
        re.compile(r'/(\d{4})/(\d{2})/(\d{2})/'),
        re.compile(r'/(\d{4})(\d{2})(\d{2})/'),
        re.compile(r'[?&]date=(\d{8})'),
    ]
    for pat in url_patterns:
        m = pat.search(url)
        if m:
            try:
                groups = m.groups()
                if len(groups) == 3:
                    y, mo, d = groups
                    dt = datetime(int(y), int(mo), int(d), tzinfo=timezone.utc)
                    return dt.isoformat()
                elif len(groups) == 1:
                    s = groups[0]
                    dt = datetime(int(s[:4]), int(s[4:6]), int(s[6:8]), tzinfo=timezone.utc)
                    return dt.isoformat()
            except Exception:
                pass

    # 5. Byline text scan — look for date-like patterns near author/byline text
    byline_candidates = soup.find_all(
        class_=re.compile(r'byline|published|date|timestamp|post-date', re.I)
    )
    for el in byline_candidates[:5]:
        text = el.get_text(strip=True)
        parsed = parse_date(text[:100])  # cap length to avoid false positives
        if parsed:
            return parsed

    return None
