"""
Test suite for PII redaction.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prefilter.pii_redactor import redact_pii, redact_phone_numbers, redact_ssn, redact_addresses


class TestPhoneRedaction:
    def test_parenthesized_phone(self):
        assert "[REDACTED_PHONE]" in redact_phone_numbers("Call me at (555) 123-4567")

    def test_dashed_phone(self):
        assert "[REDACTED_PHONE]" in redact_phone_numbers("Phone: 555-123-4567")

    def test_dotted_phone(self):
        assert "[REDACTED_PHONE]" in redact_phone_numbers("555.123.4567")

    def test_no_phone(self):
        text = "No phone number here"
        assert redact_phone_numbers(text) == text


class TestSSNRedaction:
    def test_ssn_with_dashes(self):
        assert "[REDACTED_SSN]" in redact_ssn("SSN: 123-45-6789")

    def test_ssn_without_dashes(self):
        assert "[REDACTED_SSN]" in redact_ssn("SSN: 123456789")


class TestFullRedaction:
    def test_sample_email_with_pii(self):
        text = (
            "Contact Marcus Johnson at (555) 123-4567 or visit us at "
            "123 Science Ave, New York, NY 10001"
        )
        redacted = redact_pii(text)
        assert "(555) 123-4567" not in redacted
        assert "[REDACTED_PHONE]" in redacted

    def test_no_pii(self):
        text = "Thank you for your application to Acme Corp."
        assert redact_pii(text) == text

    def test_multiple_phones(self):
        text = "Call (555) 111-2222 or (555) 333-4444"
        redacted = redact_pii(text)
        assert "(555) 111-2222" not in redacted
        assert "(555) 333-4444" not in redacted
        assert redacted.count("[REDACTED_PHONE]") == 2
