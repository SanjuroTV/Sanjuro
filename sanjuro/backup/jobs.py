"""Backup exports and restores, run in a background thread like scans.

Each has a `backup_runs` row with its state and progress, so every server
process can show it. The unique `active` column allows one at a time, and a
restore also waits for scans and background edits, and they for it (`runs.BLOCKED_BY`).

Files live in `DATA_DIR/backups/`: the latest export (`sanjuro-backup-*.zip`;
older ones are removed when a new one is made), uploads waiting to be
restored (`upload-<token>.zip`, removed after restoring or after a day), and
the backup a restore makes of this server first (`before-restore-*.zip`, kept
until the next restore).

While a restore runs, there's an outage (`outage`, which every process reads again when
its run is claimed and when it ends): pages answer 503 and services skip their turns.
"""

import re
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import helper, runs, welcome
from ..db import engine, write_transaction
from ..library import scanning
from ..models import BackupRun, User, utcnow
from ..plugin_host import restoring, state as plugin_state
from ..plugin_host.lifecycle import PluginError
from . import LABELS, NAMES
from .export import export_order, write_backup
from .replace import FINISH, MATCH, replace
from .restore import AFTER_FILES, BEFORE_FILES, Backup, BackupError, PasswordNeeded, describe

UPLOAD_TTL = timedelta(days=1)
# The step that writes or loads the plugins' sections, after the core's.
PLUGINS = "plugins"
# The step that downloads the plugins the backup has and this server doesn't.
DOWNLOAD = "download"
# How the outcome of a plugin that was left out is named, before the plugin's own name.
LEFT_OUT = "left-out:"
REPORT_EVERY_S = 1.0
# How many of the newest runs to look through for the last restore.
RECENT = 20
EXPORT_NAME = re.compile(r"sanjuro-backup-[0-9-]+\.zip\Z")
UPLOAD_NAME = re.compile(r"upload-([0-9a-f]{32})\.zip\Z")
SAFETY_NAME = re.compile(r"before-restore-[0-9-]+\.zip\Z")
SAFETY = "safety"
# The steps that aren't a section: to come, happening, done.
WORDS = {
    DOWNLOAD: ("Download plugins", "Downloading plugins…", "Plugins downloaded"),
    SAFETY: ("Back up server", "Backing up server…", "Server backed up"),
    MATCH: ("Match media", "Matching media…", "Media matched"),
    FINISH: ("Finish up", "Finishing up…", "All done!"),
}


class JobError(Exception):
    pass


@dataclass(frozen=True)
class RunStatus:
    id: int
    kind: str
    state: str
    active: bool
    started_at: datetime
    finished_at: datetime | None
    steps: list
    file: str | None
    result: list | None
    error: str | None


def backups_dir(app=None):
    folder = Path((app or current_app).config["DATA_DIR"]) / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _files(app):
    """What's in that folder. It isn't made for this, so pages that look can be read when the disk is full."""
    folder = Path((app or current_app).config["DATA_DIR"]) / "backups"
    return list(folder.iterdir()) if folder.is_dir() else []


def _words(kind, name):
    """A step's text to come, happening and done, or None for one this version doesn't have. A restore's sections are "loaded", not
    "restored": nothing here is replaced before its last step."""
    if name in WORDS:
        return WORDS[name]
    what = "Plugins’ data" if name == PLUGINS else LABELS.get(name)
    if what is None:
        return None
    it = what[0].lower() + what[1:]
    return (f"Save {it}", f"Saving {it}…", f"{what} saved") if kind == "export" else (f"Load {it}", f"Loading {it}…", f"{what} loaded")


def _worded(run):
    """A run's steps with their texts (`label`). The one a run stopped at is still to come."""
    found = []
    for step in run.steps or []:
        state = "todo" if step["state"] == "now" and run.active is None else step["state"]
        words = _words(run.kind, step["name"])
        label = words[("todo", "now", "done").index(state)] if words else step.get("label", step["name"])
        found.append({**step, "state": state, "label": label})
    return found


