"""
Pydantic models for LLM extraction output validation.
Used as the response_schema for Gemini structured output
AND for validating/deserializing results.
"""

from pydantic import BaseModel, Field
from typing import Optional


class EmailExtraction(BaseModel):
    """Structured extraction result from a single email."""

    company: Optional[str] = Field(
        None,
        description="The hiring company name (not the ATS platform or recruiter firm)",
    )
    role: Optional[str] = Field(
        None,
        description="The specific job title or position",
    )
    location: Optional[str] = Field(
        None,
        description="Job location if mentioned",
    )
    job_id: Optional[str] = Field(
        None,
        description="Requisition ID, job code, or reference number",
    )
    status: str = Field(
        description="Classification category for this email",
    )
    action_required: Optional[str] = Field(
        None,
        description="What the candidate needs to do, if anything",
    )
    deadline: Optional[str] = Field(
        None,
        description="ISO 8601 date if a deadline is mentioned",
    )
    recruiter_or_interviewer: Optional[str] = Field(
        None,
        description="Name of the recruiter or interviewer",
    )
    relevant_links: list[str] = Field(
        default_factory=list,
        description="URLs the candidate should act on",
    )
    summary: Optional[str] = Field(
        None,
        description="One-sentence summary of what this email means",
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence score for the overall extraction",
    )


class PrefilterResult(BaseModel):
    """Result of the local pre-filter stage."""

    should_process: bool = Field(
        description="Whether this email should be sent to the LLM",
    )
    reason: str = Field(
        description="Why the email was passed or skipped",
    )
    gmail_message_id: str
    gmail_thread_id: str
    sender: str
    subject: str
    received_at: str
    body_text: str = Field(
        description="Decoded email body text",
    )
