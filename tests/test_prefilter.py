"""
Test suite for the pre-filter module.
Validates that sample emails are correctly routed (pass or skip).
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prefilter.rules import (
    prefilter_email,
    extract_sender_domain,
    is_own_email,
    matches_ats_domain,
    has_job_keywords,
    matches_skip_pattern,
    is_promotional_label,
)


class TestHelpers:
    """Test individual helper functions."""

    def test_extract_sender_domain_with_name(self):
        assert extract_sender_domain("John <john@example.com>") == "example.com"

    def test_extract_sender_domain_plain(self):
        assert extract_sender_domain("john@example.com") == "example.com"

    def test_extract_sender_domain_ats(self):
        assert extract_sender_domain("no-reply@hire.lever.co") == "hire.lever.co"

    def test_is_own_email(self, monkeypatch):
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")
        assert is_own_email("candidate@gmail.com") is True
        assert is_own_email("Candidate <candidate@gmail.com>") is True
        assert is_own_email("other@gmail.com") is False

    def test_matches_ats_domain(self):
        assert matches_ats_domain("lever.co") is True
        assert matches_ats_domain("hire.lever.co") is True
        assert matches_ats_domain("greenhouse.io") is True
        assert matches_ats_domain("gmail.com") is False
        assert matches_ats_domain("myworkdayjobs.com") is True

    def test_has_job_keywords(self):
        assert has_job_keywords("Interview Invitation", "") is True
        assert has_job_keywords("", "We reviewed your application") is True
        assert has_job_keywords("Flash Sale!", "50% off everything") is False

    def test_matches_skip_pattern(self):
        assert matches_skip_pattern("15 new jobs you might like") is True
        assert matches_skip_pattern("Weekly Job Digest") is True
        assert matches_skip_pattern("Interview Invitation - SWE") is False

    def test_is_promotional_label(self):
        assert is_promotional_label(["INBOX", "CATEGORY_PROMOTIONS"]) is True
        assert is_promotional_label(["INBOX", "UNREAD"]) is False
        assert is_promotional_label(["CATEGORY_SOCIAL"]) is True


class TestPrefilterWithSampleEmails:
    """Test pre-filter against all 15 sample emails."""

    def test_all_samples_prefilter(self, sample_emails, monkeypatch):
        """Every sample email should be routed correctly by the pre-filter."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        for email in sample_emails:
            meta = email["_test_meta"]
            expected_pass = meta.get("should_pass_prefilter", True)

            # Extract sender from headers
            sender = ""
            subject = ""
            date = ""
            for header in email["payload"]["headers"]:
                if header["name"] == "From":
                    sender = header["value"]
                elif header["name"] == "Subject":
                    subject = header["value"]
                elif header["name"] == "Date":
                    date = header["value"]

            result = prefilter_email(
                gmail_message_id=email["id"],
                gmail_thread_id=email["threadId"],
                sender=sender,
                subject=subject,
                body_text=email["body_text"],
                label_ids=email.get("labelIds", []),
                received_at=date,
            )

            assert result.should_process == expected_pass, (
                f"Email '{email['id']}' (subject: '{subject}'): "
                f"expected should_process={expected_pass}, got {result.should_process}. "
                f"Reason: {result.reason}"
            )

    def test_digest_email_filtered(self, sample_emails, monkeypatch):
        """Job alert digest (msg_009) must be filtered out."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")
        email = next(e for e in sample_emails if e["id"] == "msg_009_job_alert_digest")
        sender = next(h["value"] for h in email["payload"]["headers"] if h["name"] == "From")
        subject = next(h["value"] for h in email["payload"]["headers"] if h["name"] == "Subject")

        result = prefilter_email(
            gmail_message_id=email["id"],
            gmail_thread_id=email["threadId"],
            sender=sender,
            subject=subject,
            body_text=email["body_text"],
            label_ids=email.get("labelIds", []),
            received_at="2024-11-23",
        )
        assert result.should_process is False

    def test_promo_email_filtered(self, sample_emails, monkeypatch):
        """Marketing promo (msg_010) must be filtered out."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")
        email = next(e for e in sample_emails if e["id"] == "msg_010_promo_marketing")
        sender = next(h["value"] for h in email["payload"]["headers"] if h["name"] == "From")
        subject = next(h["value"] for h in email["payload"]["headers"] if h["name"] == "Subject")

        result = prefilter_email(
            gmail_message_id=email["id"],
            gmail_thread_id=email["threadId"],
            sender=sender,
            subject=subject,
            body_text=email["body_text"],
            label_ids=email.get("labelIds", []),
            received_at="2024-11-24",
        )
        assert result.should_process is False

    def test_idempotency_skip(self, monkeypatch):
        """Already-processed message IDs should be skipped."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")
        result = prefilter_email(
            gmail_message_id="msg_already_done",
            gmail_thread_id="t_1",
            sender="recruiter@greenhouse.io",
            subject="Interview Invitation",
            body_text="You have an interview",
            label_ids=["INBOX"],
            received_at="2024-11-14",
            processed_ids={"msg_already_done"},
        )
        assert result.should_process is False
        assert "Already processed" in result.reason
