"""
Test suite for the storage layer (db.py).
Tests run against an in-memory SQLite database.
"""

import json
import pytest
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class TestIdempotency:
    """Ensure duplicate message processing is prevented."""

    def test_message_not_processed_initially(self, db_conn):
        from storage.db import is_message_processed

        assert is_message_processed(db_conn, "msg_001") is False

    def test_message_processed_after_insert(self, db_conn):
        from storage.db import insert_email_event, is_message_processed

        insert_email_event(
            db_conn,
            application_id=None,
            gmail_message_id="msg_001",
            gmail_thread_id="thread_001",
            subject="Test",
            sender="test@example.com",
            received_at="2024-11-14T10:00:00Z",
            category="application_received",
            extracted_data=None,
            confidence=0.9,
            llm_model=None,
            llm_tokens_used=None,
        )
        assert is_message_processed(db_conn, "msg_001") is True

    def test_duplicate_message_raises(self, db_conn):
        from storage.db import insert_email_event

        insert_email_event(
            db_conn,
            application_id=None,
            gmail_message_id="msg_dup",
            gmail_thread_id="thread_dup",
            subject="Test",
            sender="test@example.com",
            received_at="2024-11-14T10:00:00Z",
            category="application_received",
            extracted_data=None,
            confidence=0.9,
            llm_model=None,
            llm_tokens_used=None,
        )
        with pytest.raises(Exception):  # IntegrityError
            insert_email_event(
                db_conn,
                application_id=None,
                gmail_message_id="msg_dup",
                gmail_thread_id="thread_dup",
                subject="Test",
                sender="test@example.com",
                received_at="2024-11-14T10:00:00Z",
                category="application_received",
                extracted_data=None,
                confidence=0.9,
                llm_model=None,
                llm_tokens_used=None,
            )


class TestApplicationCRUD:
    """Test application create/read/update operations."""

    def test_create_application(self, db_conn):
        from storage.db import create_application, get_all_applications

        app_id = create_application(
            db_conn,
            company="Acme Corp",
            role="Software Engineer",
            location="Austin, TX",
            job_id="ACM-2024-0892",
            gmail_thread_id="thread_001",
        )
        assert app_id == 1
        apps = get_all_applications(db_conn)
        assert len(apps) == 1
        assert apps[0]["company"] == "Acme Corp"
        assert apps[0]["status"] == "application_received"

    def test_find_by_thread(self, db_conn):
        from storage.db import create_application, find_application_by_thread

        create_application(db_conn, company="TestCo", gmail_thread_id="t_123")
        found = find_application_by_thread(db_conn, "t_123")
        assert found is not None
        assert found["company"] == "TestCo"

        not_found = find_application_by_thread(db_conn, "t_nonexistent")
        assert not_found is None

    def test_find_by_job_id(self, db_conn):
        from storage.db import create_application, find_application_by_job_id

        create_application(db_conn, company="TestCo", job_id="JOB-123")
        found = find_application_by_job_id(db_conn, "JOB-123")
        assert found is not None
        assert found["company"] == "TestCo"

    def test_multiple_apps_same_company(self, db_conn):
        from storage.db import create_application, get_all_applications

        create_application(
            db_conn,
            company="Acme Corp",
            role="Software Engineer",
            gmail_thread_id="t_swe",
        )
        create_application(
            db_conn,
            company="Acme Corp",
            role="Data Analyst",
            gmail_thread_id="t_da",
        )
        apps = get_all_applications(db_conn)
        assert len(apps) == 2
        roles = {a["role"] for a in apps}
        assert roles == {"Software Engineer", "Data Analyst"}

    def test_filter_by_status(self, db_conn):
        from storage.db import create_application, get_all_applications

        create_application(db_conn, company="A", status="rejection", gmail_thread_id="t1")
        create_application(db_conn, company="B", status="offer", gmail_thread_id="t2")
        create_application(db_conn, company="C", status="rejection", gmail_thread_id="t3")

        rejections = get_all_applications(db_conn, status_filter="rejection")
        assert len(rejections) == 2

    def test_search_by_company(self, db_conn):
        from storage.db import create_application, get_all_applications

        create_application(db_conn, company="Acme Corp", gmail_thread_id="t1")
        create_application(db_conn, company="Globex Inc", gmail_thread_id="t2")

        results = get_all_applications(db_conn, search="acme")
        assert len(results) == 1
        assert results[0]["company"] == "Acme Corp"


