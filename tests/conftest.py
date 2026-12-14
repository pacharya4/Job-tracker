"""
Pytest fixtures for the job tracker test suite.
Provides in-memory SQLite database and sample email data.
"""

import json
import sqlite3
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_DIR = TESTS_DIR.parent
SAMPLE_EMAILS_PATH = TESTS_DIR / "sample_emails" / "all_samples.json"


@pytest.fixture
def sample_emails() -> list[dict]:
    """Load all 15 sample emails from the fixture file."""
    return json.loads(SAMPLE_EMAILS_PATH.read_text())


@pytest.fixture
def db_conn() -> sqlite3.Connection:
    """Create an in-memory SQLite database with the full schema applied."""
    schema_sql = (PROJECT_DIR / "schema.sql").read_text()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(schema_sql)
    yield conn
    conn.close()


@pytest.fixture
def sample_email_by_id(sample_emails) -> dict[str, dict]:
    """Return a dict mapping email id -> email data for easy lookup."""
    return {email["id"]: email for email in sample_emails}
