"""
Google Sheets exporter — 6-tab output matching exact brief spec.
Tabs: Startups | Products | Research Papers | Jobs | News | Entity Mapping Log

Setup flow documented here for users without credentials.
Uses OAuth2 (user-interactive first run, then token cached).
"""
import json
import logging
import asyncio
import os
from datetime import datetime, timezone
from typing import List, Any

import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from config.settings import (
    GOOGLE_SHEETS_CREDENTIALS_FILE,
    GOOGLE_SHEETS_TOKEN_FILE,
    GOOGLE_SHEETS_ID,
    SCHEMA_VERSION,
)
from src.db.store import get_all, get_counts

log = logging.getLogger(__name__)

# ── Google Sheets auth ────────────────────────────────────────────────────────
def get_sheets_service():
    """Get authenticated Google Sheets service. Handles OAuth2 flow."""
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = None

    if os.path.exists(GOOGLE_SHEETS_TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(GOOGLE_SHEETS_TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(GOOGLE_SHEETS_CREDENTIALS_FILE):
                raise FileNotFoundError(
                    f"Google credentials not found at {GOOGLE_SHEETS_CREDENTIALS_FILE}\n"
                    "See README.md for Google Sheets setup instructions."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                GOOGLE_SHEETS_CREDENTIALS_FILE, SCOPES
            )
            creds = flow.run_local_server(port=0)

        with open(GOOGLE_SHEETS_TOKEN_FILE, "w") as token:
            token.write(creds.to_json())

    return build("sheets", "v4", credentials=creds)


def create_spreadsheet(service, title: str) -> str:
    """Create a new Google Spreadsheet and return its ID."""
    spreadsheet = {
        "properties": {"title": title},
        "sheets": [
            {"properties": {"title": tab}}
            for tab in [
                "Startups", "Products", "Research Papers",
                "Jobs", "News", "Entity Mapping Log"
            ]
        ],
    }
    result = service.spreadsheets().create(
        body=spreadsheet,
        fields="spreadsheetId,spreadsheetUrl"
    ).execute()

    sheet_id  = result["spreadsheetId"]
    sheet_url = result["spreadsheetUrl"]
    log.info(f"[sheets] Created spreadsheet: {sheet_url}")
    return sheet_id


def write_tab(service, sheet_id: str, tab_name: str, rows: List[List[Any]]) -> None:
    """Write rows to a tab. Clears existing content first."""
    if not rows:
        log.warning(f"[sheets] No data to write for tab: {tab_name}")
        return

    # Clear existing data
    service.spreadsheets().values().clear(
        spreadsheetId=sheet_id,
        range=f"'{tab_name}'!A1:ZZ",
    ).execute()

    # Write new data
    service.spreadsheets().values().update(
        spreadsheetId=sheet_id,
        range=f"'{tab_name}'!A1",
        valueInputOption="RAW",
        body={"values": rows},
    ).execute()

    log.info(f"[sheets] Wrote {len(rows)-1} rows to tab '{tab_name}'")


def format_headers(service, sheet_id: str, sheet_gid: int) -> None:
    """Bold and freeze header row."""
    requests = [
        {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_gid,
                    "startRowIndex": 0,
                    "endRowIndex": 1,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": {"red": 0.2, "green": 0.2, "blue": 0.6},
                        "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1},
                                       "bold": True},
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat)",
            }
        },
        {
            "updateSheetProperties": {
                "properties": {"sheetId": sheet_gid, "gridProperties": {"frozenRowCount": 1}},
                "fields": "gridProperties.frozenRowCount",
            }
        },
    ]
    service.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id,
        body={"requests": requests}
    ).execute()


# ── Data formatters ───────────────────────────────────────────────────────────
def format_startups(rows: list) -> List[List[Any]]:
    headers = [
        "schemaVersion", "recordType", "source.name", "source.url",
        "content.entityName", "content.employeeCount", "content.description",
        "content.website", "content.location", "content.batch", "collectedAt",
    ]
    data = [headers]
    for r in rows:
        d = r.get("data", {})
        if isinstance(d, str):
            try: d = json.loads(d)
            except: d = {}
        data.append([
            SCHEMA_VERSION, "STARTUP",
            r.get("source_name", ""), r.get("source_url", ""),
            r.get("entity_name", ""),
            d.get("employeeCount") or "",
            (d.get("description") or "")[:500],
            d.get("website") or "",
            d.get("location") or "",
            d.get("batch") or "",
            r.get("collected_at", ""),
        ])
    return data


def format_products(rows: list) -> List[List[Any]]:
    headers = [
        "schemaVersion", "recordType", "source.name", "source.url",
        "content.productName", "content.startupName", "content.pricingModel",
        "content.description", "collectedAt",
    ]
    data = [headers]
    for r in rows:
        d = r.get("data", {})
        if isinstance(d, str):
            try: d = json.loads(d)
            except: d = {}
        data.append([
            SCHEMA_VERSION, "PRODUCT",
            r.get("source_name", ""), r.get("source_url", ""),
            r.get("product_name", ""), r.get("startup_name", ""),
            r.get("pricing_model", "UNKNOWN"),
            (d.get("tagline") or d.get("description") or "")[:300],
            r.get("collected_at", ""),
        ])
    return data


