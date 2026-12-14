"""
Test suite for the Flask + htmx web dashboard (Phase 4).
Tests run against an isolated temporary SQLite database.
"""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from storage.db import (
    create_application,
    get_application_by_id,
    get_application_edits,
    get_application_events,
    get_connection,
    insert_email_event,
)
from ui.app import create_app


@pytest.fixture
def ui_client(tmp_path):
    """Create a Flask test client backed by a fresh temporary SQLite DB."""
    db_file = str(tmp_path / "test_ui.db")
    app = create_app(db_path=db_file, test_config={"TESTING": True})
    with app.test_client() as client:
        yield client, db_file


def _seed_sample_apps(db_file: str) -> dict:
    """Populate a few realistic applications and email events for UI tests."""
    conn = get_connection(db_file)
    try:
        app1 = create_application(
            conn,
            company="Acme Corp",
            role="Software Engineer",
            location="Austin, TX",
            job_id="ACM-101",
            status="interview_invite",
            action_required="Book phone screen",
            deadline="2026-12-20",
            recruiter="Marcus Johnson",
            relevant_links=["https://calendly.com/acme/screen"],
            summary="Invited to 45-minute technical phone screen.",
            confidence=0.95,
            needs_review=False,
            gmail_thread_id="thread_ui_1",
        )
        insert_email_event(
            conn,
            application_id=app1,
            gmail_message_id="msg_ui_1",
            gmail_thread_id="thread_ui_1",
            subject="Interview Invitation - Software Engineer",
            sender="recruiter@acme.com",
            received_at="2026-12-10T10:00:00Z",
            category="interview_invite",
            extracted_data={"company": "Acme Corp", "summary": "Invited to phone screen."},
            email_snippet="Hi Candidate, we would love to schedule a 45-min technical screen.",
            confidence=0.95,
            llm_model="gemini-3.5-flash-lite",
            llm_tokens_used=420,
        )

        app2 = create_application(
            conn,
            company="Globex Industries",
            role="Data Analyst",
            status="rejection",
            summary="Decided to move forward with other candidates.",
            confidence=0.62,
            needs_review=True,
            gmail_thread_id="thread_ui_2",
        )
        insert_email_event(
            conn,
            application_id=app2,
            gmail_message_id="msg_ui_2",
            gmail_thread_id="thread_ui_2",
            subject="Update on your application",
            sender="no-reply@hire.lever.co",
            received_at="2026-12-11T15:30:00Z",
            category="rejection",
            extracted_data={"company": "Globex Industries", "summary": "Vague rejection."},
            email_snippet="After careful consideration, we decided not to move forward.",
            confidence=0.62,
            llm_model="gemini-3.5-flash-lite",
            llm_tokens_used=380,
        )
        return {"app1": app1, "app2": app2}
    finally:
        conn.close()


class TestDashboardAndFilters:
    def test_health_endpoint(self, ui_client):
        client, _ = ui_client
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.get_json() == {"status": "ok"}

    def test_dashboard_renders_applications(self, ui_client):
        client, db_file = ui_client
        _seed_sample_apps(db_file)

        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Acme Corp" in html
        assert "Globex Industries" in html
        assert "Software Engineer" in html
        assert "Book phone screen" in html

    def test_dashboard_status_filter_and_search(self, ui_client):
        client, db_file = ui_client
        _seed_sample_apps(db_file)

        resp = client.get("/?status=interview_invite")
        html = resp.get_data(as_text=True)
        assert "Acme Corp" in html
        assert "Globex Industries" not in html

        resp_search = client.get("/applications/table?q=globex")
        assert resp_search.status_code == 200
        table_html = resp_search.get_data(as_text=True)
        assert "Globex Industries" in table_html
        assert "Acme Corp" not in table_html


class TestEvidenceDrawerAndDetails:
    def test_evidence_drawer_partial(self, ui_client):
        client, db_file = ui_client
        ids = _seed_sample_apps(db_file)

        resp = client.get(f"/applications/{ids['app1']}/evidence")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Interview Invitation - Software Engineer" in html
        assert "45-min technical screen" in html
        assert "https://calendly.com/acme/screen" in html

    def test_evidence_drawer_404(self, ui_client):
        client, _ = ui_client
        resp = client.get("/applications/9999/evidence")
        assert resp.status_code == 404

    def test_detail_page_and_manual_edit_lock(self, ui_client):
        client, db_file = ui_client
        ids = _seed_sample_apps(db_file)

        resp = client.get(f"/applications/{ids['app1']}")
        assert resp.status_code == 200
        assert "Evidence Timeline (1)" in resp.get_data(as_text=True)

        # Edit status and location via POST
        edit_resp = client.post(
            f"/applications/{ids['app1']}/edit",
            data={
                "company": "Acme Corp",
                "role": "Software Engineer",
                "status": "offer",
                "location": "Remote",
                "job_id": "ACM-101",
                "deadline": "2026-12-20",
                "action_required": "Sign offer",
                "recruiter": "Marcus Johnson",
                "summary": "Updated manually",
            },
            follow_redirects=True,
        )
        assert edit_resp.status_code == 200
        html = edit_resp.get_data(as_text=True)
        assert "Locked against sync overwrites" in html

        conn = get_connection(db_file)
        try:
            app_row = get_application_by_id(conn, ids["app1"])
            assert app_row["status"] == "offer"
            assert app_row["location"] == "Remote"
            assert app_row["manual_lock"] == 1
            edits = get_application_edits(conn, ids["app1"])
            assert any(e["field_name"] == "status" and e["new_value"] == "offer" for e in edits)
        finally:
            conn.close()

        # Unlock application
        unlock_resp = client.post(
            f"/applications/{ids['app1']}/unlock",
            follow_redirects=True,
        )
        assert unlock_resp.status_code == 200
        conn = get_connection(db_file)
        try:
            assert get_application_by_id(conn, ids["app1"])["manual_lock"] == 0
        finally:
            conn.close()


