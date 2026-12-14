"""
Flask application factory for the Job Application Tracker dashboard.
"""

import json
import os
from datetime import datetime
from typing import Optional

from flask import Flask, g

from config import resolve_project_path, settings
from setup_db import init_db
from storage.db import get_connection


STATUS_META = {
    "application_received": {"label": "Applied", "tone": "info"},
    "assessment": {"label": "Assessment", "tone": "purple"},
    "interview_invite": {"label": "Interview Invite", "tone": "warning"},
    "interview_followup": {"label": "Interview Follow-up", "tone": "warning"},
    "offer": {"label": "Offer", "tone": "success"},
    "rejection": {"label": "Rejected", "tone": "danger"},
    "recruiter_outreach": {"label": "Recruiter Outreach", "tone": "neutral"},
    "status_update_other": {"label": "Status Update", "tone": "neutral"},
    "irrelevant": {"label": "Irrelevant", "tone": "muted"},
}


def get_db():
    """Get or create a per-request SQLite connection."""
    if "db" not in g:
        from flask import current_app

        db_path = current_app.config.get("DB_PATH")
        g.db = get_connection(db_path)
    return g.db


def close_db(e=None):
    """Close the per-request SQLite connection."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _status_label(status: Optional[str]) -> str:
    if not status:
        return "Unknown"
    return STATUS_META.get(status, {}).get("label", status.replace("_", " ").title())


def _status_tone(status: Optional[str]) -> str:
    if not status:
        return "neutral"
    return STATUS_META.get(status, {}).get("tone", "neutral")


def _parse_links(raw_links: Optional[str]) -> list[str]:
    """Safely parse JSON relevant_links and allow only http/https URLs."""
    if not raw_links:
        return []
    try:
        links = json.loads(raw_links) if isinstance(raw_links, str) else raw_links
        if not isinstance(links, list):
            return []
        return [
            u
            for u in links
            if isinstance(u, str) and (u.startswith("https://") or u.startswith("http://"))
        ]
    except Exception:
        return []


def _parse_json(raw_json: Optional[str]) -> dict:
    """Safely parse extracted_data JSON string."""
    if not raw_json:
        return {}
    if isinstance(raw_json, dict):
        return raw_json
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _short_date(value: Optional[str]) -> str:
    """Format an ISO timestamp or date string concisely for display."""
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(value)[:22]


def create_app(db_path: Optional[str] = None, test_config: Optional[dict] = None) -> Flask:
    """Create and configure the Flask app."""
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )

    resolved_db = resolve_project_path(db_path or settings.db_path)
    app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", "dev-local-job-tracker-key")
    app.config["DB_PATH"] = resolved_db

    if test_config:
        app.config.update(test_config)

    # Ensure schema and migrations exist on startup (skip if :memory:)
    if app.config["DB_PATH"] != ":memory:":
        init_db(app.config["DB_PATH"], quiet=True)

    app.teardown_appcontext(close_db)

    # Register template filters & globals
    app.jinja_env.filters["status_label"] = _status_label
    app.jinja_env.filters["status_tone"] = _status_tone
    app.jinja_env.filters["parse_links"] = _parse_links
    app.jinja_env.filters["parse_json"] = _parse_json
    app.jinja_env.filters["short_date"] = _short_date

    app.jinja_env.globals["STATUS_META"] = STATUS_META

    from ui.routes import bp

    app.register_blueprint(bp)

    return app
