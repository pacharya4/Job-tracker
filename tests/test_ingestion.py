"""
Test suite for Gmail ingestion (gmail_client.py and sync.py).
Uses mocks to verify offline execution without requiring live GCP credentials.
"""

import base64
import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractor.schemas import EmailExtraction
from ingestion.gmail_client import (
    SCOPES,
    _strip_html_tags,
    extract_body_text_from_payload,
    parse_gmail_message,
)
from ingestion.sync import build_backfill_query, run_backfill, run_incremental_sync
from storage.db import (
    get_all_applications,
    get_application_events,
    get_sync_state,
    is_message_processed,
)


class TestGmailClientHelpers:
    """Test message parsing, MIME decoding, and read-only enforcement."""

    def test_strict_readonly_scope(self):
        """Verify the OAuth scopes are STRICTLY read-only."""
        assert SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]
        for s in SCOPES:
            assert "modify" not in s
            assert "compose" not in s
            assert "send" not in s

    def test_strip_html_tags(self):
        html = "<p>Hello <b>World</b>!</p><br><div>Next line</div>"
        text = _strip_html_tags(html)
        assert "Hello World!" in text
        assert "Next line" in text
        assert "<p>" not in text
        assert "<b>" not in text

    def test_extract_plain_text_payload(self):
        content = "Thank you for applying to Acme Corp."
        b64_data = base64.urlsafe_b64encode(content.encode("utf-8")).decode("utf-8")
        payload = {
            "mimeType": "text/plain",
            "body": {"data": b64_data},
        }
        text = extract_body_text_from_payload(payload)
        assert text == content

    def test_extract_multipart_payload(self):
        plain_content = "Plain text interview invite"
        html_content = "<p>HTML version</p>"
        b64_plain = base64.urlsafe_b64encode(plain_content.encode("utf-8")).decode("utf-8")
        b64_html = base64.urlsafe_b64encode(html_content.encode("utf-8")).decode("utf-8")

        payload = {
            "mimeType": "multipart/alternative",
            "parts": [
                {"mimeType": "text/plain", "body": {"data": b64_plain}},
                {"mimeType": "text/html", "body": {"data": b64_html}},
            ],
        }
        text = extract_body_text_from_payload(payload)
        assert "Plain text interview invite" in text

    def test_parse_gmail_message(self):
        body_text = "Your application was received for SWE."
        b64_data = base64.urlsafe_b64encode(body_text.encode("utf-8")).decode("utf-8")

        raw_msg = {
            "id": "msg_gmail_123",
            "threadId": "thread_gmail_456",
            "labelIds": ["INBOX", "UNREAD"],
            "snippet": "Snippet text",
            "payload": {
                "mimeType": "text/plain",
                "body": {"data": b64_data},
                "headers": [
                    {"name": "From", "value": "jobs@acme.com"},
                    {"name": "Subject", "value": "Application Confirmation"},
                    {"name": "Date", "value": "Fri, 20 Nov 2024 10:00:00 -0500"},
                ],
            },
        }

        parsed = parse_gmail_message(raw_msg)
        assert parsed["gmail_message_id"] == "msg_gmail_123"
        assert parsed["gmail_thread_id"] == "thread_gmail_456"
        assert parsed["sender"] == "jobs@acme.com"
        assert parsed["subject"] == "Application Confirmation"
        assert parsed["body_text"] == body_text
        assert "INBOX" in parsed["label_ids"]


