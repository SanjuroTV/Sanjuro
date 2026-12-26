"""Library's Overview: what's in the library, the scan panel, and the tools for fixing it up and organizing it."""

from flask import g, render_template, request
from sqlalchemy import func, select, text

from ...auth.permissions import can
from ...db import get_db
from ...library import meta, review, scanning
from ...models import Field, FieldValue, LibraryStats, MediaFile
from ..common import admin_required, manage_bp
from ..admin.site import server_overview
from .scans import scan_panel_vals, watch_vals


def library_counts(db):
    """Totals for the Manage page. Each is a stored total or a range bounded by an equality."""
    # Pinned to the `listed` index: on a small table SQLite would otherwise read every row.
    series, episodes = db.execute(
        text("SELECT count(*), coalesce(sum(visible_episodes), 0) FROM series INDEXED BY ix_series_added WHERE listed = 1")
    ).one()

    def files(status):
        return db.scalar(select(func.count()).select_from(MediaFile).where(MediaFile.status == status))

    return {
        "playable": db.scalar(select(LibraryStats.visible_videos).where(LibraryStats.id == 1)) or 0,
        "movies": db.scalar(
            select(FieldValue.video_count)
            .join(Field, Field.id == FieldValue.field_id)
            .where(Field.key == meta.KIND_FIELD, FieldValue.value == "movie")
        )
        or 0,
        "series": series,
        "episodes": episodes,
        "missing": files("missing"),
        "unplayable": files("unplayable"),
        # Kept as groups change (`library.review`): one row.
        "review": review.total(db),
    }


@manage_bp.get("/library")
@admin_required
def admin_index():
    """Library's Overview: the status, the Scan panel (with its history on request), Fix up and Organize, and for
    admins who can get in and how the server is set up."""
    db = get_db()
    scan = scan_panel_vals()
    done = request.args.get("done", type=int)
    run = scan["run"]
    show_history = request.args.get("history") == "1" and can(g.principal, "library.scan")
    return render_template(
        "manage/index.html",
        counts=library_counts(db),
        **scan,
        # `?done=<id>`: the page the panel reloads to when that scan ends, so it can say how it went.
        just_done=run is not None and not scan["active"] and run.id == done,
        history=scanning.recent_runs() if show_history else None,
        watching=watch_vals(db) if can(g.principal, "library.scan") else None,
        admin=server_overview(db) if g.principal.is_superuser else None,
    )
