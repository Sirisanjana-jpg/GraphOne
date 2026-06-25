"""
Phase IV: Deterministic Entity Resolution
Canonicalizes startup/company/product names.
"OpenAI", "OpenAI, Inc.", "Open AI" → "OpenAI"

Methods (in order):
1. Exact match against seed list
2. Normalized exact match (lowercase, strip punctuation)
3. Fuzzy match via rapidfuzz (threshold 85)
4. No match → return original (never invent a canonical name)

Every resolution is logged to entity_mapping_log.
"""
from __future__ import annotations
import re
import logging
from typing import Optional
from datetime import datetime, timezone
from rapidfuzz import fuzz, process
from src.db.store import upsert_entity_mapping

log = logging.getLogger(__name__)

# ── Seed list of 50 known canonical AI startups ───────────────────────────────
CANONICAL_STARTUPS: list[str] = [
    "OpenAI", "Anthropic", "Google DeepMind", "Meta AI", "Mistral AI",
    "xAI", "Cohere", "AI21 Labs", "Stability AI", "Hugging Face",
    "Scale AI", "Inflection AI", "Character AI", "Perplexity AI", "Runway",
    "Midjourney", "ElevenLabs", "Qdrant", "Pinecone", "Weaviate",
    "LangChain", "Weights & Biases", "Roboflow", "Lightning AI", "Modal",
    "Replicate", "Together AI", "Anyscale", "BentoML", "Guardrails AI",
    "Cursor", "Codeium", "Tabnine", "GitHub Copilot", "Amazon AWS",
    "Microsoft Azure", "Google Cloud", "Databricks", "Snowflake", "dbt Labs",
    "Gretel AI", "Snorkel AI", "Labelbox", "Aquant", "Landing AI",
    "Deepgram", "AssemblyAI", "Resemble AI", "Suno AI", "Pika Labs",
]

# Normalized lookup: lowercase + no punctuation → canonical
def _normalize(name: str) -> str:
    return re.sub(r'[^\w\s]', '', name.lower()).strip()

_NORM_INDEX: dict[str, str] = {_normalize(c): c for c in CANONICAL_STARTUPS}


def resolve_entity(
    raw_name: str,
    entity_type: str = "STARTUP",
    source_url: str = "",
    threshold: int = 85,
) -> tuple[str, float, str]:
    """
    Resolve raw_name to canonical form.
    Returns: (canonical_name, confidence_score, method)

    Method values: 'exact' | 'normalized' | 'fuzzy' | 'unresolved'
    'unresolved' means we return raw_name as-is — no invention.
    """
    if not raw_name or not raw_name.strip():
        return raw_name, 0.0, "empty"

    clean = raw_name.strip()

    # 1. Exact match
    if clean in CANONICAL_STARTUPS:
        return clean, 100.0, "exact"

    # 2. Normalized exact match
    norm = _normalize(clean)
    if norm in _NORM_INDEX:
        return _NORM_INDEX[norm], 99.0, "normalized"

    # 3. Fuzzy match — partial_ratio handles "OpenAI, Inc." → "OpenAI",
    # token_sort_ratio handles reordered words.
    from rapidfuzz import fuzz as _fuzz
    for scorer in [_fuzz.partial_ratio, _fuzz.token_sort_ratio]:
        match_result = process.extractOne(
            clean,
            CANONICAL_STARTUPS,
            scorer=scorer,
            score_cutoff=threshold,
        )
        if match_result:
            canonical, score, _ = match_result
            return canonical, float(score), "fuzzy"

    # 4. No match — return original, never invent
    return clean, 0.0, "unresolved"


async def resolve_and_log(
    raw_name: str,
    entity_type: str = "STARTUP",
    source_url: str = "",
) -> str:
    """Resolve entity name and log the mapping. Returns canonical name."""
    canonical, score, method = resolve_entity(raw_name, entity_type, source_url)

    await upsert_entity_mapping({
        "raw_name":       raw_name,
        "canonical_name": canonical,
        "entity_type":    entity_type,
        "match_score":    score,
        "match_method":   method,
        "source_url":     source_url,
        "collected_at":   datetime.now(timezone.utc).isoformat(),
    })

    if method != "unresolved":
        log.debug(f"[resolver] '{raw_name}' → '{canonical}' ({method}, {score:.0f})")

    return canonical


def classify_role_family(title: str) -> str:
    """
    Classify job title into role family.
    Deterministic rule-based — no LLM, no guessing.
    """
    t = title.lower()

    if any(k in t for k in ["engineer", "developer", "swe", "software", "backend", "frontend",
                              "fullstack", "devops", "sre", "infrastructure", "platform"]):
        return "Engineering"

    if any(k in t for k in ["research", "scientist", "phd", "postdoc", "ai researcher"]):
        return "Research"

    if any(k in t for k in ["product manager", "pm ", "product lead", "product owner"]):
        return "Product"

    if any(k in t for k in ["data analyst", "data scientist", "analytics", "bi ", "business intel"]):
        return "Data"

    if any(k in t for k in ["design", "ux", "ui ", "creative", "visual"]):
        return "Design"

    if any(k in t for k in ["sales", "account exec", "business dev", "bd ", "revenue"]):
        return "Sales"

    if any(k in t for k in ["marketing", "growth", "content", "seo", "brand"]):
        return "Marketing"

    if any(k in t for k in ["ops", "operations", "chief of staff", "program manager"]):
        return "Operations"

    if any(k in t for k in ["legal", "counsel", "compliance", "privacy"]):
        return "Legal"

    if any(k in t for k in ["finance", "accounting", "cfo", "controller"]):
        return "Finance"

    return "Other"


def detect_remote(text: str) -> bool:
    """Detect if a job is remote from text. Returns False if unclear (safe default)."""
    t = text.lower()
    remote_signals = ["remote", "work from home", "wfh", "anywhere", "distributed", "virtual"]
    return any(s in t for s in remote_signals)
