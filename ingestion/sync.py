"""
Backfill and incremental sync orchestrator for Gmail.
Connects ingestion/gmail_client to extractor/pipeline and storage/db.
Features:
- Idempotent 90-day initial backfill with pagination
- Incremental sync via Gmail historyId with timestamp fallback
- Transparent state tracking in sync_state table
- Never modifies, archives, or deletes emails
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
import sqlite3

from config import settings
from extractor.llm_client import GeminiExtractor
from extractor.pipeline import PipelineStats, process_single_email
from ingestion.gmail_client import (
    get_gmail_service,
    get_message,
    get_profile,
    list_history,
    list_messages,
    parse_gmail_message,
)
from storage.db import (
    get_connection,
    get_sync_state,
    is_message_processed,
    update_sync_state,
)

logger = logging.getLogger(__name__)


def build_backfill_query(days: int = 90) -> str:
    """
    Construct a Gmail search query for the backfill window.
    Filters out obvious noise (promotions and social categories) to save API calls.
    """
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y/%m/%d")
    return f"after:{cutoff_date} -category:promotions -category:social"


def run_backfill(
    service,
    extractor: GeminiExtractor,
    conn: sqlite3.Connection,
    days: Optional[int] = None,
    dry_run: bool = False,
    stats: Optional[PipelineStats] = None,
) -> PipelineStats:
    """
    Execute initial backfill for the specified number of days (default: 90).
    Resumable: Skips messages already present in the database.
    Updates sync_state upon completion.
    """
    backfill_days = days or settings.backfill_days
    query = build_backfill_query(backfill_days)
    stats = stats or PipelineStats()

    logger.info(f"Starting Gmail backfill for past {backfill_days} days. Query: '{query}'")

    page_token = None
    total_found = 0

    while True:
        resp = list_messages(service, query=query, max_results=100, page_token=page_token)
        messages_meta = resp.get("messages", [])
        total_found += len(messages_meta)

        for meta in messages_meta:
            msg_id = meta["id"]

            # Fast check: already processed?
            if is_message_processed(conn, msg_id):
                stats.total_emails += 1
                stats.skipped_duplicate += 1
                continue

            try:
                raw_msg = get_message(service, msg_id)
                parsed_email = parse_gmail_message(raw_msg)
                process_single_email(
                    email_fields=parsed_email,
                    extractor=extractor,
                    conn=conn,
                    stats=stats,
                    dry_run=dry_run,
                )
            except Exception as e:
                logger.error(f"Error processing message {msg_id}: {e}")
                stats.errors.append(f"{msg_id}: {str(e)}")

        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    # Get latest historyId to establish incremental sync baseline
    try:
        profile = get_profile(service)
        latest_history_id = profile.get("historyId")
        if not dry_run and latest_history_id:
            update_sync_state(
                conn,
                last_history_id=latest_history_id,
                backfill_done=True,
            )
            logger.info(f"Backfill complete! Established baseline historyId: {latest_history_id}")
    except Exception as e:
        logger.warning(f"Could not fetch profile historyId: {e}")

    return stats


def run_incremental_sync(
    service,
    extractor: GeminiExtractor,
    conn: sqlite3.Connection,
    dry_run: bool = False,
    stats: Optional[PipelineStats] = None,
) -> PipelineStats:
    """
    Run incremental sync:
    1. If backfill not completed, runs backfill first.
    2. Queries Gmail history API for messagesAdded since last_history_id.
    3. If historyId is expired/invalid, falls back to timestamp-based search.
    4. Updates sync_state.
    """
    stats = stats or PipelineStats()
    sync_state = get_sync_state(conn)

    # If backfill hasn't run yet, kick off backfill
    if not sync_state.get("backfill_done"):
        logger.info("Backfill not yet completed. Running initial backfill first...")
        return run_backfill(service, extractor, conn, dry_run=dry_run, stats=stats)

    start_history_id = sync_state.get("last_history_id")
    use_history = bool(start_history_id)
    new_message_ids = set()

    if use_history:
        logger.info(f"Fetching Gmail changes since historyId: {start_history_id}")
        page_token = None
        try:
            while True:
                resp = list_history(service, start_history_id=start_history_id, page_token=page_token)
                histories = resp.get("history", [])
                for record in histories:
                    for added in record.get("messagesAdded", []):
                        msg = added.get("message")
                        if msg and msg.get("id"):
                            new_message_ids.add(msg["id"])

                page_token = resp.get("nextPageToken")
                if not page_token:
                    break
        except Exception as e:
            # 404/expired historyId -> fall back to timestamp query
            logger.warning(f"History API error ({e}). Falling back to timestamp-based sync...")
            use_history = False

    if not use_history:
        last_sync = sync_state.get("last_sync_at")
        if last_sync:
            try:
                dt = datetime.fromisoformat(last_sync)
                cutoff = dt.strftime("%Y/%m/%d")
            except Exception:
                cutoff = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y/%m/%d")
        else:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y/%m/%d")

        query = f"after:{cutoff} -category:promotions -category:social"
        logger.info(f"Running timestamp fallback sync with query: '{query}'")
        resp = list_messages(service, query=query, max_results=100)
        for m in resp.get("messages", []):
            new_message_ids.add(m["id"])

    logger.info(f"Found {len(new_message_ids)} candidate messages for incremental sync.")

    for msg_id in new_message_ids:
        if is_message_processed(conn, msg_id):
            stats.total_emails += 1
            stats.skipped_duplicate += 1
            continue

        try:
            raw_msg = get_message(service, msg_id)
            parsed_email = parse_gmail_message(raw_msg)
            process_single_email(
                email_fields=parsed_email,
                extractor=extractor,
                conn=conn,
                stats=stats,
                dry_run=dry_run,
            )
        except Exception as e:
            logger.error(f"Error processing incremental message {msg_id}: {e}")
            stats.errors.append(f"{msg_id}: {str(e)}")

    # Update sync state with new profile historyId
    try:
        profile = get_profile(service)
        latest_history_id = profile.get("historyId")
        if not dry_run and latest_history_id:
            update_sync_state(conn, last_history_id=latest_history_id)
    except Exception as e:
        logger.warning(f"Failed to update incremental historyId: {e}")

    return stats
