"""
Gmail API client for read-only access.
Enforces strict read-only scope (gmail.readonly).
Handles OAuth 2.0 flow, token refresh, and message retrieval.
"""

import base64
import logging
import os
import re
from pathlib import Path
from typing import Any, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import Resource, build

from config import resolve_project_path, settings

logger = logging.getLogger(__name__)

# HARD CONSTRAINT: Strictly read-only scope
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


def get_gmail_service(
    credentials_path: Optional[str] = None,
    token_path: Optional[str] = None,
) -> Resource:
    """
    Authenticate via OAuth 2.0 and return an authorized Gmail API service.
    
    1. Looks for existing token.json
    2. If token is valid, uses it
    3. If token is expired and refresh token exists, refreshes it automatically
    4. If no token, launches local webserver flow for user approval
    5. Saves new/refreshed token to token.json
    """
    creds_file = resolve_project_path(
        credentials_path or settings.google_oauth_credentials_path
    )
    token_file = resolve_project_path(
        token_path or settings.google_oauth_token_path
    )

    creds: Optional[Credentials] = None

    if os.path.exists(token_file):
        try:
            creds = Credentials.from_authorized_user_file(token_file, SCOPES)
        except Exception as e:
            logger.warning(f"Could not load token from {token_file}: {e}")
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            logger.info("Refreshing expired OAuth token...")
            try:
                creds.refresh(Request())
            except Exception as e:
                logger.warning(f"Failed to refresh token: {e}. Re-authenticating...")
                creds = None

        if not creds or not creds.valid:
            if not os.path.exists(creds_file):
                raise FileNotFoundError(
                    f"OAuth credentials file not found at '{creds_file}'.\n"
                    f"Please follow docs/gmail_oauth_setup.md to download credentials.json "
                    f"from Google Cloud Console."
                )

            logger.info(f"Initiating OAuth flow using client secrets from '{creds_file}'...")
            flow = InstalledAppFlow.from_client_secrets_file(creds_file, SCOPES)
            creds = flow.run_local_server(port=0)

        # Save credentials for future runs
        token_dir = Path(token_file).parent
        token_dir.mkdir(parents=True, exist_ok=True)
        with open(token_file, "w") as token:
            token.write(creds.to_json())
        logger.info(f"Saved OAuth token to {token_file}")

    return build("gmail", "v1", credentials=creds)


def _decode_body_data(data: str) -> str:
    """Decode base64url encoded email body payload."""
    try:
        decoded_bytes = base64.urlsafe_b64decode(data.encode("UTF-8"))
        return decoded_bytes.decode("utf-8", errors="replace")
    except Exception as e:
        logger.warning(f"Failed to decode body data: {e}")
        return ""


def _strip_html_tags(html: str) -> str:
    """Simple regex HTML to text converter."""
    # Replace block and line break tags with newlines
    text = re.sub(r"<(br|p|div|tr|h\d)[\s/>]", "\n", html, flags=re.IGNORECASE)
    # Remove all remaining tags without injecting spaces
    text = re.sub(r"<[^>]+>", "", text)
    # Collapse multiple horizontal whitespace
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def extract_body_text_from_payload(payload: dict) -> str:
    """
    Recursively extract plaintext body from a Gmail message payload.
    Prefers text/plain; falls back to stripped text/html.
    """
    mime_type = payload.get("mimeType", "")
    parts = payload.get("parts", [])
    body = payload.get("body", {})

    # Single part plain text
    if mime_type == "text/plain" and body.get("data"):
        return _decode_body_data(body["data"])

    # Single part HTML fallback
    if mime_type == "text/html" and body.get("data"):
        raw_html = _decode_body_data(body["data"])
        return _strip_html_tags(raw_html)

    # Multipart message
    plain_text = ""
    html_text = ""

    if parts:
        for part in parts:
            part_mime = part.get("mimeType", "")
            if part_mime == "text/plain":
                part_data = part.get("body", {}).get("data", "")
                if part_data:
                    plain_text += _decode_body_data(part_data) + "\n"
            elif part_mime == "text/html":
                part_data = part.get("body", {}).get("data", "")
                if part_data:
                    html_text += _strip_html_tags(_decode_body_data(part_data)) + "\n"
            elif part.get("parts"):
                # Nested multipart (e.g. multipart/related inside multipart/alternative)
                nested = extract_body_text_from_payload(part)
                if nested:
                    plain_text += nested + "\n"

    if plain_text.strip():
        return plain_text.strip()
    if html_text.strip():
        return html_text.strip()

    # Fallback to direct body data if present
    if body.get("data"):
        return _decode_body_data(body["data"]).strip()

    return ""


def parse_gmail_message(raw_msg: dict) -> dict:
    """
    Parse a raw Gmail API message dict into our standardized email fields dict.
    Compatible with extractor.pipeline.process_single_email.
    """
    payload = raw_msg.get("payload", {})
    headers_list = payload.get("headers", [])
    headers = {h.get("name", "").lower(): h.get("value", "") for h in headers_list}

    body_text = extract_body_text_from_payload(payload)
    if not body_text:
        body_text = raw_msg.get("snippet", "")

    return {
        "gmail_message_id": raw_msg["id"],
        "gmail_thread_id": raw_msg.get("threadId", raw_msg["id"]),
        "sender": headers.get("from", ""),
        "subject": headers.get("subject", ""),
        "date": headers.get("date", ""),
        "body_text": body_text,
        "label_ids": raw_msg.get("labelIds", []),
    }


def get_profile(service: Resource) -> dict:
    """Get current user's profile including email address and current historyId."""
    return service.users().getProfile(userId="me").execute()


def list_messages(
    service: Resource,
    query: str = "",
    max_results: int = 100,
    page_token: Optional[str] = None,
) -> dict:
    """List message summaries matching a query."""
    return (
        service.users()
        .messages()
        .list(
            userId="me",
            q=query,
            maxResults=max_results,
            pageToken=page_token,
        )
        .execute()
    )


def get_message(service: Resource, message_id: str) -> dict:
    """Retrieve full message metadata and payload."""
    return (
        service.users()
        .messages()
        .get(userId="me", id=message_id, format="full")
        .execute()
    )


def list_history(
    service: Resource,
    start_history_id: str,
    page_token: Optional[str] = None,
    max_results: int = 100,
) -> dict:
    """List history records since start_history_id."""
    return (
        service.users()
        .history()
        .list(
            userId="me",
            startHistoryId=start_history_id,
            pageToken=page_token,
            maxResults=max_results,
            historyTypes=["messageAdded"],
        )
        .execute()
    )
