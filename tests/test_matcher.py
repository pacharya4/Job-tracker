"""
Test suite for the matching engine, review queue, and manual override locking (Phase 2).
"""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractor.schemas import EmailExtraction
from matcher.engine import (
    MatchingEngine,
    normalize_company,
    normalize_job_id,
    role_similarity,
)
from storage.db import (
    create_application,
    get_all_applications,
    get_application_events,
    get_needs_review_applications,
    insert_email_event,
    manual_edit_application,
    resolve_review_application,
    update_application,
)


class TestNormalization:
    """Test text normalization helpers."""

    def test_normalize_company(self):
        assert normalize_company("Acme Corp.") == "acme"
        assert normalize_company("Globex Industries, LLC") == "globex"
        assert normalize_company("Initech Solutions Inc") == "initech"
        assert normalize_company("Stark Technologies") == "stark"
        assert normalize_company("Wayne Enterprises") == "wayne"
        assert normalize_company("  Google, Inc.  ") == "google"

    def test_normalize_job_id(self):
        assert normalize_job_id("REQ-12345") == "12345"
        assert normalize_job_id("#WE-7823") == "WE7823"
        assert normalize_job_id("UC-NG-2025-0342") == "UCNG20250342"
        assert normalize_job_id("Job ID: ACM-2024-0892") == "ACM20240892"

    def test_role_similarity_identical(self):
        assert role_similarity("Software Engineer", "Software Engineer") == 1.0

    def test_role_similarity_synonyms_and_levels(self):
        # Junior Software Engineer vs Software Engineer
        sim = role_similarity("Junior Software Engineer", "Software Engineer")
        assert sim >= 0.6

        # SWE abbreviation vs Software Engineer
        sim_swe = role_similarity("SWE", "Software Engineer")
        assert sim_swe >= 0.6

        # SDE New Grad vs Software Engineer
        sim_sde = role_similarity("Software Development Engineer — New Grad 2025", "Software Engineer")
        assert sim_sde >= 0.5

    def test_role_similarity_different_disciplines(self):
        # Software Engineer vs Data Analyst must have zero similarity
        sim = role_similarity("Software Engineer", "Data Analyst")
        assert sim == 0.0

        sim_ds = role_similarity("Data Scientist", "Software Engineer")
        assert sim_ds == 0.0


class TestMatchingHierarchy:
    """Test 3-tier matching priority: Thread ID -> Job ID -> Company + Role."""

    def test_match_by_thread_id(self, db_conn):
        app_id = create_application(
            db_conn,
            company="Acme Corp",
            role="Software Engineer",
            job_id="ACM-001",
            gmail_thread_id="thread_123",
        )

        engine = MatchingEngine()
        extraction = EmailExtraction(
            status="interview_invite",
            company="Acme Corp",
            role="Software Engineer",
            confidence=0.9,
        )

        result = engine.match(db_conn, "thread_123", extraction)
        assert result.matched is True
        assert result.application_id == app_id
        assert result.strategy == "thread_id"
        assert result.confidence == 1.0

    def test_match_by_job_id_cross_thread(self, db_conn):
        # Different thread_id, but same job_id
        app_id = create_application(
            db_conn,
            company="Umbrella Corp",
            role="Software Engineer",
            job_id="UC-NG-2025-0342",
            gmail_thread_id="thread_original",
        )

        engine = MatchingEngine()
        extraction = EmailExtraction(
            status="assessment",
            company="Umbrella Corporation",
            role="Software Engineer",
            job_id="REQ-UC-NG-2025-0342",  # Slightly different format
            confidence=0.9,
        )

        # Different thread
        result = engine.match(db_conn, "thread_new", extraction)
        assert result.matched is True
        assert result.application_id == app_id
        assert result.strategy == "job_id"

    def test_match_by_company_and_role_single_app(self, db_conn):
        # No thread, no job_id
        app_id = create_application(
            db_conn,
            company="Globex Industries, LLC",
            role="Data Analyst",
            gmail_thread_id="thread_prev",
        )

        engine = MatchingEngine()
        extraction = EmailExtraction(
            status="rejection",
            company="Globex",
            role="Data Analyst",
            confidence=0.85,
        )

        result = engine.match(db_conn, "thread_other", extraction)
        assert result.matched is True
        assert result.application_id == app_id
        assert "company_role" in result.strategy

    def test_vague_email_matches_single_company_app(self, db_conn):
        # Single app exists, email has no role (e.g. vague rejection)
        app_id = create_application(
            db_conn,
            company="Initech Solutions",
            role="Junior SWE",
            gmail_thread_id="t_initech",
        )

        engine = MatchingEngine()
        extraction = EmailExtraction(
            status="rejection",
            company="Initech",
            role=None,  # No role in email
            confidence=0.7,
        )

        result = engine.match(db_conn, "t_new", extraction)
        assert result.matched is True
        assert result.application_id == app_id


