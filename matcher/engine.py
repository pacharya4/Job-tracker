"""
Entity matching engine for job applications.
Matches incoming emails to existing applications using a 3-tier hierarchy:
  Tier 1: Gmail thread_id (exact match, confidence 1.0)
  Tier 2: Job ID / Requisition number (normalized exact match, confidence 0.95)
  Tier 3: Normalized Company + Role (exact/fuzzy match with ambiguity detection)

Handles edge cases:
- Multiple applications to the same company for different roles
- Generic ATS senders (Lever, Greenhouse, Workday) where company is only in body
- Vague rejections / follow-ups without explicit role title
- Low confidence or ambiguous matches routed to needs_review queue
"""

import re
from dataclasses import dataclass
from typing import Optional
import sqlite3

from config import settings
from extractor.schemas import EmailExtraction


@dataclass
class MatchResult:
    """Result of attempting to match an email extraction to an application."""
    matched: bool
    application_id: Optional[int] = None
    application: Optional[dict] = None
    strategy: str = "none"  # "thread_id" | "job_id" | "company_role_exact" | "company_role_fuzzy" | "none"
    is_ambiguous: bool = False
    confidence: float = 0.0
    reason: str = ""


# Common legal/corporate suffixes to strip when normalizing company names
COMPANY_SUFFIXES = [
    r"\binc\.?\b",
    r"\bllc\.?\b",
    r"\bcorp\.?\b",
    r"\bcorporation\b",
    r"\bco\.?\b",
    r"\bltd\.?\b",
    r"\btechnologies\b",
    r"\btechnology\b",
    r"\bsolutions\b",
    r"\benterprises\b",
    r"\bindustries\b",
    r"\bgroup\b",
    r"\bholdings\b",
]

# Standard abbreviations in tech job roles
ROLE_SYNONYMS = {
    "swe": "software engineer",
    "sde": "software engineer",
    "software development engineer": "software engineer",
    "software dev engineer": "software engineer",
    "developer": "engineer",
    "frontend": "front end",
    "backend": "back end",
    "fullstack": "full stack",
    "da": "data analyst",
    "ds": "data scientist",
    "de": "data engineer",
}

# Role levels and noise words to clean for base comparison
ROLE_NOISE_TOKENS = {
    "i", "ii", "iii", "iv", "sr", "senior", "jr", "junior",
    "entry", "level", "new", "grad", "graduate", "university",
    "intern", "internship", "associate", "lead", "staff", "principal",
    "2024", "2025", "2026", "hiring", "remote", "hybrid", "onsite"
}


def normalize_company(company: Optional[str]) -> str:
    """
    Normalize company name for comparison:
    - Lowercase & strip
    - Remove punctuation
    - Remove corporate suffixes (Inc, LLC, Corp, Industries, etc.)
    """
    if not company:
        return ""
    name = company.lower().strip()
    # Strip punctuation except alphanumeric and space
    name = re.sub(r"[^\w\s]", " ", name)
    for suffix_pat in COMPANY_SUFFIXES:
        name = re.sub(suffix_pat, "", name, flags=re.IGNORECASE)
    # Collapse multiple spaces
    name = re.sub(r"\s+", " ", name).strip()
    return name


def normalize_job_id(job_id: Optional[str]) -> str:
    """Normalize requisition/job ID: strip '#', 'req', 'job id', spaces, hyphens."""
    if not job_id:
        return ""
    cleaned = job_id.upper().strip()
    cleaned = re.sub(r"^(JOB\s*ID|REQ|JOB|REQUISITION|ID|NO|#)[\s:#-]*", "", cleaned)
    cleaned = re.sub(r"[\s_#:-]", "", cleaned)
    return cleaned


def tokenize_role(role: Optional[str]) -> set[str]:
    """Tokenize and standardize a job role for similarity comparison."""
    if not role:
        return set()
    cleaned = role.lower().strip()
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    
    # Expand synonyms
    for phrase, replacement in ROLE_SYNONYMS.items():
        cleaned = re.sub(rf"\b{re.escape(phrase)}\b", replacement, cleaned)
    
    tokens = set(cleaned.split())
    # Exclude single character tokens except 'c' or 'r'
    tokens = {t for t in tokens if len(t) > 1 or t in {"c", "r"}}
    return tokens


