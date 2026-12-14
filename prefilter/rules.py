"""
Local pre-filter rules for email classification.
Stage 1 of the two-stage pipeline — zero API cost.

Decides whether an email should be sent to the LLM for extraction
or skipped (promotional, digest, own reply, already processed).
"""

from config import settings
from extractor.schemas import PrefilterResult


def extract_sender_domain(sender: str) -> str:
    """Extract domain from a sender email address like 'Name <email@domain.com>'."""
    # Handle "Name <email@domain.com>" format
    if "<" in sender and ">" in sender:
        email = sender.split("<")[1].split(">")[0]
    else:
        email = sender.strip()
    parts = email.split("@")
    return parts[1].lower() if len(parts) == 2 else ""


def is_own_email(sender: str) -> bool:
    """Check if the sender is the user's own email address."""
    if not settings.my_email:
        return False
    sender_lower = sender.lower()
    my_email_lower = settings.my_email.lower()
    return my_email_lower in sender_lower


def matches_ats_domain(sender_domain: str) -> bool:
    """Check if sender domain matches any known ATS domain."""
    for ats_domain in settings.ats_domains:
        if sender_domain == ats_domain or sender_domain.endswith(f".{ats_domain}"):
            return True
    return False


def has_job_keywords(subject: str, body: str) -> bool:
    """Check if subject or body contains job-related keywords."""
    text = f"{subject} {body}".lower()
    return any(kw.lower() in text for kw in settings.pass_keywords)


def matches_skip_pattern(subject: str) -> bool:
    """Check if subject matches known digest/promo patterns."""
    subject_lower = subject.lower()
    return any(pat.lower() in subject_lower for pat in settings.skip_subject_patterns)


def is_promotional_label(label_ids: list[str]) -> bool:
    """Check if the email has Gmail promotional/social category labels."""
    promo_labels = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_FORUMS"}
    return bool(set(label_ids) & promo_labels)


def prefilter_email(
    *,
    gmail_message_id: str,
    gmail_thread_id: str,
    sender: str,
    subject: str,
    body_text: str,
    label_ids: list[str],
    received_at: str,
    processed_ids: set[str] | None = None,
) -> PrefilterResult:
    """
    Apply all pre-filter rules to decide if an email should be sent to the LLM.

    Returns a PrefilterResult with should_process=True/False and a reason.
    """
    # Rule 1: Already processed (idempotency)
    if processed_ids and gmail_message_id in processed_ids:
        return PrefilterResult(
            should_process=False,
            reason="Already processed (duplicate gmail_message_id)",
            gmail_message_id=gmail_message_id,
            gmail_thread_id=gmail_thread_id,
            sender=sender,
            subject=subject,
            received_at=received_at,
            body_text=body_text,
        )

    # Rule 2: Skip own sent emails
    if is_own_email(sender):
        return PrefilterResult(
            should_process=False,
            reason=f"Sender is own email ({settings.my_email})",
            gmail_message_id=gmail_message_id,
            gmail_thread_id=gmail_thread_id,
            sender=sender,
            subject=subject,
            received_at=received_at,
            body_text=body_text,
        )

    # Rule 3: Skip promotional/social Gmail categories
    if is_promotional_label(label_ids):
        return PrefilterResult(
            should_process=False,
            reason=f"Gmail category label: {set(label_ids) & {'CATEGORY_PROMOTIONS', 'CATEGORY_SOCIAL', 'CATEGORY_FORUMS'}}",
            gmail_message_id=gmail_message_id,
            gmail_thread_id=gmail_thread_id,
            sender=sender,
            subject=subject,
            received_at=received_at,
            body_text=body_text,
        )

    # Rule 4: Skip digest/promo subject patterns
    if matches_skip_pattern(subject):
        return PrefilterResult(
            should_process=False,
            reason=f"Subject matches skip pattern: '{subject}'",
            gmail_message_id=gmail_message_id,
            gmail_thread_id=gmail_thread_id,
            sender=sender,
            subject=subject,
            received_at=received_at,
            body_text=body_text,
        )

    # Rule 5: Pass if from known ATS domain
    sender_domain = extract_sender_domain(sender)
    if matches_ats_domain(sender_domain):
        return PrefilterResult(
            should_process=True,
            reason=f"Sender domain matches ATS: {sender_domain}",
            gmail_message_id=gmail_message_id,
            gmail_thread_id=gmail_thread_id,
            sender=sender,
            subject=subject,
            received_at=received_at,
            body_text=body_text,
        )

    # Rule 6: Pass if has job-related keywords
    if has_job_keywords(subject, body_text):
        return PrefilterResult(
            should_process=True,
            reason="Contains job-related keywords",
            gmail_message_id=gmail_message_id,
            gmail_thread_id=gmail_thread_id,
            sender=sender,
            subject=subject,
            received_at=received_at,
            body_text=body_text,
        )

    # Default: skip
    return PrefilterResult(
        should_process=False,
        reason="No ATS domain match and no job keywords found",
        gmail_message_id=gmail_message_id,
        gmail_thread_id=gmail_thread_id,
        sender=sender,
        subject=subject,
        received_at=received_at,
        body_text=body_text,
    )
