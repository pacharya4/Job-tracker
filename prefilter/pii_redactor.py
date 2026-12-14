"""
PII redaction before sending email content to the LLM.
Strips phone numbers, street addresses, and SSN patterns.

Documents what data leaves the machine:
- Redacted email body text (phone/address/SSN replaced with [REDACTED_*])
- Email subject line (unchanged — rarely contains PII)
- Sender address (unchanged — needed for classification)
"""

import re


# Phone number patterns (US formats)
PHONE_PATTERNS = [
    r"\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}",  # (555) 123-4567, 555-123-4567, 555.123.4567
    r"\+1[-.\s]?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}",  # +1 (555) 123-4567
]

# SSN pattern
SSN_PATTERN = r"\b\d{3}[-]?\d{2}[-]?\d{4}\b"

# Street address pattern (best-effort: number + street name + common suffixes)
ADDRESS_PATTERN = (
    r"\b\d{1,5}\s+[\w\s]{1,30}\b"
    r"(?:Street|St|Avenue|Ave|Boulevard|Blvd|Drive|Dr|Lane|Ln|Road|Rd|Way|Court|Ct|Place|Pl|Circle|Cir)"
    r"[\w\s,]*\b(?:Suite|Ste|Apt|Unit|Floor|Fl)?[\s#]*\d*"
    r"(?:,\s*[\w\s]+,\s*[A-Z]{2}\s*\d{5}(?:-\d{4})?)?"
)

# Email address pattern (to redact personal emails in body, not the sender)
EMAIL_BODY_PATTERN = r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b"


def redact_phone_numbers(text: str) -> str:
    """Replace phone numbers with [REDACTED_PHONE]."""
    for pattern in PHONE_PATTERNS:
        text = re.sub(pattern, "[REDACTED_PHONE]", text)
    return text


def redact_ssn(text: str) -> str:
    """Replace SSN-like patterns with [REDACTED_SSN]."""
    return re.sub(SSN_PATTERN, "[REDACTED_SSN]", text)


def redact_addresses(text: str) -> str:
    """Replace street addresses with [REDACTED_ADDRESS]."""
    return re.sub(ADDRESS_PATTERN, "[REDACTED_ADDRESS]", text, flags=re.IGNORECASE)


def redact_pii(text: str) -> str:
    """
    Apply all PII redaction rules to text.

    Order matters: SSN before phone (SSN is more specific and would
    otherwise be partially matched by phone patterns).
    """
    text = redact_ssn(text)
    text = redact_phone_numbers(text)
    text = redact_addresses(text)
    return text