class TestReviewQueueRoutes:
    def test_review_queue_displays_flagged_items(self, ui_client):
        client, db_file = ui_client
        _seed_sample_apps(db_file)

        resp = client.get("/review")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Globex Industries" in html
        assert "After careful consideration" in html

    def test_review_approve_action(self, ui_client):
        client, db_file = ui_client
        ids = _seed_sample_apps(db_file)

        resp = client.post(
            f"/review/{ids['app2']}/resolve",
            data={"action": "approve"},
            headers={"X-Requested-With": "fetch"},
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["remaining"] == 0

        conn = get_connection(db_file)
        try:
            assert get_application_by_id(conn, ids["app2"])["needs_review"] == 0
        finally:
            conn.close()

    def test_review_fix_action(self, ui_client):
        client, db_file = ui_client
        ids = _seed_sample_apps(db_file)

        resp = client.post(
            f"/review/{ids['app2']}/resolve",
            data={
                "action": "fix",
                "company": "Globex Corp",
                "role": "Senior Data Analyst",
                "status": "rejection",
            },
            follow_redirects=True,
        )
        assert resp.status_code == 200

        conn = get_connection(db_file)
        try:
            app_row = get_application_by_id(conn, ids["app2"])
            assert app_row["company"] == "Globex Corp"
            assert app_row["role"] == "Senior Data Analyst"
            assert app_row["needs_review"] == 0
            assert app_row["manual_lock"] == 1
        finally:
            conn.close()

    def test_review_merge_action(self, ui_client):
        client, db_file = ui_client
        ids = _seed_sample_apps(db_file)

        resp = client.post(
            f"/review/{ids['app2']}/resolve",
            data={"action": "merge", "target_application_id": str(ids["app1"])},
            headers={"X-Requested-With": "fetch"},
        )
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

        conn = get_connection(db_file)
        try:
            assert get_application_by_id(conn, ids["app2"]) is None
            events = get_application_events(conn, ids["app1"])
            assert len(events) == 2
        finally:
            conn.close()

    def test_review_dismiss_action(self, ui_client):
        client, db_file = ui_client
        ids = _seed_sample_apps(db_file)

        resp = client.post(
            f"/review/{ids['app2']}/resolve",
            data={"action": "dismiss"},
            follow_redirects=True,
        )
        assert resp.status_code == 200

        conn = get_connection(db_file)
        try:
            app_row = get_application_by_id(conn, ids["app2"])
            assert app_row["status"] == "irrelevant"
            assert app_row["needs_review"] == 0
        finally:
            conn.close()

        # Dismissed item hidden from default dashboard view
        dash_html = client.get("/").get_data(as_text=True)
        assert "Globex Industries" not in dash_html


class TestActivityAndSyncRoutes:
    def test_activity_log(self, ui_client):
        client, db_file = ui_client
        _seed_sample_apps(db_file)

        resp = client.get("/activity")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "Interview Invitation - Software Engineer" in html
        assert "800" in html  # 420 + 380 tokens

    def test_sync_route_handles_missing_credentials(self, ui_client):
        client, _ = ui_client
        with patch("ingestion.gmail_client.get_gmail_service", side_effect=FileNotFoundError("Missing credentials.json")):
            resp = client.post("/sync", follow_redirects=True)
            assert resp.status_code == 200
            assert "Missing credentials.json" in resp.get_data(as_text=True)

    def test_xss_escaping_in_templates(self, ui_client):
        client, db_file = ui_client
        conn = get_connection(db_file)
        try:
            create_application(
                conn,
                company="<script>alert(1)</script>",
                role="Engineer",
                relevant_links=["javascript:alert(1)", "https://example.com/ok"],
                gmail_thread_id="t_xss",
            )
        finally:
            conn.close()

        html = client.get("/").get_data(as_text=True)
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html

        ev_html = client.get("/applications/1/evidence").get_data(as_text=True)
        assert "javascript:alert(1)" not in ev_html
        assert "https://example.com/ok" in ev_html
