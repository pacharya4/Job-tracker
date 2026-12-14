#!/usr/bin/env python3
"""
Initialize (or verify) the SQLite database from schema.sql.
Safe to run multiple times — uses IF NOT EXISTS throughout.

Usage:
    python setup_db.py              # uses DB_PATH from .env / default
    python setup_db.py --db test.db # explicit path
"""

import argparse
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    """Apply lightweight additive migrations to existing databases."""
    cursor = conn.execute("PRAGMA table_info(email_events)")
    columns = {row[1] for row in cursor.fetchall()}
    if "email_snippet" not in columns:
        conn.execute("ALTER TABLE email_events ADD COLUMN email_snippet TEXT")
        conn.commit()


def init_db(db_path: str, quiet: bool = False) -> None:
    """Create all tables from schema.sql and run additive migrations."""
    schema_file = BASE_DIR / "schema.sql"
    if not schema_file.exists():
        print(f"ERROR: {schema_file} not found.", file=sys.stderr)
        sys.exit(1)

    schema_sql = schema_file.read_text()

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)
        _ensure_migrations(conn)
        conn.commit()
        if not quiet:
            print(f"✓ Database initialized at: {db_path}")

            # Verify tables exist
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
            tables = [row[0] for row in cursor.fetchall()]
            print(f"  Tables: {', '.join(tables)}")

            # Verify sync_state singleton
            cursor = conn.execute("SELECT COUNT(*) FROM sync_state")
            count = cursor.fetchone()[0]
            print(f"  sync_state rows: {count}")
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize the job tracker database")
    parser.add_argument(
        "--db",
        default=None,
        help="Database path (default: from .env or job_tracker.db)",
    )
    args = parser.parse_args()

    if args.db:
        db_path = args.db
    else:
        # Load from config
        try:
            from config import settings
            db_path = settings.db_path
        except Exception:
            db_path = "job_tracker.db"

    init_db(db_path)


if __name__ == "__main__":
    main()
