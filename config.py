"""
Central configuration loaded from .env with sane defaults.
All settings in one place — no magic strings scattered through the codebase.
"""

import os
from pathlib import Path
from pydantic_settings import BaseSettings
from pydantic import Field


BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    """Application settings loaded from environment / .env file."""

    # --- Gemini ---
    gemini_api_key: str = Field(default="", description="Gemini API key")
    gemini_model: str = Field(
        default="gemini-3.5-flash-lite",
        description="Gemini model for extraction",
    )

    # --- Gmail OAuth ---
    google_oauth_credentials_path: str = Field(
        default="credentials.json",
        description="Path to OAuth client credentials JSON",
    )
    google_oauth_token_path: str = Field(
        default="token.json",
        description="Path to stored OAuth refresh token",
    )
    my_email: str = Field(default="", description="Your Gmail address")

    # --- Application ---
    confidence_threshold: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="Below this, items go to needs_review",
    )
    backfill_days: int = Field(
        default=90,
        description="Days to backfill on initial sync",
    )
    db_path: str = Field(
        default="job_tracker.db",
        description="SQLite database file path",
    )

    # --- Flask ---
    flask_port: int = Field(default=5050)
    flask_debug: bool = Field(default=False)

    # --- Pre-filter: ATS sender domains ---
    ats_domains: list[str] = Field(
        default=[
            "greenhouse.io",
            "lever.co",
            "myworkdayjobs.com",
            "myworkday.com",
            "ashbyhq.com",
            "icims.com",
            "smartrecruiters.com",
            "taleo.net",
            "breezy.hr",
            "jobvite.com",
            "recruiting.ultipro.com",
            "successfactors.com",
            "hire.lever.co",
            "boards.greenhouse.io",
            "app.dover.com",
            "jobs.ashbyhq.com",
            "apply.workable.com",
            "rippling.com",
            "gem.com",
        ],
        description="Known ATS sender domains (emails from these always pass pre-filter)",
    )

    # --- Pre-filter: keyword allowlist ---
    pass_keywords: list[str] = Field(
        default=[
            "application",
            "applying",
            "applied",
            "interview",
            "offer",
            "position",
            "candidate",
            "role",
            "hiring",
            "assessment",
            "coding challenge",
            "onsite",
            "virtual onsite",
            "recruiter",
            "technical screen",
            "phone screen",
            "take-home",
            "hackerrank",
            "codility",
            "codesignal",
            "karat",
            "your application",
            "we have reviewed",
            "move forward",
            "next steps",
            "regret to inform",
            "decided to move forward with other candidates",
            "unfortunately",
        ],
        description="Keywords that signal a job-related email",
    )

    # --- Pre-filter: skip patterns (subjects that look like digests/promos) ---
    skip_subject_patterns: list[str] = Field(
        default=[
            "jobs you might like",
            "new jobs for you",
            "weekly job digest",
            "daily job alert",
            "similar jobs",
            "job recommendations",
            "jobs matching your",
            "top job picks",
            "career newsletter",
            "unsubscribe",
        ],
        description="Subject patterns that indicate promotional/digest emails to skip",
    )

    # --- Classification categories ---
    valid_categories: list[str] = Field(
        default=[
            "application_received",
            "assessment",
            "interview_invite",
            "interview_followup",
            "offer",
            "rejection",
            "recruiter_outreach",
            "status_update_other",
            "irrelevant",
        ],
    )

    model_config = {
        "env_file": str(BASE_DIR / ".env"),
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


# Singleton — import this everywhere
settings = Settings()


def resolve_project_path(path_str: str) -> str:
    """
    Resolve a relative path against BASE_DIR (job-tracker root),
    leaving ':memory:' and already-absolute paths unchanged.
    """
    if path_str == ":memory:":
        return path_str
    p = Path(path_str)
    if p.is_absolute():
        return str(p)
    return str(BASE_DIR / p)
