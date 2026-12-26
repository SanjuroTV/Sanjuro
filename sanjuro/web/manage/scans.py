"""Scans from Library's Overview: starting and stopping one, the panel that follows it, and the recent runs.

Viewing needs `library.scan` or `library.edit`, starting `library.scan`; stopping, `scanning.may_stop`.
"""

from datetime import datetime, time

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for

from ...db import get_db, write_transaction
from ...library import scanning, watch
from ...models import utcnow
from .. import times
from ..common import admin_required, manage_bp, scanner_required


def scan_panel_vals():
    """What the Scan panel shows: the active run, else the last one (each a seek or two)."""
    active = scanning.active_run()
    return {
        "run": active or scanning.last_run(),
        "active": active is not None,
        "can_stop": active is not None and active.state == "running" and scanning.may_stop(active, g.principal),
        "now": utcnow(),
    }


def watch_vals(db):
    """The Scan panel's Watch settings and the watcher's last look: one read of `settings` by primary key."""
    config = watch.load(db)
    status = config.status or {}
    try:
        looked_at = datetime.fromisoformat(status["at"]) if status.get("at") else None
    except ValueError:
        looked_at = None
    return {
        "config": config,
        "running": watch.running(),
        "intervals": sorted(watch.INTERVALS),
        "nightly_at": times.server_clock(time(watch.NIGHTLY_HOUR)) + times.zone_suffix(),
        "looked_at": looked_at,
        "changed": status.get("changed") or 0,
        "note": status.get("note"),
    }


@manage_bp.post("/library/scan/watch")
@scanner_required
def scan_watch():
    """Save how often the media folder is watched, and the nightly full scan."""
    chosen = request.form.get("interval", "")
    if chosen != "off" and not (chosen.isdigit() and int(chosen) in watch.INTERVALS):
        abort(400)
    with write_transaction() as db:
        watch.save(db, None if chosen == "off" else int(chosen), request.form.get("nightly") == "1")
    watch.wake()
    if request.headers.get("X-Requested-With") == "fetch":
        # scan.js saved a change as it was made: the status line, to show what's set now.
        return render_template("manage/_scan_watch_status.html", w=watch_vals(get_db()))
    flash("Saved.")
    return redirect(url_for("manage.admin_index") + "#scan")


@manage_bp.get("/library/scan")
@admin_required
def scan_status():
    """The old Scan page: the Scan panel on Library's Overview is it now."""
    return redirect(url_for("manage.admin_index"))


@manage_bp.get("/library/scan/panel")
@admin_required
def scan_panel():
    """The Scan panel alone, for the Overview to refresh while a scan runs."""
    return render_template("manage/_scan_panel.html", **scan_panel_vals())


@manage_bp.get("/library/scan/history")
@scanner_required
def scan_history():
    """The last eight runs, for the panel's History when it's opened: `max(id)`, then a seek each."""
    return render_template("manage/_scan_history.html", history=scanning.recent_runs())


@manage_bp.post("/library/scan")
@scanner_required
def scan_start():
    get_db().rollback()
    try:
        scanning.start(current_app._get_current_object(), g.user.id)
    except scanning.ScanError as error:
        flash(str(error))
    return redirect(url_for("manage.admin_index"))


@manage_bp.post("/library/scan/<int:run_id>/stop")
@scanner_required
def scan_stop(run_id):
    get_db().rollback()
    try:
        stopping = scanning.request_stop(run_id, g.principal)
    except LookupError:
        abort(404)
    except scanning.NotStarter:
        abort(403)
    flash("Stopping the scan after the current file." if stopping else "That scan has already ended.")
    return redirect(url_for("manage.admin_index"))
