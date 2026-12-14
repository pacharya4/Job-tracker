"""
Database operations for the job tracker.
All SQL lives here — no raw queries elsewhere in the codebase.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from config import resolve_project_path, settings

ALLOWED_EDIT_FIELDS = {
    "company",
    "role",
    "location",
    "job_id",
    "status",
    "action_required",
    "deadline",
    "recruiter",
    "summary",
}


def get_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    """Get a SQLite connection with row factory enabled."""
    path = resolve_project_path(db_path or settings.db_path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def is_message_processed(conn: sqlite3.Connection, gmail_message_id: str) -> bool:
    """Check if we've already processed this message (idempotency)."""
    cursor = conn.execute(
        "SELECT 1 FROM email_events WHERE gmail_message_id = ?",
        (gmail_message_id,),
    )
    return cursor.fetchone() is not None


def insert_email_event(
    conn: sqlite3.Connection,
    *,
    application_id: Optional[int],
    gmail_message_id: str,
    gmail_thread_id: str,
    subject: str,
    sender: str,
    received_at: str,
    category: str,
    extracted_data: Optional[dict],
    confidence: Optional[float],
    llm_model: Optional[str],
    llm_tokens_used: Optional[int],
    processing_status: str = "processed",
    error_message: Optional[str] = None,
    email_snippet: Optional[str] = None,
) -> int:
    """Insert an email event record. Returns the new row id."""
    cursor = conn.execute(
        """
        INSERT INTO email_events (
            application_id, gmail_message_id, gmail_thread_id,
            subject, sender, received_at, category, extracted_data,
            email_snippet, confidence, llm_model, llm_tokens_used,
            processing_status, error_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            application_id,
            gmail_message_id,
            gmail_thread_id,
            subject,
            sender,
            received_at,
            category,
            json.dumps(extracted_data) if extracted_data else None,
            email_snippet,
            confidence,
            llm_model,
            llm_tokens_used,
            processing_status,
            error_message,
        ),
    )
    conn.commit()
    return cursor.lastrowid


def find_application_by_thread(
    conn: sqlite3.Connection, gmail_thread_id: str
) -> Optional[dict]:
    """Find an existing application by Gmail thread ID."""
    cursor = conn.execute(
        "SELECT * FROM applications WHERE gmail_thread_id = ?",
        (gmail_thread_id,),
    )
    row = cursor.fetchone()
    return dict(row) if row else None


def find_application_by_job_id(
    conn: sqlite3.Connection, job_id: str
) -> Optional[dict]:
    """Find an existing application by extracted job ID."""
    if not job_id:
        return None
    # Exact match first
    cursor = conn.execute(
        "SELECT * FROM applications WHERE job_id = ?",
        (job_id,),
    )
    row = cursor.fetchone()
    if row:
        return dict(row)

    # Normalized match (strip prefix, spaces, dashes)
    norm = "".join(c for c in job_id.upper() if c.isalnum())
    cursor = conn.execute(
        "SELECT * FROM applications WHERE job_id IS NOT NULL AND job_id != ''"
    )
    for r in cursor.fetchall():
        r_norm = "".join(c for c in (r["job_id"] or "").upper() if c.isalnum())
        if r_norm and (r_norm == norm or norm.endswith(r_norm) or r_norm.endswith(norm)):
            return dict(r)
    return None


def find_applications_by_company(
    conn: sqlite3.Connection, company: str
) -> list[dict]:
    """Find all existing applications for a company (fuzzy / normalized)."""
    if not company:
        return []
    target_norm = _normalize_company(company)

    cursor = conn.execute("SELECT * FROM applications")
    matches = []
    for row in cursor.fetchall():
        comp = row["company"]
        if comp and _normalize_company(comp) == target_norm:
            matches.append(dict(row))
    return matches


def find_application_by_company_role(
    conn: sqlite3.Connection, company: str, role: Optional[str]
) -> Optional[dict]:
    """Find an existing application by normalized company + role."""
    if not company:
        return None
    normalized_company = _normalize_company(company)

    if role:
        cursor = conn.execute(
            """
            SELECT * FROM applications
            WHERE LOWER(REPLACE(REPLACE(REPLACE(company, ' Inc', ''), ' LLC', ''), ' Corp', '')) = ?
              AND LOWER(role) = LOWER(?)
            """,
            (normalized_company, role),
        )
    else:
        cursor = conn.execute(
            """
            SELECT * FROM applications
            WHERE LOWER(REPLACE(REPLACE(REPLACE(company, ' Inc', ''), ' LLC', ''), ' Corp', '')) = ?
            """,
            (normalized_company,),
        )
    row = cursor.fetchone()
    return dict(row) if row else None


def create_application(
    conn: sqlite3.Connection,
    *,
    company: str,
    role: Optional[str] = None,
    location: Optional[str] = None,
    job_id: Optional[str] = None,
    status: str = "application_received",
    action_required: Optional[str] = None,
    deadline: Optional[str] = None,
    recruiter: Optional[str] = None,
    relevant_links: Optional[list[str]] = None,
    summary: Optional[str] = None,
    confidence: Optional[float] = None,
    needs_review: bool = False,
    gmail_thread_id: Optional[str] = None,
) -> int:
    """Create a new application record. Returns the new row id."""
    cursor = conn.execute(
        """
        INSERT INTO applications (
            company, role, location, job_id, status,
            action_required, deadline, recruiter, relevant_links,
            summary, confidence, needs_review, gmail_thread_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            company,
            role,
            location,
            job_id,
            status,
            action_required,
            deadline,
            recruiter,
            json.dumps(relevant_links or []),
            summary,
            confidence,
            1 if needs_review else 0,
            gmail_thread_id,
        ),
    )
    conn.commit()
    return cursor.lastrowid