def _status(run):
    return RunStatus(
        id=run.id,
        kind=run.kind,
        state=run.state,
        active=run.active is not None,
        started_at=run.started_at,
        finished_at=run.finished_at,
        steps=_worded(run),
        file=run.file,
        result=run.result,
        error=run.error,
    )


def reap_stale():
    """Mark a running job that stopped reporting as interrupted, freeing the slot."""
    runs.reap_stale(BackupRun)


def active_run():
    reap_stale()
    with Session(engine()) as read:
        run_id = runs.active_id(read, BackupRun)
        return _status(read.get(BackupRun, run_id)) if run_id is not None else None


def running_id():
    """The id of the backup or restore running now, or None: one seek."""
    with Session(engine()) as read:
        return runs.active_id(read, BackupRun)


def get_run(run_id):
    with Session(engine()) as read:
        run = read.get(BackupRun, run_id)
        return _status(run) if run is not None else None


def last_restore():
    """The newest restore that ran, among the last few runs: `max(id)`, then a primary-key read each. Or None."""
    with Session(engine()) as read:
        newest = read.scalar(select(func.max(BackupRun.id))) or 0
        for run_id in range(newest, max(newest - RECENT, 0), -1):
            run = read.get(BackupRun, run_id)
            if run is not None and run.kind == "restore" and run.active is None:
                return _status(run)
    return None


def _newest(app, pattern):
    files = [p for p in _files(app) if pattern.match(p.name)]
    if not files:
        return None
    newest = max(files, key=lambda p: p.stat().st_mtime)
    stat = newest.stat()
    return newest, stat.st_size, datetime.fromtimestamp(stat.st_mtime, UTC).replace(tzinfo=None)


def latest_export(app=None):
    """`(path, size, modified)` of the newest export file, or None."""
    return _newest(app, EXPORT_NAME)


def safety_backup(app=None):
    """`(path, size, modified)` of the backup the last restore made of this server first, or None."""
    return _newest(app, SAFETY_NAME)


class SetUp(JobError):
    """Someone else set this new server up meanwhile."""


def _no_accounts(db):
    """A new server's restore replaces nothing, so it needs no admin, as long as there still are no accounts:
    `max(users.id)`, one seek, under the claim's write lock."""
    if db.scalar(select(func.max(User.id))) is not None:
        raise SetUp("This server has been set up.")


def _claim(kind, user_id, names, file=None, check=None):
    """Claim a run, showing its steps (`names`) from the start, the first as under way. `check(db)` can refuse it, in
    the same transaction."""
    steps = _steps(kind, names)

    def values(db):
        if check is not None:
            check(db)
        return {"kind": kind, "started_by": user_id, "steps": steps, "file": file}

    try:
        return runs.claim(kind, "A backup or restore is already running.", values)
    except runs.Busy as error:
        raise JobError(str(error)) from None


def _steps(kind, names):
    """Steps as they're stored. Pages word them by their state (`_worded`); the `label` is for 0.2.4 and older, which show it as it is."""
    return [{"name": name, "label": _words(kind, name)[0], "state": "todo" if n else "now", "detail": ""} for n, name in enumerate(names)]


class _Progress:
    """Writes a run's steps and heartbeat, at most once a second unless a step changes."""

    def __init__(self, run_id, kind, names):
        self.run_id = run_id
        self.steps = _steps(kind, names)
        self.last = 0.0
        # This server's database, also while a restore works in its staging library's app.
        self.engine = engine().execution_options(sqlite_immediate=True)

    def __call__(self, section, detail):
        changed = False
        for step in self.steps:
            if section is None or (step["state"] == "now" and step["name"] != section):
                changed |= step["state"] != "done"
                step["state"] = "done"
            if step["name"] == section:
                state = "done" if detail == "done" else "now"
                changed |= step["state"] != state
                step["state"] = state
                if detail and detail != "done":
                    step["detail"] = detail
        if changed or time.monotonic() - self.last >= REPORT_EVERY_S:
            with Session(self.engine) as db, db.begin():
                run = db.get(BackupRun, self.run_id)
                run.steps = [dict(step) for step in self.steps]
                run.heartbeat_at = utcnow()
            self.last = time.monotonic()


