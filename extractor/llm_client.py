"""
Gemini API client wrapper for email classification and extraction.
Handles structured output, retry with backoff, and token usage logging.

Data that leaves your machine:
- Redacted email body text (PII stripped by prefilter/pii_redactor.py)
- Email subject line
- Sender address
- Email date
All sent to Gemini API over HTTPS. No other data is transmitted.
"""

import json
import logging
import time
from pathlib import Path
from typing import Optional

from google import genai
from pydantic import ValidationError

from config import settings
from extractor.schemas import EmailExtraction

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def _load_prompt(filename: str) -> str:
    """Load a prompt template from the prompts/ directory."""
    return (PROMPTS_DIR / filename).read_text().strip()


def _build_json_schema() -> dict:
    """
    Build a JSON schema dict from the EmailExtraction Pydantic model.
    Strips fields unsupported by Gemini (like 'title', 'default').
    """
    schema = EmailExtraction.model_json_schema()

    def _clean_schema(s: dict) -> dict:
        """Remove unsupported keys from schema for Gemini."""
        cleaned = {}
        for k, v in s.items():
            if k in ("title", "default", "$defs", "definitions"):
                continue
            if isinstance(v, dict):
                cleaned[k] = _clean_schema(v)
            elif isinstance(v, list):
                cleaned[k] = [
                    _clean_schema(item) if isinstance(item, dict) else item
                    for item in v
                ]
            else:
                cleaned[k] = v
        return cleaned

    return _clean_schema(schema)


class GeminiExtractor:
    """Wraps the Gemini API for email classification and extraction."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        max_retries: int = 3,
        base_delay: float = 2.0,
    ):
        self.model = model or settings.gemini_model
        self.max_retries = max_retries
        self.base_delay = base_delay

        # Total token usage tracking for the current session
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_calls = 0

        # Initialize client
        key = api_key or settings.gemini_api_key
        if not key:
            raise ValueError(
                "GEMINI_API_KEY not set. Add it to .env or pass api_key= argument."
            )

        self._client = genai.Client(api_key=key)

        # Load prompts
        self._system_instruction = _load_prompt("system_instruction.txt")
        self._extraction_template = _load_prompt("classify_and_extract.txt")

        # Build JSON schema once
        self._json_schema = _build_json_schema()

        logger.info(f"GeminiExtractor initialized with model={self.model}")

    def extract(
        self,
        *,
        sender: str,
        subject: str,
        date: str,
        body: str,
    ) -> tuple[EmailExtraction, dict]:
        """
        Classify and extract structured data from an email.

        Args:
            sender: Email sender (From header)
            subject: Email subject line
            date: Email date string
            body: Redacted email body text (PII already stripped)

        Returns:
            Tuple of (EmailExtraction result, metadata dict with token usage)

        Raises:
            ExtractionError: If all retries fail
        """
        prompt = self._extraction_template.format(
            sender=sender,
            subject=subject,
            date=date,
            body=body,
        )

        last_error = None
        for attempt in range(1, self.max_retries + 1):
            try:
                interaction = self._client.interactions.create(
                    model=self.model,
                    input=prompt,
                    system_instruction=self._system_instruction,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": EmailExtraction.model_json_schema(),
                    },
                    generation_config={"temperature": 0.1},
                    store=False,  # Don't store interactions (privacy)
                )

                # Parse the response text
                raw_text = interaction.output_text
                if not raw_text:
                    raise ExtractionError("Empty response from Gemini API")

                # Parse JSON
                raw_data = json.loads(raw_text)

                # Validate with Pydantic
                extraction = EmailExtraction.model_validate(raw_data)

                # Validate category is in our allowed list
                if extraction.status not in settings.valid_categories:
                    logger.warning(
                        f"LLM returned invalid category '{extraction.status}', "
                        f"attempt {attempt}/{self.max_retries}"
                    )
                    if attempt < self.max_retries:
                        time.sleep(self.base_delay * attempt)
                        continue
                    # On last attempt, default to irrelevant
                    extraction.status = "irrelevant"
                    extraction.confidence = max(0.0, extraction.confidence - 0.3)

                # Track token usage
                usage = getattr(interaction, "usage", None)
                input_tokens = 0
                output_tokens = 0
                if usage:
                    input_tokens = getattr(usage, "total_input_tokens", 0) or 0
                    output_tokens = getattr(usage, "total_output_tokens", 0) or 0

                self.total_input_tokens += input_tokens
                self.total_output_tokens += output_tokens
                self.total_calls += 1

                metadata = {
                    "llm_model": self.model,
                    "llm_tokens_used": input_tokens + output_tokens,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "attempt": attempt,
                }

                logger.info(
                    f"Extraction success: category={extraction.status}, "
                    f"confidence={extraction.confidence:.2f}, "
                    f"tokens={input_tokens}+{output_tokens}, "
                    f"attempt={attempt}"
                )

                return extraction, metadata

            except (json.JSONDecodeError, ValidationError) as e:
                last_error = e
                logger.warning(
                    f"Parse/validation error on attempt {attempt}/{self.max_retries}: {e}"
                )
                if attempt < self.max_retries:
                    time.sleep(self.base_delay * attempt)

            except Exception as e:
                last_error = e
                error_str = str(e).lower()
                # Rate limit — wait longer
                if "429" in error_str or "rate" in error_str or "quota" in error_str:
                    delay = self.base_delay * attempt * 3
                    logger.warning(
                        f"Rate limited, waiting {delay}s (attempt {attempt}/{self.max_retries})"
                    )
                    if attempt < self.max_retries:
                        time.sleep(delay)
                else:
                    logger.error(
                        f"API error on attempt {attempt}/{self.max_retries}: {e}"
                    )
                    if attempt < self.max_retries:
                        time.sleep(self.base_delay * attempt)

        raise ExtractionError(
            f"All {self.max_retries} extraction attempts failed. Last error: {last_error}"
        )

    def get_usage_summary(self) -> dict:
        """Return cumulative token usage for the current session."""
        return {
            "total_calls": self.total_calls,
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_tokens": self.total_input_tokens + self.total_output_tokens,
        }


class ExtractionError(Exception):
    """Raised when LLM extraction fails after all retries."""
    pass
