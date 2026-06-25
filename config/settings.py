"""
Central configuration. All secrets come from environment variables.
Never hardcode keys — the evaluator will run this against their own sources.
"""
import os
from dotenv import load_dotenv

load_dotenv()

# ── LLM providers (free tier) ─────────────────────────────────────────────────
GEMINI_API_KEY   = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY     = os.getenv("GROQ_API_KEY", "")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")

# LLM fallback chain: primary → fallback → tier-3
LLM_CHAIN = [
    {"provider": "gemini",   "model": "gemini-1.5-flash",        "rpm": 15,  "tpm": 1_000_000},
    {"provider": "groq",     "model": "llama3-70b-8192",         "rpm": 30,  "tpm": 6_000},
    {"provider": "deepseek", "model": "deepseek-chat",           "rpm": 60,  "tpm": 100_000},
]

# ── Google Sheets ─────────────────────────────────────────────────────────────
GOOGLE_SHEETS_CREDENTIALS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "config/google_credentials.json")
GOOGLE_SHEETS_TOKEN_FILE       = os.getenv("GOOGLE_TOKEN_FILE", "config/token.json")
GOOGLE_SHEETS_ID               = os.getenv("GOOGLE_SHEETS_ID", "")  # set after sheet is created

# ── Database ──────────────────────────────────────────────────────────────────
DB_PATH = os.getenv("DB_PATH", "data/graphone.db")

# ── Scraping ──────────────────────────────────────────────────────────────────
MAX_CONCURRENT_REQUESTS  = int(os.getenv("MAX_CONCURRENT", "10"))
REQUEST_TIMEOUT_SECONDS  = int(os.getenv("REQUEST_TIMEOUT", "30"))
RETRY_MAX_ATTEMPTS       = int(os.getenv("RETRY_MAX", "3"))
RETRY_BASE_DELAY_SECONDS = float(os.getenv("RETRY_BASE_DELAY", "2.0"))

# GitHub token for higher rate limits on stars fetch (optional but recommended)
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")

# ── Freshness ─────────────────────────────────────────────────────────────────
NEWS_FRESHNESS_HOURS = int(os.getenv("NEWS_FRESHNESS_HOURS", "24"))
JOBS_FRESHNESS_HOURS = int(os.getenv("JOBS_FRESHNESS_HOURS", "24"))

# ── Schema version ────────────────────────────────────────────────────────────
SCHEMA_VERSION = "1.0"
