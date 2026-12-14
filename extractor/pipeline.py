"""
Full extraction pipeline orchestrator.
Chains: load email → check idempotency → prefilter → PII redact → LLM extract → validate → store.
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Optional

from config import settings
from extractor.llm_client import GeminiExtractor, ExtractionError
from extractor.schemas import EmailExtraction
from matcher.engine import MatchingEngine, MatchResult
from prefilter.pii_redactor import redact_pii
from prefilter.rules import prefilter_email
from storage.db import (
    get_connection,
    is_message_processed,
    insert_email_event,
    find_application_by_thread,
    find_application_by_job_id,
    find_application_by_company_role,
    create_application,
    update_application,
)

logger = logging.getLogger(__name__)


@dataclass
class PipelineStats:
    """Tracks stats for a pipeline run."""
    total_emails: int = 0
    skipped_duplicate: int = 0
    skipped_prefilter: int = 0
    sent_to_llm: int = 0
    extraction_success: int = 0
    extraction_error: int = 0
    new_applications: int = 0
    updated_applications: int = 0
    needs_review: int = 0
    errors: list[str] = field(default_factory=list)


def _extract_email_fields(email: dict) -> dict:
    """Extract sender, subject, date, body from a sample email dict."""
    headers = {h["name"]: h["value"] for h in email["payload"]["headers"]}
    return {
        "gmail_message_id": email["id"],
        "gmail_thread_id": email["threadId"],
        "sender": headers.get("From", ""),
        "subject": headers.get("Subject", ""),
        "date": headers.get("Date", ""),
        "body_text": email.get("body_text", ""),
        "label_ids": email.get("labelIds", []),
    }


def process_single_email(
    email_fields: dict,
    extractor: GeminiExtractor,
    conn,
    stats: PipelineStats,
    dry_run: bool = False,
) -> Optional[dict]:
    """
    Process a single email through the full pipeline.

    Args:
        email_fields: Dict with gmail_message_id, gmail_thread_id, sender,
                      subject, date, body_text, label_ids
        extractor: Initialized GeminiExtractor
        conn: SQLite connection
        stats: PipelineStats to update
        dry_run: If True, don't write to DB (for testing)

    Returns:
        Dict with extraction results, or None if skipped
    """
    msg_id = email_fields["gmail_message_id"]
    thread_id = email_fields["gmail_thread_id"]

    stats.total_emails += 1

    # Step 1: Idempotency check
    if not dry_run and is_message_processed(conn, msg_id):
        stats.skipped_duplicate += 1
        logger.debug(f"Skipping already-processed: {msg_id}")
        return None

    # Step 2: Pre-filter
    prefilter_result = prefilter_email(
        gmail_message_id=msg_id,
        gmail_thread_id=thread_id,
        sender=email_fields["sender"],
        subject=email_fields["subject"],
        body_text=email_fields["body_text"],
        label_ids=email_fields["label_ids"],
        received_at=email_fields["date"],
    )

    if not prefilter_result.should_process:
        stats.skipped_prefilter += 1
        logger.info(f"Pre-filter SKIP [{msg_id}]: {prefilter_result.reason}")

        # Log the skip event
        if not dry_run:
            insert_email_event(
                conn,
                application_id=None,
                gmail_message_id=msg_id,
                gmail_thread_id=thread_id,
                subject=email_fields["subject"],
                sender=email_fields["sender"],
                received_at=email_fields["date"],
                category="irrelevant",
                extracted_data=None,
                confidence=None,
                llm_model=None,
                llm_tokens_used=None,
                processing_status="skipped",
                error_message=prefilter_result.reason,
            )

        return {
            "action": "skipped",
            "reason": prefilter_result.reason,
            "gmail_message_id": msg_id,
        }

    # Step 3: PII redaction
    redacted_body = redact_pii(email_fields["body_text"])

    # Step 4: LLM extraction
    stats.sent_to_llm += 1
    try:
        extraction, metadata = extractor.extract(
            sender=email_fields["sender"],
            subject=email_fields["subject"],
            date=email_fields["date"],
            body=redacted_body,
        )
        stats.extraction_success += 1

    except ExtractionError as e:
        stats.extraction_error += 1
        stats.errors.append(f"{msg_id}: {str(e)}")
        logger.error(f"Extraction failed for {msg_id}: {e}")

        if not dry_run:
            insert_email_event(
                conn,
                application_id=None,
                gmail_message_id=msg_id,
                gmail_thread_id=thread_id,
                subject=email_fields["subject"],
                sender=email_fields["sender"],
                received_at=email_fields["date"],
                category="irrelevant",
                extracted_data=None,
                confidence=None,
                llm_model=metadata.get("llm_model") if isinstance(metadata, dict) else None,
                llm_tokens_used=None,
                processing_status="error",
                error_message=str(e),
            )

        return {
            "action": "error",
            "error": str(e),
            "gmail_message_id": msg_id,
        }

    # Step 5: Matching & Review determination
    matcher = MatchingEngine(confidence_threshold=settings.confidence_threshold)
    match_result = (
        matcher.match(conn, thread_id, extraction)
        if (conn and not dry_run)
        else MatchResult(matched=False)
    )

    needs_review = (
        extraction.confidence < settings.confidence_threshold
        or match_result.is_ambiguous
    )

    # Step 6: Match to existing application or create new
    application_id = None
    action = "new"

    if not dry_run:
        if match_result.matched and match_result.application:
            existing = match_result.application
            application_id = existing["id"]
            action = "updated"

            # Determine if status should actually change
            should_update_status = _should_update_status(
                existing["status"], extraction.status
            )

            update_fields = {}
            if should_update_status:
                update_fields["status"] = extraction.status
            if extraction.action_required:
                update_fields["action_required"] = extraction.action_required
            if extraction.deadline:
                update_fields["deadline"] = extraction.deadline
            if extraction.recruiter_or_interviewer:
                update_fields["recruiter"] = extraction.recruiter_or_interviewer
            if extraction.relevant_links:
                update_fields["relevant_links"] = extraction.relevant_links
            if extraction.summary:
                update_fields["summary"] = extraction.summary
            update_fields["confidence"] = extraction.confidence
            if needs_review:
                update_fields["needs_review"] = 1

            if update_fields:
                update_application(conn, application_id, **update_fields)
                stats.updated_applications += 1
        else:
            # Create new application
            application_id = create_application(
                conn,
                company=extraction.company or "Unknown",
                role=extraction.role,
                location=extraction.location,
                job_id=extraction.job_id,
                status=extraction.status,
                action_required=extraction.action_required,
                deadline=extraction.deadline,
                recruiter=extraction.recruiter_or_interviewer,
                relevant_links=extraction.relevant_links,
                summary=extraction.summary,
                confidence=extraction.confidence,
                needs_review=needs_review,
                gmail_thread_id=thread_id,
            )
            stats.new_applications += 1
            action = "new"

        # Record the email event (store redacted snippet for the Evidence Drawer)
        insert_email_event(
            conn,
            application_id=application_id,
            gmail_message_id=msg_id,
            gmail_thread_id=thread_id,
            subject=email_fields["subject"],
            sender=email_fields["sender"],
            received_at=email_fields["date"],
            category=extraction.status,
            extracted_data=extraction.model_dump(),
            email_snippet=redacted_body[:800],
            confidence=extraction.confidence,
            llm_model=metadata.get("llm_model"),
            llm_tokens_used=metadata.get("llm_tokens_used"),
            processing_status="processed",
        )

    if needs_review:
        stats.needs_review += 1

    return {
        "action": action,
        "gmail_message_id": msg_id,
        "category": extraction.status,
        "company": extraction.company,
        "role": extraction.role,
        "confidence": extraction.confidence,
        "needs_review": needs_review,
        "application_id": application_id,
        "tokens_used": metadata.get("llm_tokens_used", 0),
    }


# Status progression order (later stages should not regress to earlier ones)
_STATUS_ORDER = {
    "application_received": 1,
    "status_update_other": 1,  # informational — same level
    "assessment": 2,
    "interview_invite": 3,
    "interview_followup": 4,
    "offer": 5,
    "rejection": 6,  # terminal — always applies
    "recruiter_outreach": 0,
    "irrelevant": 0,
}


def _should_update_status(current_status: str, new_status: str) -> bool:
    """
    Determine if a status update should be applied.
    - 'rejection' always applies (terminal)
    - 'status_update_other' never changes pipeline status
    - Otherwise, only advance forward in the pipeline
    """
    if new_status == "status_update_other":
        return False  # Never change status for "viewed" / auto-replies
    if new_status == "rejection":
        return True  # Rejection always applies
    if new_status == "irrelevant":
        return False

    current_order = _STATUS_ORDER.get(current_status, 0)
    new_order = _STATUS_ORDER.get(new_status, 0)
    return new_order > current_order


def run_pipeline_on_samples(
    sample_emails: list[dict],
    extractor: GeminiExtractor,
    conn=None,
    dry_run: bool = False,
) -> tuple[list[dict], PipelineStats]:
    """
    Run the full pipeline on a list of sample email dicts.

    Args:
        sample_emails: List of email dicts (from all_samples.json)
        extractor: Initialized GeminiExtractor
        conn: SQLite connection (None for dry_run)
        dry_run: If True, skip DB writes

    Returns:
        Tuple of (list of result dicts, PipelineStats)
    """
    stats = PipelineStats()
    results = []

    for email in sample_emails:
        fields = _extract_email_fields(email)
        result = process_single_email(
            email_fields=fields,
            extractor=extractor,
            conn=conn,
            stats=stats,
            dry_run=dry_run,
        )
        if result:
            results.append(result)

    return results, stats