def _finish(run_id, *, error=None, result=None, file=None):
    with write_transaction() as db:
        run = db.get(BackupRun, run_id)
        if not runs.end(run, "failed" if error else "finished", error):
            return
        if result is not None:
            run.result = result
        if file is not None:
            run.file = file


def _export_steps():
    return export_order() + [PLUGINS]


def _restore_steps(fresh=False, files=()):
    """In the order `replace` does them: subtitles once the files are matched."""
    first = ([DOWNLOAD] if files else []) + ([] if fresh else [SAFETY])
    return first + [n for n in BEFORE_FILES if n != "subtitles"] + [MATCH, "subtitles", *AFTER_FILES, PLUGINS, FINISH]


def start_export(app, user_id, source=None, password=None):
    """Start writing a backup of everything, encrypted when there's a password. Returns the run id."""
    run_id = _claim("export", user_id, _export_steps())
    runs.launch("export", run_id, source=source, password=password)
    return run_id


@runs.work("export")
def _export(app, run_id, source=None, password=None):
    folder = backups_dir(app)
    file_name = f"sanjuro-backup-{utcnow():%Y-%m-%d-%H%M%S}.zip"
    try:
        progress = _Progress(run_id, "export", _export_steps())
        write_backup(folder / file_name, data_dir=app.config["DATA_DIR"], source=source, progress=progress, password=password)
    except Exception as error:  # noqa: BLE001  (recorded on the run for the page to show)
        current_app.logger.exception("Backup %s failed", run_id)
        _finish(run_id, error=f"{type(error).__name__}: {error}")
        return
    for old in folder.iterdir():
        if EXPORT_NAME.match(old.name) and old.name != file_name:
            old.unlink(missing_ok=True)
    _finish(run_id, file=file_name)


def save_upload(app, stream, filename):
    """Store an uploaded zip and check it's a backup. Returns `(token, Backup)`; raises BackupError."""
    clean_uploads(app)
    token = secrets.token_hex(16)
    path = backups_dir(app) / f"upload-{token}.zip"
    stream.save(path)
    try:
        return token, Backup(path, filename)
    except PasswordNeeded:
        return token, None  # kept, for `unlock`
    except BackupError:
        path.unlink(missing_ok=True)
        raise


def unlock(app, token, password, name=None):
    """Check an encrypted upload's password, and store it decrypted in its place, so it can be read again without
    the password until it's restored or discarded. Raises PasswordNeeded for a wrong one, BackupError otherwise."""
    path = upload_path(app, token)
    if path is None:
        raise BackupError("That upload is gone. Upload the backup again.")
    found = Backup(path, name, password=password)
    partial = path.with_name(f".{path.name}.part")
    try:
        found.write_plain(partial)
    finally:
        found.close()
    partial.replace(path)


def upload_path(app, token):
    """The stored upload for a token, or None."""
    path = backups_dir(app) / f"upload-{token}.zip"
    return path if UPLOAD_NAME.match(path.name) and path.is_file() else None


def waiting_uploads(app):
    """Uploads not restored or discarded yet, newest first: `[(token, size, modified)]`. A directory listing."""
    found = []
    for path in _files(app):
        match = UPLOAD_NAME.match(path.name)
        if match:
            stat = path.stat()
            found.append((match.group(1), stat.st_size, datetime.fromtimestamp(stat.st_mtime, UTC).replace(tzinfo=None)))
    return sorted(found, key=lambda upload: upload[2], reverse=True)


def clean_uploads(app):
    cutoff = time.time() - UPLOAD_TTL.total_seconds()
    for path in _files(app):
        if UPLOAD_NAME.match(path.name) and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)