def update_application(
    conn: sqlite3.Connection,
    application_id: int,
    **fields,
) -> bool:
    """
    Update an application's fields. Respects manual_lock — if locked,
    only updates fields NOT in the manual_edits for this application.
    Returns True if any update was applied.
    """
    # Check manual lock
    cursor = conn.execute(
        "SELECT manual_lock FROM applications WHERE id = ?",
        (application_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False

    if row["manual_lock"]:
        # Get list of manually edited fields
        cursor = conn.execute(
            "SELECT DISTINCT field_name FROM manual_edits WHERE application_id = ?",
            (application_id,),
        )
        locked_fields = {r["field_name"] for r in cursor.fetchall()}
        # Remove locked fields from update
        fields = {k: v for k, v in fields.items() if k not in locked_fields}

    if not fields:
        return False

    # Handle list fields
    if "relevant_links" in fields and isinstance(fields["relevant_links"], list):
        fields["relevant_links"] = json.dumps(fields["relevant_links"])

    fields["updated_at"] = datetime.now(timezone.utc).isoformat()

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [application_id]

    conn.execute(
        f"UPDATE applications SET {set_clause} WHERE id = ?",
        values,
    )
    conn.commit()
    return True


def manual_edit_application(
    conn: sqlite3.Connection,
    application_id: int,
    field_name: str,
    new_value: Optional[str],
) -> bool:
    """
    Manually edit an application field. Records the edit in audit trail
    and sets manual_lock = 1 to prevent future sync overwrites.
    """
    if field_name not in ALLOWED_EDIT_FIELDS:
        raise ValueError(f"Field '{field_name}' is not editable")

    # Get current value
    cursor = conn.execute(
        f"SELECT {field_name} FROM applications WHERE id = ?",
        (application_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False

    old_value = row[field_name]
    normalized_new = new_value if (new_value is None or new_value != "") else None
    if (old_value or None) == normalized_new:
        return True  # No change

    # Record the edit
    conn.execute(
        """
        INSERT INTO manual_edits (application_id, field_name, old_value, new_value)
        VALUES (?, ?, ?, ?)
        """,
        (
            application_id,
            field_name,
            str(old_value) if old_value is not None else None,
            normalized_new,
        ),
    )

    # Update the field and set lock
    conn.execute(
        f"UPDATE applications SET {field_name} = ?, manual_lock = 1, updated_at = ? WHERE id = ?",
        (normalized_new, datetime.now(timezone.utc).isoformat(), application_id),
    )
    conn.commit()
    return True


def unlock_application(conn: sqlite3.Connection, application_id: int) -> bool:
    """Remove manual_lock from an application so future syncs can update it."""
    cursor = conn.execute(
        "UPDATE applications SET manual_lock = 0, updated_at = ? WHERE id = ?",
        (datetime.now(timezone.utc).isoformat(), application_id),
    )
    conn.commit()
    return cursor.rowcount > 0


def get_application_by_id(
    conn: sqlite3.Connection, application_id: int
) -> Optional[dict]:
    """Fetch a single application by ID."""
    cursor = conn.execute(
        "SELECT * FROM applications WHERE id = ?",
        (application_id,),
    )
    row = cursor.fetchone()
    return dict(row) if row else None


def get_pipeline_counts(conn: sqlite3.Connection) -> dict:
    """Return summary counts for dashboard header cards."""
    rows = conn.execute(
        "SELECT status, COUNT(*) as cnt FROM applications GROUP BY status"
    ).fetchall()
    by_status = {row["status"]: row["cnt"] for row in rows}
    total = sum(
        cnt for st, cnt in by_status.items() if st != "irrelevant"
    )
    active = sum(
        by_status.get(st, 0)
        for st in (
            "application_received",
            "assessment",
            "interview_invite",
            "interview_followup",
            "recruiter_outreach",
            "status_update_other",
        )
    )
    interviewing = sum(
        by_status.get(st, 0)
        for st in ("assessment", "interview_invite", "interview_followup")
    )
    needs_review = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE needs_review = 1"
    ).fetchone()[0]
    events_row = conn.execute(
        "SELECT COUNT(*) as cnt, COALESCE(SUM(llm_tokens_used), 0) as tokens FROM email_events"
    ).fetchone()
    return {
        "total": total,
        "active": active,
        "interviewing": interviewing,
        "offers": by_status.get("offer", 0),
        "rejections": by_status.get("rejection", 0),
        "needs_review": needs_review,
        "by_status": by_status,
        "total_events": events_row["cnt"],
        "total_tokens": events_row["tokens"],
    }


def get_recent_events(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """Get the most recent email events across all applications."""
    cursor = conn.execute(
        """
        SELECT e.*, a.company as app_company, a.role as app_role
        FROM email_events e
        LEFT JOIN applications a ON e.application_id = a.id
        ORDER BY e.id DESC
        LIMIT ?
        """,
        (limit,),
    )
    return [dict(row) for row in cursor.fetchall()]


def get_all_applications(
    conn: sqlite3.Connection,
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
    needs_review_only: bool = False,
    exclude_irrelevant: bool = False,
) -> list[dict]:
    """Get all applications with optional filtering."""
    query = "SELECT * FROM applications WHERE 1=1"
    params: list = []

    if status_filter:
        query += " AND status = ?"
        params.append(status_filter)
    elif exclude_irrelevant:
        query += " AND status != 'irrelevant'"

    if search:
        query += " AND (LOWER(company) LIKE ? OR LOWER(role) LIKE ?)"
        params.extend([f"%{search.lower()}%", f"%{search.lower()}%"])

    if needs_review_only:
        query += " AND needs_review = 1"

    query += " ORDER BY updated_at DESC"

    cursor = conn.execute(query, params)
    return [dict(row) for row in cursor.fetchall()]


def get_application_events(
    conn: sqlite3.Connection, application_id: int
) -> list[dict]:
    """Get all email events for an application (chronological)."""
    cursor = conn.execute(
        "SELECT * FROM email_events WHERE application_id = ? ORDER BY received_at ASC",
        (application_id,),
    )
    return [dict(row) for row in cursor.fetchall()]


def get_application_edits(
    conn: sqlite3.Connection, application_id: int
) -> list[dict]:
    """Get manual edit history for an application."""
    cursor = conn.execute(
        "SELECT * FROM manual_edits WHERE application_id = ? ORDER BY id DESC",
        (application_id,),
    )
    return [dict(row) for row in cursor.fetchall()]


def get_sync_state(conn: sqlite3.Connection) -> dict:
    """Get the current sync state."""
    cursor = conn.execute("SELECT * FROM sync_state WHERE id = 1")
    row = cursor.fetchone()
    return dict(row) if row else {}


def update_sync_state(
    conn: sqlite3.Connection,
    *,
    last_history_id: Optional[str] = None,
    backfill_done: Optional[bool] = None,
) -> None:
    """Update sync state."""
    updates = {"last_sync_at": datetime.now(timezone.utc).isoformat()}
    if last_history_id is not None:
        updates["last_history_id"] = last_history_id
    if backfill_done is not None:
        updates["backfill_done"] = 1 if backfill_done else 0

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    conn.execute(
        f"UPDATE sync_state SET {set_clause} WHERE id = 1",
        list(updates.values()),
    )
    conn.commit()


def get_needs_review_applications(conn: sqlite3.Connection) -> list[dict]:
    """Get all applications currently marked as needing review."""
    return get_all_applications(conn, needs_review_only=True)


def resolve_review_application(
    conn: sqlite3.Connection,
    application_id: int,
    action: str,  # "approve" | "fix" | "merge" | "dismiss"
    target_application_id: Optional[int] = None,
    **fix_fields,
) -> bool:
    """
    Resolve an item in the needs_review queue:
    - 'approve': Clears needs_review flag.
    - 'fix': Updates fields, records manual edit, locks application, clears needs_review.
    - 'merge': Re-links all events from application_id to target_application_id, then deletes application_id.
    - 'dismiss': Sets status to 'irrelevant' and clears needs_review.
    """
    cursor = conn.execute("SELECT * FROM applications WHERE id = ?", (application_id,))
    app = cursor.fetchone()
    if not app:
        return False

    now = datetime.now(timezone.utc).isoformat()

    if action == "approve":
        conn.execute(
            "UPDATE applications SET needs_review = 0, updated_at = ? WHERE id = ?",
            (now, application_id),
        )
        conn.commit()
        return True

    elif action == "fix":
        # Apply manual edits for all provided fields
        for field, value in fix_fields.items():
            if field in app.keys() and value is not None:
                manual_edit_application(conn, application_id, field, str(value))
        conn.execute(
            "UPDATE applications SET needs_review = 0, updated_at = ? WHERE id = ?",
            (now, application_id),
        )
        conn.commit()
        return True

    elif action == "merge":
        if not target_application_id:
            return False
        # Re-link email_events
        conn.execute(
            "UPDATE email_events SET application_id = ? WHERE application_id = ?",
            (target_application_id, application_id),
        )
        # Delete original application
        conn.execute("DELETE FROM applications WHERE id = ?", (application_id,))
        conn.commit()
        return True

    elif action == "dismiss":
        conn.execute(
            "UPDATE applications SET status = 'irrelevant', needs_review = 0, updated_at = ? WHERE id = ?",
            (now, application_id),
        )
        conn.commit()
        return True

    return False


def _normalize_company(name: str) -> str:
    """Normalize company name for matching using the matching engine."""
    from matcher.engine import normalize_company
    return normalize_company(name)