def role_similarity(role1: Optional[str], role2: Optional[str]) -> float:
    """
    Calculate similarity between two role titles based on token overlap.
    Returns score between 0.0 and 1.0.
    """
    if not role1 or not role2:
        return 0.0
    
    r1_norm = role1.strip().lower()
    r2_norm = role2.strip().lower()
    if r1_norm == r2_norm:
        return 1.0

    tokens1 = tokenize_role(role1)
    tokens2 = tokenize_role(role2)
    if not tokens1 or not tokens2:
        return 0.0

    # Strong penalty for mismatched core functional disciplines
    core_disciplines = {
        "engineer": {"engineer", "engineering", "developer"},
        "analyst": {"analyst", "analytics"},
        "scientist": {"scientist", "science"},
        "manager": {"manager", "management"},
        "designer": {"designer", "design"},
    }
    
    disc1 = None
    disc2 = None
    for d, syns in core_disciplines.items():
        if any(t in syns for t in tokens1):
            disc1 = d
        if any(t in syns for t in tokens2):
            disc2 = d
            
    if disc1 and disc2 and disc1 != disc2:
        # e.g. "Software Engineer" vs "Data Analyst" -> 0 similarity
        return 0.0

    intersection = tokens1 & tokens2
    union = tokens1 | tokens2
    jaccard = len(intersection) / len(union)

    # Core base tokens (ignoring level noise)
    base1 = tokens1 - ROLE_NOISE_TOKENS
    base2 = tokens2 - ROLE_NOISE_TOKENS
    if base1 and base2:
        base_intersection = base1 & base2
        base_union = base1 | base2
        base_jaccard = len(base_intersection) / len(base_union)
        return max(jaccard, base_jaccard)

    return jaccard


