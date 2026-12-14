"""
Test suite for the LLM extraction pipeline.

Tests are split into:
- Unit tests (no API key needed): test pipeline logic, status progression, schema validation
- Integration tests (need GEMINI_API_KEY): test actual LLM extraction, marked with @pytest.mark.integration
"""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractor.schemas import EmailExtraction
from extractor.pipeline import (
    _should_update_status,
    _extract_email_fields,
    process_single_email,
    PipelineStats,
)


# ---- Schema Validation Tests ----

class TestEmailExtractionSchema:
    """Test the Pydantic schema for extraction output."""

    def test_valid_extraction(self):
        data = {
            "company": "Acme Corp",
            "role": "Software Engineer",
            "location": "Austin, TX",
            "job_id": "ACM-123",
            "status": "application_received",
            "action_required": None,
            "deadline": None,
            "recruiter_or_interviewer": None,
            "relevant_links": [],
            "summary": "Application received confirmation",
            "confidence": 0.95,
        }
        extraction = EmailExtraction.model_validate(data)
        assert extraction.company == "Acme Corp"
        assert extraction.confidence == 0.95

    def test_minimal_extraction(self):
        """Only required fields: status and confidence."""
        data = {"status": "irrelevant", "confidence": 0.5}
        extraction = EmailExtraction.model_validate(data)
        assert extraction.company is None
        assert extraction.relevant_links == []

    def test_invalid_confidence_range(self):
        """Confidence must be 0.0–1.0."""
        with pytest.raises(Exception):
            EmailExtraction.model_validate({"status": "offer", "confidence": 1.5})

    def test_all_categories(self):
        """All valid categories should parse without error."""
        from config import settings
        for cat in settings.valid_categories:
            data = {"status": cat, "confidence": 0.8}
            extraction = EmailExtraction.model_validate(data)
            assert extraction.status == cat


# ---- Status Progression Tests ----

class TestStatusProgression:
    """Test the _should_update_status logic."""

    def test_rejection_always_applies(self):
        assert _should_update_status("application_received", "rejection") is True
        assert _should_update_status("interview_invite", "rejection") is True
        assert _should_update_status("offer", "rejection") is True

    def test_status_update_other_never_changes(self):
        """'App viewed' should never change pipeline status."""
        assert _should_update_status("application_received", "status_update_other") is False
        assert _should_update_status("interview_invite", "status_update_other") is False

    def test_forward_progression(self):
        assert _should_update_status("application_received", "assessment") is True
        assert _should_update_status("assessment", "interview_invite") is True
        assert _should_update_status("interview_invite", "interview_followup") is True
        assert _should_update_status("interview_followup", "offer") is True

    def test_no_regression(self):
        """Should not go backward in the pipeline."""
        assert _should_update_status("interview_invite", "application_received") is False
        assert _should_update_status("offer", "assessment") is False

    def test_irrelevant_never_updates(self):
        assert _should_update_status("application_received", "irrelevant") is False


# ---- Pipeline Logic Tests (Mocked LLM) ----

