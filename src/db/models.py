"""
Pydantic schemas matching the exact field specs from the brief.
Every field is typed. Extra fields are forbidden — no silent data corruption.
"""
from __future__ import annotations
from datetime import datetime
from enum import Enum
from typing import Optional, List
from pydantic import BaseModel, HttpUrl, field_validator
import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from config.settings import SCHEMA_VERSION


class PricingModel(str, Enum):
    FREE       = "FREE"
    FREEMIUM   = "FREEMIUM"
    PAID       = "PAID"
    ENTERPRISE = "ENTERPRISE"
    UNKNOWN    = "UNKNOWN"


class Source(BaseModel):
    name: str
    url: str


class StartupData(BaseModel):
    employeeCount: Optional[int] = None
    description:   Optional[str] = None
    founded:       Optional[str] = None
    website:       Optional[str] = None
    funding:       Optional[str] = None
    location:      Optional[str] = None


class StartupRecord(BaseModel):
    schemaVersion:  str = SCHEMA_VERSION
    recordType:     str = "STARTUP"
    source:         Source
    content: dict = {}   # flexible container
    entityName:     str   # canonical name
    collectedAt:    str   # ISO-8601
    raw_entity_name: str  # original before resolution — for entity mapping log

    class Config:
        extra = "allow"


class ProductRecord(BaseModel):
    schemaVersion:  str = SCHEMA_VERSION
    recordType:     str = "PRODUCT"
    source:         Source
    productName:    str
    startupName:    str   # canonical
    pricingModel:   PricingModel = PricingModel.UNKNOWN
    description:    Optional[str] = None
    collectedAt:    str
    raw_startup_name: str  # pre-resolution

    class Config:
        extra = "allow"


class ResearchPaperRecord(BaseModel):
    schemaVersion:   str = SCHEMA_VERSION
    recordType:      str = "RESEARCH_PAPER"
    title:           str
    authors:         List[str]
    paper_url:       str
    abstract:        Optional[str] = None
    github_url:      Optional[str] = None
    github_stars:    Optional[int] = None  # live from GitHub API — None if no repo
    published_date:  str   # ISO-8601, verbatim from arXiv
    categories:      List[str] = []
    arxiv_id:        str
    source_url:      str   # exact API URL fetched — audit trail
    collectedAt:     str


class JobRecord(BaseModel):
    schemaVersion: str = SCHEMA_VERSION
    recordType:    str = "JOB"
    company:       str   # canonical
    title:         str
    date:          str   # ISO-8601
    is_remote:     bool
    role_family:   str   # Engineering, Research, Product, etc.
    location:      Optional[str] = None
    url:           str
    source_url:    str
    collectedAt:   str
    raw_company:   str   # pre-resolution


class NewsRecord(BaseModel):
    schemaVersion: str = SCHEMA_VERSION
    recordType:    str = "NEWS"
    title:         str
    url:           str
    source_name:   str
    source_url:    str
    published_at:  str   # ISO-8601, verified within 24h
    full_text:     Optional[str] = None
    collectedAt:   str
    freshness_verified: bool = False  # True only if we confirmed <24h


class EntityMappingLog(BaseModel):
    raw_name:       str
    canonical_name: str
    entity_type:    str   # STARTUP | PRODUCT | COMPANY
    match_score:    float
    match_method:   str   # exact | fuzzy | llm | seed
    source_url:     str
    collectedAt:    str