class TestSyncOrchestrator:
    """Test backfill and incremental sync logic with mocked Gmail service and LLM."""

    def _make_mock_service(self, messages_data: list[dict], history_id: str = "100000"):
        """Create a mock Gmail API resource."""
        service = MagicMock()

        # users().messages().list()
        msg_summaries = [{"id": m["id"], "threadId": m.get("threadId", m["id"])} for m in messages_data]
        service.users().messages().list().execute.return_value = {
            "messages": msg_summaries,
            "nextPageToken": None,
        }

        # users().messages().get()
        def get_msg_side_effect(userId="me", id=None, format="full"):
            msg_mock = MagicMock()
            found = {"id": id, "threadId": id, "snippet": "", "payload": {}}
            for m in messages_data:
                if m["id"] == id:
                    found = m
                    break
            msg_mock.execute.return_value = found
            return msg_mock

        service.users().messages().get.side_effect = get_msg_side_effect

        # users().getProfile()
        service.users().getProfile().execute.return_value = {
            "emailAddress": "candidate@gmail.com",
            "historyId": history_id,
        }

        # users().history().list()
        service.users().history().list().execute.return_value = {
            "history": [
                {
                    "messagesAdded": [
                        {"message": {"id": m["id"], "threadId": m.get("threadId", m["id"])}}
                        for m in messages_data
                    ]
                }
            ],
            "nextPageToken": None,
        }

        return service

    def _make_mock_extractor(self):
        extractor = MagicMock()
        extraction = EmailExtraction(
            status="application_received",
            company="Acme Corp",
            role="Software Engineer",
            confidence=0.95,
        )
        extractor.extract.return_value = (
            extraction,
            {"llm_model": "gemini-3.5-flash-lite", "llm_tokens_used": 500},
        )
        return extractor

    def test_backfill_query_construction(self):
        q = build_backfill_query(90)
        assert "after:" in q
        assert "-category:promotions" in q
        assert "-category:social" in q

    def test_run_backfill(self, db_conn):
        body_text = "Thank you for applying to Acme Corp for Software Engineer position."
        b64 = base64.urlsafe_b64encode(body_text.encode("utf-8")).decode("utf-8")

        mock_messages = [
            {
                "id": "gmail_msg_001",
                "threadId": "gmail_thread_001",
                "labelIds": ["INBOX"],
                "snippet": "Thank you for applying",
                "payload": {
                    "mimeType": "text/plain",
                    "body": {"data": b64},
                    "headers": [
                        {"name": "From", "value": "jobs@acme.com"},
                        {"name": "Subject", "value": "Application Received - Software Engineer"},
                        {"name": "Date", "value": "2024-11-20"},
                    ],
                },
            }
        ]

        service = self._make_mock_service(mock_messages, history_id="54321")
        extractor = self._make_mock_extractor()

        stats = run_backfill(service, extractor, db_conn, days=90)

        assert stats.total_emails == 1
        assert stats.new_applications == 1
        assert is_message_processed(db_conn, "gmail_msg_001") is True

        # Check sync_state updated
        state = get_sync_state(db_conn)
        assert state["backfill_done"] == 1
        assert state["last_history_id"] == "54321"

    def test_backfill_idempotent_on_rerun(self, db_conn):
        body_text = "Thank you for applying to Acme Corp."
        b64 = base64.urlsafe_b64encode(body_text.encode("utf-8")).decode("utf-8")

        mock_messages = [
            {
                "id": "gmail_msg_dup",
                "threadId": "gmail_thread_dup",
                "labelIds": ["INBOX"],
                "payload": {
                    "mimeType": "text/plain",
                    "body": {"data": b64},
                    "headers": [
                        {"name": "From", "value": "jobs@acme.com"},
                        {"name": "Subject", "value": "Application Received - SWE"},
                        {"name": "Date", "value": "2024-11-20"},
                    ],
                },
            }
        ]

        service = self._make_mock_service(mock_messages)
        extractor = self._make_mock_extractor()

        # Run 1
        run_backfill(service, extractor, db_conn)
        assert len(get_all_applications(db_conn)) == 1

        # Run 2 with same messages
        stats2 = run_backfill(service, extractor, db_conn)
        assert stats2.skipped_duplicate == 1
        assert len(get_all_applications(db_conn)) == 1

    def test_run_incremental_sync(self, db_conn):
        body_text = "We'd like to invite you for an interview."
        b64 = base64.urlsafe_b64encode(body_text.encode("utf-8")).decode("utf-8")

        # Set up DB as if backfill was completed
        from storage.db import update_sync_state
        update_sync_state(db_conn, last_history_id="100000", backfill_done=True)

        new_msg = [
            {
                "id": "gmail_msg_inc_01",
                "threadId": "gmail_thread_inc_01",
                "labelIds": ["INBOX"],
                "payload": {
                    "mimeType": "text/plain",
                    "body": {"data": b64},
                    "headers": [
                        {"name": "From", "value": "recruiting@acme.com"},
                        {"name": "Subject", "value": "Interview Invitation"},
                        {"name": "Date", "value": "2024-11-21"},
                    ],
                },
            }
        ]

        service = self._make_mock_service(new_msg, history_id="100050")
        extractor = self._make_mock_extractor()

        stats = run_incremental_sync(service, extractor, db_conn)
        assert stats.total_emails == 1
        assert is_message_processed(db_conn, "gmail_msg_inc_01") is True

        # State updated
        state = get_sync_state(db_conn)
        assert state["last_history_id"] == "100050"
