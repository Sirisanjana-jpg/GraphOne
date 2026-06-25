"""
GraphOne Intelligence Pipeline — Main Orchestrator
Runs all phases in sequence with concurrency control.
Usage:
  python main.py                    # full pipeline
  python main.py --phase papers     # only research papers
  python main.py --phase news       # only news
  python main.py --phase jobs       # only jobs
  python main.py --phase startups   # only startups+products
  python main.py --export           # export to Google Sheets only
  python main.py --stats            # show DB counts
"""
import asyncio
import argparse
import logging
import sys
import os
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.db.store import init_db, get_counts
from src.scrapers.arxiv_scraper import ingest_arxiv_papers
from src.scrapers.startup_scraper import ingest_startups_and_products
from src.scrapers.news_scraper import ingest_news
from src.scrapers.jobs_scraper import ingest_jobs
from config.settings import GOOGLE_SHEETS_ID

# ── Logging setup ─────────────────────────────────────────────────────────────
os.makedirs("logs", exist_ok=True)
log_filename = f"logs/pipeline_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_filename),
    ],
)
log = logging.getLogger("orchestrator")


async def run_full_pipeline(args) -> None:
    """Run all pipeline phases in order."""
    start_time = datetime.now(timezone.utc)
    log.info("=" * 60)
    log.info("GraphOne Intelligence Pipeline — Starting")
    log.info(f"Time: {start_time.isoformat()}")
    log.info("=" * 60)

    # Init DB
    await init_db()
    log.info("[db] Database initialized")

    results = {}

    phase = getattr(args, "phase", None)

    # ── Phase I: Bulk data acquisition ───────────────────────────────────────
    if not phase or phase == "papers":
        log.info("\n[Phase I] Research Papers — arXiv + GitHub stars")
        try:
            paper_count = await ingest_arxiv_papers(target=1000)
            results["papers"] = paper_count
            log.info(f"[Phase I] Done: {paper_count} papers")
        except Exception as e:
            log.error(f"[Phase I] Papers failed: {e}")
            results["papers"] = 0

    if not phase or phase == "startups":
        log.info("\n[Phase I] Startups + Products")
        try:
            s, p = await ingest_startups_and_products(
                startup_target=1000,
                product_target=1000,
            )
            results["startups"] = s
            results["products"] = p
            log.info(f"[Phase I] Done: {s} startups, {p} products")
        except Exception as e:
            log.error(f"[Phase I] Startups/Products failed: {e}")
            results["startups"] = 0
            results["products"] = 0

    # ── Phase II: Signal ingestion ────────────────────────────────────────────
    if not phase or phase == "news":
        log.info("\n[Phase II] News — 24hr freshness")
        try:
            news_count = await ingest_news()
            results["news"] = news_count
            log.info(f"[Phase II] Done: {news_count} fresh articles")
        except Exception as e:
            log.error(f"[Phase II] News failed: {e}")
            results["news"] = 0

    if not phase or phase == "jobs":
        log.info("\n[Phase II] Jobs — 24hr freshness")
        try:
            job_count = await ingest_jobs()
            results["jobs"] = job_count
            log.info(f"[Phase II] Done: {job_count} fresh jobs")
        except Exception as e:
            log.error(f"[Phase II] Jobs failed: {e}")
            results["jobs"] = 0

    # ── Final counts ──────────────────────────────────────────────────────────
    counts = await get_counts()
    elapsed = (datetime.now(timezone.utc) - start_time).total_seconds()

    log.info("\n" + "=" * 60)
    log.info("Pipeline Complete")
    log.info(f"Elapsed: {elapsed:.0f}s")
    log.info(f"DB Counts:")
    for table, count in counts.items():
        log.info(f"  {table}: {count}")
    log.info("=" * 60)

    # ── Export to Google Sheets ───────────────────────────────────────────────
    if getattr(args, "export", False) or (not phase):
        log.info("\n[Export] Google Sheets")
        try:
            from src.sheets.exporter import export_to_sheets
            sheet_url = await export_to_sheets(GOOGLE_SHEETS_ID)
            log.info(f"[Export] Sheet URL: {sheet_url}")
            print(f"\n✓ Google Sheet: {sheet_url}")
        except FileNotFoundError as e:
            log.error(f"[Export] {e}")
            log.info("[Export] Skipping — run 'python setup_sheets.py' first")
        except Exception as e:
            log.error(f"[Export] Failed: {e}")


async def show_stats() -> None:
    """Print current DB statistics."""
    await init_db()
    counts = await get_counts()
    print("\n── Database Statistics ──────────────────────")
    for table, count in counts.items():
        bar = "█" * min(count // 10, 50)
        print(f"  {table:<25} {count:>6}  {bar}")
    print("─────────────────────────────────────────────\n")


async def export_only() -> None:
    """Export existing DB data to Google Sheets."""
    await init_db()
    from src.sheets.exporter import export_to_sheets
    url = await export_to_sheets(GOOGLE_SHEETS_ID)
    print(f"\n✓ Exported to: {url}")


def main():
    parser = argparse.ArgumentParser(
        description="GraphOne Intelligence Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                     Run full pipeline + export to Sheets
  python main.py --phase papers      Only ingest research papers
  python main.py --phase news        Only ingest news (24hr fresh)
  python main.py --phase jobs        Only ingest jobs (24hr fresh)
  python main.py --phase startups    Only ingest startups + products
  python main.py --export            Export existing data to Sheets
  python main.py --stats             Show current DB counts
        """,
    )
    parser.add_argument("--phase", choices=["papers", "news", "jobs", "startups"],
                        help="Run only a specific phase")
    parser.add_argument("--export", action="store_true",
                        help="Export to Google Sheets only (no scraping)")
    parser.add_argument("--stats", action="store_true",
                        help="Show database statistics and exit")
    args = parser.parse_args()

    if args.stats:
        asyncio.run(show_stats())
    elif args.export:
        asyncio.run(export_only())
    else:
        asyncio.run(run_full_pipeline(args))


if __name__ == "__main__":
    main()