class TestMultipleApplicationsSameCompany:
    """Handle edge cases where candidate applies to multiple roles at the same company."""

    def test_multiple_roles_correctly_routed(self, db_conn):
        app_swe = create_application(
            db_conn,
            company="Acme Corp",
            role="Software Engineer",
            job_id="ACM-SWE-01",
            gmail_thread_id="thread_acme_swe",
        )
        app_da = create_application(
            db_conn,
            company="Acme Corp",
            role="Data Analyst",
            job_id="ACM-DA-02",
            gmail_thread_id="thread_acme_da",
        )

        engine = MatchingEngine()

        # Follow-up for Data Analyst
        ext_da = EmailExtraction(
            status="interview_invite",
            company="Acme Corp",
            role="Data Analyst",
            confidence=0.9,
        )
        res_da = engine.match(db_conn, "thread_separate_da", ext_da)
        assert res_da.matched is True
        assert res_da.application_id == app_da

        # Follow-up for SWE
        ext_swe = EmailExtraction(
            status="assessment",
            company="Acme Corp",
            role="Software Engineer I",
            confidence=0.9,
        )
        res_swe = engine.match(db_conn, "thread_separate_swe", ext_swe)
        assert res_swe.matched is True
        assert res_swe.application_id == app_swe

    def test_multiple_roles_ambiguous_email_flagged(self, db_conn):
        create_application(
            db_conn,
            company="Acme Corp",
            role="Software Engineer",
            gmail_thread_id="t1",
        )
        create_application(
            db_conn,
            company="Acme Corp",
            role="Data Analyst",
            gmail_thread_id="t2",
        )

        engine = MatchingEngine()
        # Vague email mentioning Acme Corp with NO role specified
        ext_vague = EmailExtraction(
            status="status_update_other",
            company="Acme Corp",
            role=None,
            confidence=0.8,
        )

        result = engine.match(db_conn, "t3", ext_vague)
        assert result.matched is False
        assert result.is_ambiguous is True
        assert "Ambiguous" in result.reason

    def test_third_distinct_role_treated_as_new(self, db_conn):
        create_application(
            db_conn,
            company="Acme Corp",
            role="Software Engineer",
            gmail_thread_id="t1",
        )
        create_application(
            db_conn,
            company="Acme Corp",
            role="Data Analyst",
            gmail_thread_id="t2",
        )

        engine = MatchingEngine()
        # A 3rd application to Product Manager
        ext_pm = EmailExtraction(
            status="application_received",
            company="Acme Corp",
            role="Product Manager",
            confidence=0.95,
        )

        result = engine.match(db_conn, "t3", ext_pm)
        assert result.matched is False
        assert result.is_ambiguous is False


class TestReviewQueueAndManualOverrides:
    """Test needs_review queue handling and manual lock protection."""

    def test_review_queue_filter_and_resolution(self, db_conn):
        app_id = create_application(
            db_conn,
            company="Vague Corp",
            role="Unknown Role",
            status="rejection",
            confidence=0.60,
            needs_review=True,
            gmail_thread_id="t_review",
        )

        # Check retrieval
        review_items = get_needs_review_applications(db_conn)
        assert len(review_items) == 1
        assert review_items[0]["id"] == app_id

        # Resolve: Approve
        success = resolve_review_application(db_conn, app_id, action="approve")
        assert success is True

        # Now review queue should be empty
        assert len(get_needs_review_applications(db_conn)) == 0

    def test_review_queue_fix_action(self, db_conn):
        app_id = create_application(
            db_conn,
            company="Stark Tech",
            role=None,
            status="application_received",
            needs_review=True,
            gmail_thread_id="t_fix",
        )

        # Resolve: Fix role and company
        success = resolve_review_application(
            db_conn,
            app_id,
            action="fix",
            role="Backend Engineer",
            company="Stark Technologies",
        )
        assert success is True

        cursor = db_conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,))
        app = cursor.fetchone()
        assert app["role"] == "Backend Engineer"
        assert app["company"] == "Stark Technologies"
        assert app["needs_review"] == 0
        assert app["manual_lock"] == 1  # Fixed items are locked

    def test_review_queue_merge_action(self, db_conn):
        # Target primary app
        app1 = create_application(
            db_conn,
            company="Acme Corp",
            role="Software Engineer",
            gmail_thread_id="t1",
        )
        # Duplicate app created from ambiguous email
        app2 = create_application(
            db_conn,
            company="Acme Corp",
            role=None,
            needs_review=True,
            gmail_thread_id="t2",
        )

        # Link an email event to app2
        insert_email_event(
            db_conn,
            application_id=app2,
            gmail_message_id="msg_app2",
            gmail_thread_id="t2",
            subject="Update",
            sender="recruiting@acme.com",
            received_at="2024-11-20",
            category="status_update_other",
            extracted_data=None,
            confidence=0.8,
            llm_model=None,
            llm_tokens_used=None,
        )

        # Merge app2 into app1
        success = resolve_review_application(
            db_conn, app2, action="merge", target_application_id=app1
        )
        assert success is True

        # app2 deleted
        cursor = db_conn.execute("SELECT * FROM applications WHERE id = ?", (app2,))
        assert cursor.fetchone() is None

        # email event now linked to app1
        events = get_application_events(db_conn, app1)
        assert any(e["gmail_message_id"] == "msg_app2" for e in events)

    def test_manual_lock_prevents_sync_overwrites(self, db_conn):
        app_id = create_application(
            db_conn,
            company="Wayne Enterprises",
            role="Junior SWE",
            status="interview_invite",
            gmail_thread_id="t_wayne",
        )

        # User manually edits status to 'offer'
        manual_edit_application(db_conn, app_id, "status", "offer")

        # Sync pipeline tries to update with an incoming rejection
        update_application(db_conn, app_id, status="rejection", location="Gotham")

        cursor = db_conn.execute("SELECT status, location FROM applications WHERE id = ?", (app_id,))
        app = cursor.fetchone()
        assert app["status"] == "offer"       # Locked field protected!
        assert app["location"] == "Gotham"     # Unlocked field updated