class TestPipelineWithMockedLLM:
    """Test the pipeline orchestration without calling the actual LLM."""

    def _make_mock_extractor(self, extraction_result: dict):
        """Create a mock GeminiExtractor that returns the given result."""
        mock = MagicMock()
        extraction = EmailExtraction.model_validate(extraction_result)
        metadata = {
            "llm_model": "gemini-3.5-flash-lite",
            "llm_tokens_used": 500,
            "input_tokens": 350,
            "output_tokens": 150,
            "attempt": 1,
        }
        mock.extract.return_value = (extraction, metadata)
        return mock

    def test_prefilter_skip_promo(self, sample_emails, monkeypatch):
        """Promotional emails should be skipped before hitting the LLM."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        promo = next(e for e in sample_emails if e["id"] == "msg_010_promo_marketing")
        fields = _extract_email_fields(promo)

        mock_extractor = self._make_mock_extractor({
            "status": "irrelevant", "confidence": 0.9
        })
        stats = PipelineStats()

        result = process_single_email(
            email_fields=fields,
            extractor=mock_extractor,
            conn=None,
            stats=stats,
            dry_run=True,
        )

        assert result["action"] == "skipped"
        assert stats.skipped_prefilter == 1
        # LLM should NOT have been called
        mock_extractor.extract.assert_not_called()

    def test_prefilter_pass_then_extract(self, sample_emails, monkeypatch):
        """Real job email should pass prefilter and get extracted."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        email = next(e for e in sample_emails if e["id"] == "msg_001_app_received")
        fields = _extract_email_fields(email)

        mock_extractor = self._make_mock_extractor({
            "status": "application_received",
            "company": "Acme Corp",
            "role": "Software Engineer",
            "confidence": 0.95,
        })
        stats = PipelineStats()

        result = process_single_email(
            email_fields=fields,
            extractor=mock_extractor,
            conn=None,
            stats=stats,
            dry_run=True,
        )

        assert result["category"] == "application_received"
        assert result["company"] == "Acme Corp"
        assert stats.sent_to_llm == 1
        assert stats.extraction_success == 1
        mock_extractor.extract.assert_called_once()

    def test_low_confidence_flagged_for_review(self, sample_emails, monkeypatch):
        """Low confidence extractions should be flagged for review."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        email = next(e for e in sample_emails if e["id"] == "msg_003_rejection_vague")
        fields = _extract_email_fields(email)

        mock_extractor = self._make_mock_extractor({
            "status": "rejection",
            "company": "Initech Solutions",
            "confidence": 0.6,  # Below default threshold of 0.75
        })
        stats = PipelineStats()

        result = process_single_email(
            email_fields=fields,
            extractor=mock_extractor,
            conn=None,
            stats=stats,
            dry_run=True,
        )

        assert result["needs_review"] is True
        assert stats.needs_review == 1

    def test_all_samples_prefilter_routing(self, sample_emails, monkeypatch):
        """Verify correct prefilter routing for all 15 samples."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        mock_extractor = self._make_mock_extractor({
            "status": "application_received",
            "company": "Test",
            "confidence": 0.9,
        })
        stats = PipelineStats()

        for email in sample_emails:
            fields = _extract_email_fields(email)
            process_single_email(
                email_fields=fields,
                extractor=mock_extractor,
                conn=None,
                stats=stats,
                dry_run=True,
            )

        # 2 emails should be filtered (digest + promo), 13 should pass
        assert stats.skipped_prefilter == 2
        assert stats.sent_to_llm == 13

    def test_pipeline_with_db(self, sample_emails, db_conn, monkeypatch):
        """Test full pipeline with actual DB writes."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        email = next(e for e in sample_emails if e["id"] == "msg_001_app_received")
        fields = _extract_email_fields(email)

        mock_extractor = self._make_mock_extractor({
            "status": "application_received",
            "company": "Acme Corp",
            "role": "Software Engineer",
            "job_id": "ACM-2024-0892",
            "location": "Austin, TX",
            "confidence": 0.95,
            "summary": "Application received at Acme Corp",
        })
        stats = PipelineStats()

        result = process_single_email(
            email_fields=fields,
            extractor=mock_extractor,
            conn=db_conn,
            stats=stats,
            dry_run=False,
        )

        assert result["action"] == "new"
        assert stats.new_applications == 1

        # Verify DB state
        from storage.db import get_all_applications, get_application_events

        apps = get_all_applications(db_conn)
        assert len(apps) == 1
        assert apps[0]["company"] == "Acme Corp"
        assert apps[0]["job_id"] == "ACM-2024-0892"

        events = get_application_events(db_conn, apps[0]["id"])
        assert len(events) == 1
        assert events[0]["gmail_message_id"] == "msg_001_app_received"

    def test_followup_email_links_to_existing(self, sample_emails, db_conn, monkeypatch):
        """A follow-up email in the same thread should link to the existing application."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        # First email: application received
        email1 = next(e for e in sample_emails if e["id"] == "msg_004_interview_invite")
        fields1 = _extract_email_fields(email1)

        mock_ext1 = self._make_mock_extractor({
            "status": "interview_invite",
            "company": "Wayne Enterprises",
            "role": "Junior Software Engineer",
            "confidence": 0.95,
        })
        stats = PipelineStats()
        process_single_email(fields1, mock_ext1, db_conn, stats, dry_run=False)

        # Second email: interview followup (same thread_id)
        email2 = next(e for e in sample_emails if e["id"] == "msg_011_interview_followup")
        fields2 = _extract_email_fields(email2)

        mock_ext2 = self._make_mock_extractor({
            "status": "interview_followup",
            "company": "Wayne Enterprises",
            "role": "Junior Software Engineer",
            "confidence": 0.92,
        })
        result = process_single_email(fields2, mock_ext2, db_conn, stats, dry_run=False)

        assert result["action"] == "updated"
        assert stats.updated_applications == 1

        # Verify there's still only 1 application, now with updated status
        from storage.db import get_all_applications, get_application_events

        apps = get_all_applications(db_conn)
        assert len(apps) == 1
        assert apps[0]["status"] == "interview_followup"

        events = get_application_events(db_conn, apps[0]["id"])
        assert len(events) == 2

    def test_idempotent_reprocessing(self, sample_emails, db_conn, monkeypatch):
        """Processing the same email twice should not create duplicate records."""
        monkeypatch.setattr("prefilter.rules.settings.my_email", "candidate@gmail.com")

        email = next(e for e in sample_emails if e["id"] == "msg_001_app_received")
        fields = _extract_email_fields(email)

        mock_extractor = self._make_mock_extractor({
            "status": "application_received",
            "company": "Acme Corp",
            "confidence": 0.95,
        })

        stats = PipelineStats()

        # Process once
        process_single_email(fields, mock_extractor, db_conn, stats, dry_run=False)
        assert stats.new_applications == 1

        # Process again — should be skipped
        result = process_single_email(fields, mock_extractor, db_conn, stats, dry_run=False)
        assert result is None
        assert stats.skipped_duplicate == 1

        from storage.db import get_all_applications
        assert len(get_all_applications(db_conn)) == 1


