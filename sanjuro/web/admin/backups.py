"""Backup & restore pages. Superusers only; the work happens in `sanjuro.backup`."""

from flask import abort, current_app, flash, g, redirect, render_template, request, send_file, url_for

from ... import backup
from ...backup import jobs
from ...backup.restore import Backup, BackupError, PasswordNeeded, overview
from ...db import get_db
from ...plugin_host import directory, registry, restoring, state as plugin_state
from ..common import admin_bp, superuser_required

# What a backup holds, in plain words. No counts: those would read whole tables on every view.
DESCRIPTIONS = {
    "settings": "Sign-up, the default role, roles and their permissions, and the schedule",
    "users": "Accounts, with their password hashes, roles, profiles and their preferences",
    "api_keys": "None: plugins keep their keys in their own parts",
    "metadata": "Every video’s metadata with its field values, fields, genres, series and chosen images",
    "thumbnails": "Card and header stills",
    "subtitles": "Subtitle files imported from beside videos, tracks taken out of them, and generated captions",
    "import_rules": "Rules that set fields from folder and file names",
    "library_collections": "Shelves and sets, and the rows of Home, Movies and Series",
    "personal_collections": "Everyone’s playlists",
    "watch_history": "Resume points, watched flags and My Lists",
}
MAX_PASSWORD = 1024


def _plugins_included():
    """Each installed plugin's part, as it describes it."""
    return [
        (p.label, p.backup.what[:1].upper() + p.backup.what[1:])
        for name, p in registry.available().items()
        if p.backup is not None and plugin_state.installed(name)
    ]


def _remade():
    """What a backup leaves out because Sanjuro makes it again: the core's, then each installed plugin's."""
    plugins = [p.backup.remade for name, p in registry.available().items() if p.backup is not None and p.backup.remade and plugin_state.installed(name)]
    return ", ".join(["featured picks", *plugins])


def _page(error=None, status=200):
    active = jobs.active_run()
    waiting = request.args.get("wait", type=int)
    finished = jobs.get_run(waiting) if waiting and (active is None or active.id != waiting) else None
    app = current_app._get_current_object()
    return render_template(
        "admin/backup.html",
        active=active,
        finished=finished if finished is not None and finished.kind == "export" else None,
        latest=jobs.latest_export(),
        safety=jobs.safety_backup(),
        last_restore=jobs.last_restore(),
        waiting=jobs.waiting_uploads(app),
        included=[(backup.LABELS[name], DESCRIPTIONS[name]) for name in backup.NAMES] + _plugins_included(),
        remade=_remade(),
        without_code=[plugin_state.label(name) for name in plugin_state.without_code()],
        error=error,
    ), status


@admin_bp.get("/admin/backup")
@superuser_required
def backup_page():
    return _page()


@admin_bp.post("/admin/backup/export")
@superuser_required
def backup_export():
    password = request.form.get("password", "")[:MAX_PASSWORD] or None
    try:
        run_id = jobs.start_export(current_app._get_current_object(), g.user.id, source=request.host, password=password)
    except jobs.JobError as error:
        return _page(str(error), 409)
    return redirect(url_for("admin.backup_page", wait=run_id))


@admin_bp.get("/admin/backup/download")
@superuser_required
def backup_download():
    latest = jobs.latest_export()
    if latest is None:
        abort(404)
    return send_file(latest[0], as_attachment=True, download_name=latest[0].name, mimetype="application/zip")


@admin_bp.get("/admin/backup/download/before-restore")
@superuser_required
def backup_download_safety():
    found = jobs.safety_backup()
    if found is None:
        abort(404)
    return send_file(found[0], as_attachment=True, download_name=found[0].name, mimetype="application/zip")


@admin_bp.post("/admin/backup/upload")
@superuser_required
def backup_upload():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return _page("Choose a backup file.", 400)
    try:
        token, found = jobs.save_upload(current_app._get_current_object(), upload, upload.filename)
    except BackupError as error:
        return _page(str(error), 400)
    if found is not None:
        found.close()
    return redirect(url_for("admin.backup_restore", token=token, name=upload.filename))


def _locked(token, name, error=None, status=200):
    return render_template("admin/backup_restore.html", token=token, name=name, locked=True, error=error), status


@admin_bp.route("/admin/backup/restore/<token>", methods=["GET", "POST"])
@superuser_required
def backup_restore(token):
    app = current_app._get_current_object()
    name = request.values.get("name") or "backup.zip"
    if request.method == "POST":
        if request.form.get("confirm") != "replace":
            flash("Tick the box to confirm that this replaces this server’s data.")
            return redirect(url_for("admin.backup_restore", token=token, name=name))
        try:
            run_id = jobs.start_restore(app, g.user.id, token, plugins=restoring.approved(request.form))
        except jobs.JobError as error:
            flash(str(error))
            return redirect(url_for("admin.backup_restore", token=token, name=name))
        return redirect(url_for("admin.backup_run", run_id=run_id))
    path = jobs.upload_path(app, token)
    if path is None:
        flash("That upload is gone. Upload the backup again.")
        return redirect(url_for("admin.backup_page"))
    try:
        found = Backup(path, name)
    except PasswordNeeded:
        return _locked(token, name)
    except BackupError as error:
        path.unlink(missing_ok=True)
        return _page(str(error), 400)
    try:
        sections = overview(found, get_db())
        needs = restoring.review(get_db(), found)
    finally:
        found.close()
    return render_template(
        "admin/backup_restore.html",
        token=token,
        name=name,
        locked=False,
        size=path.stat().st_size,
        manifest=found.manifest,
        sections=sections,
        needs=needs,
        active=jobs.active_run(),
    )


@admin_bp.post("/admin/backup/restore/<token>/plugins")
@superuser_required
def backup_plugins(token):
    """Ask for the list of plugins again, to download those the backup has."""
    get_db().rollback()
    directory.refresh()  # the page says how it went
    return redirect(url_for("admin.backup_restore", token=token, name=request.form.get("name") or "backup.zip"))


@admin_bp.post("/admin/backup/restore/<token>/unlock")
@superuser_required
def backup_unlock(token):
    name = request.form.get("name") or "backup.zip"
    password = request.form.get("password", "")[:MAX_PASSWORD]
    if not password:
        return _locked(token, name, "Type the backup’s password.", 400)
    try:
        jobs.unlock(current_app._get_current_object(), token, password, name)
    except PasswordNeeded as error:
        return _locked(token, name, str(error), 400)
    except BackupError as error:
        return _page(str(error), 400)
    return redirect(url_for("admin.backup_restore", token=token, name=name))


@admin_bp.post("/admin/backup/restore/<token>/cancel")
@superuser_required
def backup_cancel(token):
    path = jobs.upload_path(current_app._get_current_object(), token)
    if path is not None:
        path.unlink(missing_ok=True)
    return redirect(url_for("admin.backup_page"))


@admin_bp.get("/admin/backup/runs/<int:run_id>")
@superuser_required
def backup_run(run_id):
    run = jobs.get_run(run_id)
    if run is None or run.kind != "restore":
        abort(404)
    kept = jobs.UPLOAD_NAME.match(run.file or "") if not run.active else None
    token = kept[1] if kept and jobs.upload_path(current_app, kept[1]) else None  # when a plugin couldn't be downloaded
    return render_template("admin/backup_run.html", run=run, kept=token, safety=jobs.safety_backup())