def format_papers(rows: list) -> List[List[Any]]:
    headers = [
        "schemaVersion", "recordType",
        "content.title", "content.authors", "content.paper_url",
        "content.github_url", "content.github_stars", "content.published_date",
        "content.categories", "source_url", "collectedAt",
    ]
    data = [headers]
    for r in rows:
        authors = r.get("authors", "[]")
        if isinstance(authors, str):
            try: authors = json.loads(authors)
            except: authors = []
        cats = r.get("categories", "[]")
        if isinstance(cats, str):
            try: cats = json.loads(cats)
            except: cats = []
        data.append([
            SCHEMA_VERSION, "RESEARCH_PAPER",
            r.get("title", ""),
            ", ".join(authors) if isinstance(authors, list) else authors,
            r.get("paper_url", ""),
            r.get("github_url") or "",
            r.get("github_stars") if r.get("github_stars") is not None else "",
            r.get("published_date", ""),
            ", ".join(cats) if isinstance(cats, list) else cats,
            r.get("source_url", ""),
            r.get("collected_at", ""),
        ])
    return data


def format_jobs(rows: list) -> List[List[Any]]:
    headers = [
        "schemaVersion", "recordType",
        "content.company", "content.title", "content.date",
        "content.is_remote", "content.role_family", "content.location",
        "content.url", "source_url", "collectedAt",
    ]
    data = [headers]
    for r in rows:
        data.append([
            SCHEMA_VERSION, "JOB",
            r.get("company", ""), r.get("title", ""),
            r.get("date", ""), str(bool(r.get("is_remote", False))),
            r.get("role_family", ""), r.get("location") or "",
            r.get("url", ""), r.get("source_url", ""),
            r.get("collected_at", ""),
        ])
    return data


def format_news(rows: list) -> List[List[Any]]:
    headers = [
        "schemaVersion", "recordType",
        "content.title", "content.url", "content.source_name",
        "content.published_at", "content.freshness_verified",
        "content.full_text_preview", "source_url", "collectedAt",
    ]
    data = [headers]
    for r in rows:
        full_text = r.get("full_text") or ""
        data.append([
            SCHEMA_VERSION, "NEWS",
            r.get("title", ""), r.get("url", ""),
            r.get("source_name", ""), r.get("published_at", ""),
            str(bool(r.get("freshness_verified", False))),
            full_text[:300] + "..." if len(full_text) > 300 else full_text,
            r.get("source_url", ""),
            r.get("collected_at", ""),
        ])
    return data


def format_entity_mapping(rows: list) -> List[List[Any]]:
    headers = [
        "raw_name", "canonical_name", "entity_type",
        "match_score", "match_method", "source_url", "collectedAt",
    ]
    data = [headers]
    for r in rows:
        data.append([
            r.get("raw_name", ""), r.get("canonical_name", ""),
            r.get("entity_type", ""),
            f"{r.get('match_score', 0):.1f}",
            r.get("match_method", ""),
            r.get("source_url", ""),
            r.get("collected_at", ""),
        ])
    return data


# ── Main export function ──────────────────────────────────────────────────────
async def export_to_sheets(sheet_id: str = "") -> str:
    """
    Export all data from SQLite to Google Sheets.
    Returns the sheet URL.
    Creates a new sheet if sheet_id not provided.
    """
    log.info("[sheets] Starting export to Google Sheets")

    loop = asyncio.get_event_loop()

    # Get service in executor (sync SDK)
    service = await loop.run_in_executor(None, get_sheets_service)

    # Create sheet if needed
    if not sheet_id:
        title = f"GraphOne Intelligence Pipeline — {datetime.now().strftime('%Y-%m-%d')}"
        sheet_id = await loop.run_in_executor(None, create_spreadsheet, service, title)
        log.info(f"[sheets] New spreadsheet ID: {sheet_id}")
        log.info(f"IMPORTANT: Add GOOGLE_SHEETS_ID={sheet_id} to your .env file")

    # Fetch all data
    counts = await get_counts()
    log.info(f"[sheets] Exporting: {counts}")

    startups = await get_all("startups")
    products = await get_all("products")
    papers   = await get_all("research_papers")
    jobs     = await get_all("jobs")
    news     = await get_all("news")
    mapping  = await get_all("entity_mapping_log")

    # Write each tab
    tabs = [
        ("Startups",          format_startups(startups)),
        ("Products",          format_products(products)),
        ("Research Papers",   format_papers(papers)),
        ("Jobs",              format_jobs(jobs)),
        ("News",              format_news(news)),
        ("Entity Mapping Log",format_entity_mapping(mapping)),
    ]

    for tab_name, rows in tabs:
        await loop.run_in_executor(None, write_tab, service, sheet_id, tab_name, rows)
        await asyncio.sleep(0.5)  # brief pause between writes

    sheet_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}"
    log.info(f"[sheets] Export complete: {sheet_url}")
    return sheet_url
