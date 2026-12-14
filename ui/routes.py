"""
Flask routes for the Job Application Tracker dashboard.
Supports both full-page requests and lightweight partial updates for interactive drawers/filters.
"""

import logging
from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from config import settings
from storage.db import (
    ALLOWED_EDIT_FIELDS,
    get_all_applications,
    get_application_by_id,
    get_application_edits,
    get_application_events,
    get_needs_review_applications,
    get_pipeline_counts,
    get_recent_events,
    get_sync_state,
    manual_edit_application,
    resolve_review_application,
    unlock_application,
)
from ui.app import STATUS_META, get_db

logger = logging.getLogger(__name__)

bp = Blueprint("tracker", __name__)


def _is_partial_request() -> bool:
    """Return True if called via htmx or our progressive-enhancement fetch helper."""
    return bool(
        request.headers.get("HX-Request")
        or request.headers.get("X-Requested-With") == "fetch"
    )


@bp.route("/health")
def health():
    """Health check endpoint."""
    return jsonify({"status": "ok"})


@bp.route("/")
def dashboard():
    """Main application pipeline dashboard."""
    conn = get_db()
    status_filter = request.args.get("status", "").strip() or None
    search = request.args.get("q", "").strip() or None

    apps = get_all_applications(
        conn,
        status_filter=status_filter,
        search=search,
        exclude_irrelevant=(status_filter is None),
    )
    counts = get_pipeline_counts(conn)
    sync_state = get_sync_state(conn)

    return render_template(
        "dashboard.html",
        applications=apps,
        counts=counts,
        sync_state=sync_state,
        status_filter=status_filter or "",
        search=search or "",
        status_choices=list(STATUS_META.items()),
    )


@bp.route("/applications/table")
def applications_table_partial():
    """Partial HTML for live search & status filtering."""
    conn = get_db()
    status_filter = request.args.get("status", "").strip() or None
    search = request.args.get("q", "").strip() or None

    apps = get_all_applications(
        conn,
        status_filter=status_filter,
        search=search,
        exclude_irrelevant=(status_filter is None),
    )
    return render_template("partials/app_table.html", applications=apps)


@bp.route("/applications/<int:app_id>")
def application_detail(app_id: int):
    """Full application detail, manual edit form, and evidence timeline."""
    conn = get_db()
    app_row = get_application_by_id(conn, app_id)
    if not app_row:
        flash("Application not found.", "error")
        return redirect(url_for("tracker.dashboard"))

    events = get_application_events(conn, app_id)
    edits = get_application_edits(conn, app_id)
    locked_fields = {e["field_name"] for e in edits} if app_row.get("manual_lock") else set()
    counts = get_pipeline_counts(conn)

    return render_template(
        "detail.html",
        app=app_row,
        events=events,
        edits=edits,
        locked_fields=locked_fields,
        counts=counts,
        status_choices=list(STATUS_META.items()),
    )


@bp.route("/applications/<int:app_id>/evidence")
def application_evidence_partial(app_id: int):
    """Evidence drawer partial showing exact email snippets and reasoning."""
    conn = get_db()
    app_row = get_application_by_id(conn, app_id)
    if not app_row:
        return "<div class='empty-state'><p>Application not found.</p></div>", 404

    events = get_application_events(conn, app_id)
    edits = get_application_edits(conn, app_id)

    return render_template(
        "partials/evidence_drawer.html",
        app=app_row,
        events=events,
        edits=edits,
    )


@bp.route("/applications/<int:app_id>/edit", methods=["POST"])
def edit_application(app_id: int):
    """Manually edit application fields and lock them against future sync overwrites."""
    conn = get_db()
    app_row = get_application_by_id(conn, app_id)
    if not app_row:
        flash("Application not found.", "error")
        return redirect(url_for("tracker.dashboard"))

    edited_count = 0
    for field in ALLOWED_EDIT_FIELDS:
        if field in request.form:
            raw_val = request.form.get(field, "").strip()
            new_val = raw_val if raw_val != "" else None
            old_val = app_row.get(field)
            if (old_val or None) != new_val:
                manual_edit_application(conn, app_id, field, new_val)
                edited_count += 1

    if edited_count > 0:
        flash(
            f"Saved {edited_count} manual edit(s). Edited fields are now locked against future syncs.",
            "success",
        )
    else:
        flash("No changes detected.", "info")

    return redirect(url_for("tracker.application_detail", app_id=app_id))


