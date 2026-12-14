#!/usr/bin/env python3
"""
CLI entry point for the Job Application Tracker web dashboard.

Usage:
    python scripts/run_ui.py
    python scripts/run_ui.py --port 5050 --debug
"""

import argparse
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from config import settings
from ui.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Job Application Tracker — Web Dashboard"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=settings.flask_port,
        help=f"Port to listen on (default: {settings.flask_port})",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host to bind (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        default=settings.flask_debug,
        help="Enable Flask debug mode",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLite database path",
    )

    args = parser.parse_args()
    app = create_app(db_path=args.db)

    print(f"\n🚀 Job Application Tracker Dashboard")
    print(f"   URL:      http://{args.host}:{args.port}")
    print(f"   Database: {app.config['DB_PATH']}")
    print("   Press Ctrl+C to stop.\n")

    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