def start_restore(app, user_id, token, fresh=False, plugins=None):
    """Start restoring an upload. Returns the run id. `plugins`: which to download for it, `{name: the SHA-256 of the version
    whose uses were shown}` (`restoring`). `fresh`: onto a new server, which has nothing to back up first
    (SetUp when it has accounts after all), and whose files are then scanned for the restored videos."""
    path = upload_path(app, token)
    if path is None:
        raise JobError("That upload is gone. Upload the backup again.")
    try:
        found = Backup(path)
        found.close()
        files = restoring.chosen(found.plugins_absent, plugins or {})
    except (BackupError, PluginError) as error:
        raise JobError(str(error)) from None
    run_id = _claim("restore", user_id, _restore_steps(fresh, files), file=path.name, check=_no_accounts if fresh else None)
    runs.launch("restore", run_id, fresh=fresh, files=files)
    return run_id


def _back_up_first(app, folder):
    """A backup of this server as it is, so the restore can be undone by restoring it. The one before it goes."""
    safety = folder / f"before-restore-{utcnow():%Y-%m-%d-%H%M%S}.zip"
    write_backup(safety, data_dir=app.config["DATA_DIR"], source="this server, before a restore")
    for old in folder.iterdir():
        if SAFETY_NAME.match(old.name) and old.name != safety.name:
            old.unlink(missing_ok=True)


def _left_out(name):
    """The outcome of a plugin the backup has and this server doesn't."""
    chip = ["skip", None, "left out: this plugin isn’t on this server"]
    return {"name": f"{LEFT_OUT}{name}", "label": name, "chips": [chip], "notes": [], "in_backup": ""}


def _find_files(app):
    """Scan a new server's files after its restore, which made every video's file a missing one. When the scan can't
    start, the recap says why. Where the folder is chosen on a page and isn't yet, choosing it starts the scan."""
    if not helper.folder_chosen():
        return
    try:
        scanning.start(app, None)
    except scanning.ScanError as error:
        app.logger.warning("The scan after the restore didn't start: %s", error)


@runs.work("restore")
def _restore(app, run_id, fresh=False, files=()):
    """Restore the upload the run's row names, with the plugins in `files` (`restoring.chosen`). When one of those can't be had,
    nothing is changed and the upload stays, so it can be tried again or left out."""
    folder = backups_dir(app)
    path = folder / get_run(run_id).file
    backup, loaded, keep = None, [], False
    try:
        progress = _Progress(run_id, "restore", _restore_steps(fresh, files))
        if files:
            keep = True
            loaded = restoring.get(files, lambda label: progress(DOWNLOAD, label))
            progress(DOWNLOAD, "done")
            keep = False
        backup = Backup(path)
        if not fresh:
            progress(SAFETY, "")
            _back_up_first(app, folder)
            progress(SAFETY, "done")
        # On a new server, that its admin is still to see how this went arrives with the accounts, in one commit: with
        # accounts and without it, the server would count as set up (`welcome.unfinished`), for good.
        recap = (lambda db: welcome.begin(db, welcome.RESTORE, run_id)) if fresh else None
        outcomes = replace(app, backup, progress, also=recap)
        # The plugins' rows are the backup's now, written in the staging library's app: this one reads them again.
        plugin_state.stale(app)
        progress(None, "")
        result = [{**outcomes[n].as_dict(), "in_backup": _holds(backup, n)} for n in NAMES if n in outcomes]
        result += [{**o.as_dict(), "in_backup": ""} for n, o in outcomes.items() if n.startswith("plugin:")]
        result += [_left_out(name) for name in backup.plugins_left_out]
    except PluginError as error:
        _finish(run_id, error=str(error))
    except Exception as error:  # noqa: BLE001  (recorded on the run for the page to show)
        current_app.logger.exception("Restore %s failed", run_id)
        _finish(run_id, error=f"{type(error).__name__}: {error}")
    else:
        _finish(run_id, result=result)
    finally:
        if backup is not None:
            backup.close()
        if not keep:
            path.unlink(missing_ok=True)
        restoring.give_back(loaded)
    if fresh and welcome.unfinished() == welcome.RESTORE:  # the data is here, even if something after it failed
        _find_files(app)


def _holds(backup, name):
    return describe(name, backup.counts.get(name, {}))