class TestManualEdits:
    """Test manual edit and lock functionality."""

    def test_manual_edit_sets_lock(self, db_conn):
        from storage.db import (
            create_application,
            manual_edit_application,
        )

        app_id = create_application(
            db_conn, company="TestCo", status="application_received",
            gmail_thread_id="t_lock",
        )
        result = manual_edit_application(db_conn, app_id, "status", "interview_invite")
        assert result is True

        # Verify lock is set
        cursor = db_conn.execute(
            "SELECT manual_lock, status FROM applications WHERE id = ?", (app_id,)
        )
        row = cursor.fetchone()
        assert row["manual_lock"] == 1
        assert row["status"] == "interview_invite"

    def test_locked_field_not_overwritten(self, db_conn):
        from storage.db import (
            create_application,
            manual_edit_application,
            update_application,
        )

        app_id = create_application(
            db_conn, company="TestCo", status="application_received",
            gmail_thread_id="t_lock2",
        )
        # Manually set status
        manual_edit_application(db_conn, app_id, "status", "interview_invite")

        # Automated sync tries to overwrite status
        update_application(db_conn, app_id, status="rejection")

        # Status should still be manually set value
        cursor = db_conn.execute(
            "SELECT status FROM applications WHERE id = ?", (app_id,)
        )
        assert cursor.fetchone()["status"] == "interview_invite"

    def test_non_locked_fields_still_update(self, db_conn):
        from storage.db import (
            create_application,
            manual_edit_application,
            update_application,
        )

        app_id = create_application(
            db_conn, company="TestCo", status="application_received",
            gmail_thread_id="t_lock3",
        )
        # Lock only the status field
        manual_edit_application(db_conn, app_id, "status", "interview_invite")

        # Automated sync updates a different field (location)
        update_application(db_conn, app_id, location="New York, NY")

        cursor = db_conn.execute(
            "SELECT status, location FROM applications WHERE id = ?", (app_id,)
        )
        row = cursor.fetchone()
        assert row["status"] == "interview_invite"  # locked — not changed
        assert row["location"] == "New York, NY"     # not locked — updated

    def test_edit_audit_trail(self, db_conn):
        from storage.db import (
            create_application,
            manual_edit_application,
            get_application_edits,
        )

        app_id = create_application(
            db_conn, company="TestCo", status="application_received",
            gmail_thread_id="t_audit",
        )
        manual_edit_application(db_conn, app_id, "status", "interview_invite")
        manual_edit_application(db_conn, app_id, "status", "offer")

        edits = get_application_edits(db_conn, app_id)
        assert len(edits) == 2
        assert edits[0]["new_value"] == "offer"      # most recent first
        assert edits[1]["new_value"] == "interview_invite"


class TestSyncState:
    """Test sync state singleton operations."""

    def test_initial_sync_state(self, db_conn):
        from storage.db import get_sync_state

        state = get_sync_state(db_conn)
        assert state["backfill_done"] == 0
        assert state["last_history_id"] is None

    def test_update_sync_state(self, db_conn):
        from storage.db import get_sync_state, update_sync_state

        update_sync_state(
            db_conn, last_history_id="12345", backfill_done=True
        )
        state = get_sync_state(db_conn)
        assert state["last_history_id"] == "12345"
        assert state["backfill_done"] == 1
        assert state["last_sync_at"] is not None