@bp.route("/applications/<int:app_id>/unlock", methods=["POST"])
def unlock_application_route(app_id: int):
    """Clear manual_lock on an application."""
    conn = get_db()
    if unlock_application(conn, app_id):
        flash("Application unlocked. Future syncs can update fields again.", "success")
    else:
        flash("Application not found.", "error")
    return redirect(url_for("tracker.application_detail", app_id=app_id))


@bp.route("/review")
def review_queue():
    """Needs Review queue with approve, fix, merge, and dismiss actions."""
    conn = get_db()
    review_items = get_needs_review_applications(conn)
    all_apps = get_all_applications(conn, exclude_irrelevant=True)
    counts = get_pipeline_counts(conn)

    # Attach events for each review item so user sees evidence directly in queue
    items_with_events = []
    for item in review_items:
        events = get_application_events(conn, item["id"])
        merge_candidates = [a for a in all_apps if a["id"] != item["id"]]
        items_with_events.append(
            {
                "app": item,
                "events": events,
                "merge_candidates": merge_candidates,
            }
        )

    return render_template(
        "review_queue.html",
        items=items_with_events,
        counts=counts,
        status_choices=list(STATUS_META.items()),
    )


@bp.route("/review/<int:app_id>/resolve", methods=["POST"])
def resolve_review(app_id: int):
    """Resolve an item in the needs_review queue."""
    conn = get_db()
    action = request.form.get("action", "").strip()

    if action == "approve":
        ok = resolve_review_application(conn, app_id, action="approve")
        msg = "Approved and moved to pipeline."
    elif action == "fix":
        fix_fields = {}
        for field in ("company", "role", "status", "job_id", "location"):
            if field in request.form:
                val = request.form.get(field, "").strip()
                if val:
                    fix_fields[field] = val
        ok = resolve_review_application(conn, app_id, action="fix", **fix_fields)
        msg = "Fixed, locked, and cleared from review queue."
    elif action == "merge":
        target_raw = request.form.get("target_application_id", "").strip()
        try:
            target_id = int(target_raw)
        except ValueError:
            target_id = None
        if not target_id:
            if _is_partial_request():
                return jsonify({"ok": False, "error": "Select a target application to merge into."}), 400
            flash("Please select a target application to merge into.", "error")
            return redirect(url_for("tracker.review_queue"))
        ok = resolve_review_application(
            conn, app_id, action="merge", target_application_id=target_id
        )
        msg = f"Merged events into application #{target_id}."
    elif action == "dismiss":
        ok = resolve_review_application(conn, app_id, action="dismiss")
        msg = "Dismissed as irrelevant."
    else:
        if _is_partial_request():
            return jsonify({"ok": False, "error": f"Unknown action: {action}"}), 400
        flash(f"Unknown review action: {action}", "error")
        return redirect(url_for("tracker.review_queue"))

    if not ok:
        if _is_partial_request():
            return jsonify({"ok": False, "error": "Could not resolve application."}), 404
        flash("Application not found or could not be resolved.", "error")
        return redirect(url_for("tracker.review_queue"))

    if _is_partial_request():
        remaining = len(get_needs_review_applications(conn))
        return jsonify({"ok": True, "message": msg, "remaining": remaining})

    flash(msg, "success")
    return redirect(url_for("tracker.review_queue"))


@bp.route("/activity")
def activity_log():
    """Recent email ingestion events and token usage log."""
    conn = get_db()
    events = get_recent_events(conn, limit=100)
    counts = get_pipeline_counts(conn)
    sync_state = get_sync_state(conn)

    return render_template(
        "activity.html",
        events=events,
        counts=counts,
        sync_state=sync_state,
    )


@bp.route("/sync", methods=["POST"])
def trigger_sync():
    """Run an on-demand incremental Gmail sync."""
    conn = get_db()
    try:
        from extractor.llm_client import GeminiExtractor
        from ingestion.gmail_client import get_gmail_service
        from ingestion.sync import run_incremental_sync

        service = get_gmail_service()
        extractor = GeminiExtractor()
        stats = run_incremental_sync(service, extractor, conn)
        flash(
            f"Sync complete: checked {stats.total_emails} email(s), "
            f"{stats.new_applications} new, {stats.updated_applications} updated, "
            f"{stats.skipped_prefilter} filtered, {stats.needs_review} need review.",
            "success",
        )
    except FileNotFoundError as e:
        flash(str(e), "error")
    except ValueError as e:
        flash(str(e), "error")
    except Exception as e:
        logger.exception("On-demand sync failed")
        flash(f"Sync failed: {e}", "error")

    next_url = request.form.get("next") or url_for("tracker.dashboard")
    return redirect(next_url)
