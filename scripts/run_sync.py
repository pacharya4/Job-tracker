#!/usr/bin/env python3
"""
CLI entry point for running the email sync pipeline.

Usage:
    python scripts/run_sync.py --sample          # Run against sample emails (needs GEMINI_API_KEY)
    python scripts/run_sync.py --sample --dry-run # Dry run (no DB writes, still calls LLM)
    python scripts/run_sync.py --backfill         # Gmail 90-day backfill (Phase 3)
    python scripts/run_sync.py                    # Incremental Gmail sync (Phase 3)
"""

import argparse
import json
import logging
import sys
from pathlib import Path

# Add project root to Python path
PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from config import settings


def setup_logging(verbose: bool = False) -> None:
    """Configure logging."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def run_sample_pipeline(dry_run: bool = False) -> None:
    """Run the pipeline against sample emails."""
    from extractor.llm_client import GeminiExtractor
    from extractor.pipeline import run_pipeline_on_samples
    from storage.db import get_connection

    # Load sample emails
    sample_path = PROJECT_DIR / "tests" / "sample_emails" / "all_samples.json"
    if not sample_path.exists():
        print(f"ERROR: Sample emails not found at {sample_path}", file=sys.stderr)
        sys.exit(1)

    emails = json.loads(sample_path.read_text())
    print(f"\n📧 Loaded {len(emails)} sample emails")

    # Initialize extractor
    print(f"🤖 Initializing Gemini extractor (model: {settings.gemini_model})")
    try:
        extractor = GeminiExtractor()
    except ValueError as e:
        print(f"\n❌ {e}", file=sys.stderr)
        print("   Set GEMINI_API_KEY in .env file first.", file=sys.stderr)
        sys.exit(1)

    # Initialize DB connection
    conn = None
    if not dry_run:
        from setup_db import init_db
        init_db(settings.db_path)
        conn = get_connection()
        print(f"💾 Database: {settings.db_path}")
    else:
        print("🔍 DRY RUN — no database writes")

    print(f"⚙️  Confidence threshold: {settings.confidence_threshold}")
    print(f"\n{'='*70}")

    # Run pipeline
    results, stats = run_pipeline_on_samples(
        sample_emails=emails,
        extractor=extractor,
        conn=conn,
        dry_run=dry_run,
    )

    # Print results table
    print(f"\n{'='*70}")
    print(f"{'EMAIL ID':<35} {'ACTION':<10} {'CATEGORY':<22} {'COMPANY':<20} {'CONF':>5}")
    print(f"{'-'*35} {'-'*10} {'-'*22} {'-'*20} {'-'*5}")

    for r in results:
        action = r.get("action", "?")
        category = r.get("category", r.get("reason", "")[:22])
        company = r.get("company", "")
        confidence = r.get("confidence")
        conf_str = f"{confidence:.2f}" if confidence is not None else "-"
        review = " ⚠️" if r.get("needs_review") else ""

        # Truncate long values
        msg_id = r["gmail_message_id"][:33]
        category = (category or "")[:22]
        company = (company or "")[:20]

        print(f"{msg_id:<35} {action:<10} {category:<22} {company:<20} {conf_str:>5}{review}")

    # Print summary
    print(f"\n{'='*70}")
    print("📊 Pipeline Summary:")
    print(f"   Total emails:          {stats.total_emails}")
    print(f"   Skipped (duplicate):   {stats.skipped_duplicate}")
    print(f"   Skipped (pre-filter):  {stats.skipped_prefilter}")
    print(f"   Sent to LLM:          {stats.sent_to_llm}")
    print(f"   Extraction success:    {stats.extraction_success}")
    print(f"   Extraction errors:     {stats.extraction_error}")
    print(f"   New applications:      {stats.new_applications}")
    print(f"   Updated applications:  {stats.updated_applications}")
    print(f"   Needs review:          {stats.needs_review}")

    # Print token usage
    usage = extractor.get_usage_summary()
    print(f"\n💰 Token Usage:")
    print(f"   Total API calls:       {usage['total_calls']}")
    print(f"   Input tokens:          {usage['total_input_tokens']:,}")
    print(f"   Output tokens:         {usage['total_output_tokens']:,}")
    print(f"   Total tokens:          {usage['total_tokens']:,}")

    if stats.errors:
        print(f"\n❌ Errors:")
        for err in stats.errors:
            print(f"   - {err}")

    # Cleanup
    if conn:
        conn.close()

    print(f"\n✅ Pipeline run complete!")

    # Return exit code based on errors
    if stats.extraction_error > 0:
        sys.exit(1)


def run_live_sync(is_backfill: bool = False, days: int = 90, dry_run: bool = False) -> None:
    """Run live Gmail sync (backfill or incremental)."""
    from extractor.llm_client import GeminiExtractor
    from ingestion.gmail_client import get_gmail_service
    from ingestion.sync import run_backfill, run_incremental_sync
    from storage.db import get_connection
    from setup_db import init_db

    mode = f"90-day Backfill" if is_backfill else "Incremental Sync"
    print(f"\n📬 Starting Gmail {mode}...")

    # Authenticate Gmail API
    try:
        service = get_gmail_service()
    except FileNotFoundError as e:
        print(f"\n❌ {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"\n❌ Failed to authenticate Gmail API: {e}", file=sys.stderr)
        sys.exit(1)

    # Initialize Gemini Extractor
    try:
        extractor = GeminiExtractor()
    except ValueError as e:
        print(f"\n❌ {e}", file=sys.stderr)
        print("   Set GEMINI_API_KEY in .env file first.", file=sys.stderr)
        sys.exit(1)

    # DB connection
    init_db(settings.db_path)
    conn = get_connection()

    try:
        if is_backfill:
            stats = run_backfill(service, extractor, conn, days=days, dry_run=dry_run)
        else:
            stats = run_incremental_sync(service, extractor, conn, dry_run=dry_run)

        # Print summary
        print(f"\n{'='*70}")
        print(f"📊 Gmail {mode} Summary:")
        print(f"   Total emails checked:  {stats.total_emails}")
        print(f"   Skipped (duplicate):   {stats.skipped_duplicate}")
        print(f"   Skipped (pre-filter):  {stats.skipped_prefilter}")
        print(f"   Sent to LLM:          {stats.sent_to_llm}")
        print(f"   Extraction success:    {stats.extraction_success}")
        print(f"   Extraction errors:     {stats.extraction_error}")
        print(f"   New applications:      {stats.new_applications}")
        print(f"   Updated applications:  {stats.updated_applications}")
        print(f"   Needs review:          {stats.needs_review}")

        usage = extractor.get_usage_summary()
        print(f"\n💰 Token Usage:")
        print(f"   Total API calls:       {usage['total_calls']}")
        print(f"   Total tokens:          {usage['total_tokens']:,}")

        if stats.errors:
            print(f"\n❌ Errors during sync:")
            for err in stats.errors:
                print(f"   - {err}")
    finally:
        conn.close()

    print(f"\n✅ {mode} complete!")


def main():
    parser = argparse.ArgumentParser(
        description="Job Application Tracker — Email Sync Pipeline"
    )
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Run against sample email dataset (tests/sample_emails/)",
    )
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Run 90-day Gmail backfill",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=90,
        help="Number of days for backfill (default: 90)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Don't write to database",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable debug logging",
    )

    args = parser.parse_args()
    setup_logging(args.verbose)

    if args.sample:
        run_sample_pipeline(dry_run=args.dry_run)
    elif args.backfill:
        run_live_sync(is_backfill=True, days=args.days, dry_run=args.dry_run)
    else:
        run_live_sync(is_backfill=False, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