# ---- Integration Tests (need API key) ----

@pytest.mark.skipif(
    not Path(__file__).resolve().parent.parent.joinpath(".env").exists(),
    reason="No .env file found — set GEMINI_API_KEY to run integration tests",
)
class TestLLMIntegration:
    """
    Integration tests that call the actual Gemini API.
    Run with: pytest tests/test_extractor.py -k Integration -v
    """

    @pytest.fixture
    def extractor(self):
        """Create a real GeminiExtractor."""
        from extractor.llm_client import GeminiExtractor
        try:
            return GeminiExtractor()
        except ValueError:
            pytest.skip("GEMINI_API_KEY not configured")

    @pytest.mark.integration
    def test_extract_application_received(self, extractor, sample_emails):
        email = next(e for e in sample_emails if e["id"] == "msg_001_app_received")
        from prefilter.pii_redactor import redact_pii

        headers = {h["name"]: h["value"] for h in email["payload"]["headers"]}
        extraction, meta = extractor.extract(
            sender=headers["From"],
            subject=headers["Subject"],
            date=headers["Date"],
            body=redact_pii(email["body_text"]),
        )

        assert extraction.status == "application_received"
        assert "acme" in (extraction.company or "").lower()
        assert extraction.confidence >= 0.7
        assert meta["llm_tokens_used"] > 0
        print(f"\n  Extracted: {extraction.model_dump_json(indent=2)}")
        print(f"  Tokens: {meta}")

    @pytest.mark.integration
    def test_extract_all_passable_samples(self, extractor, sample_emails):
        """Run extraction on all emails that pass the pre-filter."""
        from prefilter.pii_redactor import redact_pii

        passable = [
            e for e in sample_emails
            if e["_test_meta"].get("should_pass_prefilter", True)
        ]

        correct = 0
        total = len(passable)

        for email in passable:
            meta_expected = email["_test_meta"]
            headers = {h["name"]: h["value"] for h in email["payload"]["headers"]}

            extraction, api_meta = extractor.extract(
                sender=headers["From"],
                subject=headers["Subject"],
                date=headers["Date"],
                body=redact_pii(email["body_text"]),
            )

            expected_cat = meta_expected.get("expected_category")
            match = extraction.status == expected_cat
            if match:
                correct += 1

            status_icon = "✅" if match else "❌"
            print(
                f"  {status_icon} {email['id']}: "
                f"expected={expected_cat}, got={extraction.status}, "
                f"confidence={extraction.confidence:.2f}"
            )

        print(f"\n  Accuracy: {correct}/{total} ({correct/total*100:.0f}%)")
        usage = extractor.get_usage_summary()
        print(f"  Total tokens: {usage['total_tokens']:,}")

        # Expect at least 80% accuracy
        assert correct / total >= 0.8, f"Accuracy too low: {correct}/{total}"