class MatchingEngine:
    """
    Matches an incoming extracted email against the applications table.
    """

    def __init__(self, confidence_threshold: float = 0.75):
        self.confidence_threshold = confidence_threshold

    def match(
        self,
        conn: sqlite3.Connection,
        gmail_thread_id: str,
        extraction: EmailExtraction,
    ) -> MatchResult:
        """
        Execute the 3-tier matching cascade.
        """
        from storage.db import (
            find_application_by_thread,
            find_application_by_job_id,
            find_applications_by_company,
        )

        # -------------------------------------------------------------
        # Tier 1: Match by Gmail Thread ID (highest confidence)
        # -------------------------------------------------------------
        if gmail_thread_id:
            app = find_application_by_thread(conn, gmail_thread_id)
            if app:
                return MatchResult(
                    matched=True,
                    application_id=app["id"],
                    application=app,
                    strategy="thread_id",
                    is_ambiguous=False,
                    confidence=1.0,
                    reason=f"Matched existing application by thread_id: {gmail_thread_id}",
                )

        # -------------------------------------------------------------
        # Tier 2: Match by Job ID (if extracted)
        # -------------------------------------------------------------
        if extraction.job_id:
            app = find_application_by_job_id(conn, extraction.job_id)
            if app:
                # If companies match or extracted company is generic/missing, accept
                app_comp_norm = normalize_company(app.get("company"))
                ext_comp_norm = normalize_company(extraction.company)
                if not ext_comp_norm or not app_comp_norm or ext_comp_norm == app_comp_norm:
                    return MatchResult(
                        matched=True,
                        application_id=app["id"],
                        application=app,
                        strategy="job_id",
                        is_ambiguous=False,
                        confidence=0.95,
                        reason=f"Matched existing application by job_id: {extraction.job_id}",
                    )

        # -------------------------------------------------------------
        # Tier 3: Match by Company + Role
        # -------------------------------------------------------------
        if extraction.company:
            comp_norm = normalize_company(extraction.company)
            existing_apps = find_applications_by_company(conn, comp_norm)

            if existing_apps:
                # Case A: If only one application exists for this company
                if len(existing_apps) == 1:
                    target_app = existing_apps[0]
                    target_role = target_app.get("role")
                    
                    # If incoming email has no role (e.g. vague rejection or update)
                    if not extraction.role:
                        # Single app exists for company, high chance it's this one
                        return MatchResult(
                            matched=True,
                            application_id=target_app["id"],
                            application=target_app,
                            strategy="company_role_fuzzy",
                            is_ambiguous=False,
                            confidence=0.80,
                            reason=f"Single existing app for {extraction.company}; matched despite missing role in email.",
                        )

                    sim = role_similarity(extraction.role, target_role)
                    if sim >= 0.6:
                        strategy = "company_role_exact" if sim == 1.0 else "company_role_fuzzy"
                        return MatchResult(
                            matched=True,
                            application_id=target_app["id"],
                            application=target_app,
                            strategy=strategy,
                            is_ambiguous=False,
                            confidence=0.85 if sim == 1.0 else 0.78,
                            reason=f"Matched company '{extraction.company}' and role similarity {sim:.2f} with '{target_role}'",
                        )
                    else:
                        # Completely different role at same company (e.g., SWE vs Data Analyst)
                        # Do not match; treat as a distinct new application
                        return MatchResult(
                            matched=False,
                            application_id=None,
                            application=None,
                            strategy="none",
                            is_ambiguous=False,
                            confidence=0.90,
                            reason=f"Different role at {extraction.company} ('{extraction.role}' vs existing '{target_role}'). Treating as new application.",
                        )

                # Case B: Multiple applications exist for this company
                # (e.g., candidate applied to multiple roles at Acme Corp)
                else:
                    if not extraction.role:
                        # Ambiguous: email doesn't state which role it's referring to!
                        return MatchResult(
                            matched=False,
                            application_id=None,
                            application=None,
                            strategy="none",
                            is_ambiguous=True,
                            confidence=0.40,
                            reason=f"Ambiguous: Multiple applications exist for {extraction.company}, but incoming email lacks role title.",
                        )

                    # Score similarity against each existing application
                    scored = []
                    for a in existing_apps:
                        sim = role_similarity(extraction.role, a.get("role"))
                        scored.append((sim, a))
                    
                    scored.sort(key=lambda x: x[0], reverse=True)
                    top_sim, top_app = scored[0]
                    second_sim = scored[1][0] if len(scored) > 1 else 0.0

                    if top_sim >= 0.6 and (top_sim - second_sim) >= 0.2:
                        # Clear winner
                        return MatchResult(
                            matched=True,
                            application_id=top_app["id"],
                            application=top_app,
                            strategy="company_role_fuzzy" if top_sim < 1.0 else "company_role_exact",
                            is_ambiguous=False,
                            confidence=0.82,
                            reason=f"Matched one of multiple {extraction.company} apps by role similarity ({top_sim:.2f} vs next {second_sim:.2f})",
                        )
                    elif top_sim >= 0.6:
                        # Tied or too close to distinguish
                        return MatchResult(
                            matched=False,
                            application_id=None,
                            application=None,
                            strategy="none",
                            is_ambiguous=True,
                            confidence=0.50,
                            reason=f"Ambiguous: Multiple {extraction.company} roles have similar titles to '{extraction.role}'.",
                        )
                    else:
                        # None of the existing roles match this new one
                        return MatchResult(
                            matched=False,
                            application_id=None,
                            application=None,
                            strategy="none",
                            is_ambiguous=False,
                            confidence=0.85,
                            reason=f"New distinct role at {extraction.company} (no existing apps matched '{extraction.role}').",
                        )

        # -------------------------------------------------------------
        # Tier 4: No match found
        # -------------------------------------------------------------
        return MatchResult(
            matched=False,
            application_id=None,
            application=None,
            strategy="none",
            is_ambiguous=False,
            confidence=1.0,
            reason="No existing matching application found. New application will be created.",
        )
