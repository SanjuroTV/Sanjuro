"""Watch the media folder: notice new, moved and removed files without anyone pressing Scan.

Every few minutes the watcher walks the folders under the media folder (folders only: one `stat` and one listing
each) and compares their times with those the last scan recorded (`media_folders`). A folder's modification time
changes when a file in it is added, removed or renamed; the changed folders get a folder scan (`trigger='watch'`).
Its change time (`ctime`) is compared too: a copy that keeps times (`rsync -t`) sets the modification time back
when it's done, which would hide files that arrived after a look.
Polling, not file-system events: events don't reach a container from network shares, and are lost while the
server is down.

A file rewritten in place under the same name doesn't change its folder's time, so a full scan runs nightly at
02:00 server time (`trigger='nightly'`). Watching needs one full scan to have recorded the folders; when none
has, the watcher starts one. On a new server it waits for the first account: a scan would hold up restoring a backup.

Settings, in `settings`: how often to look (`scan_watch`: off, 5, 15 or 60 minutes) and the nightly scan
(`scan_nightly`). Read in one statement by primary key `IN (...)`. The last look is in `scan_watch_status`.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import background
from ..db import engine, write_transaction
from ..models import MediaFolder, Setting, User, utcnow
from ..settings import set_setting
from . import scanning
from .scan import FULL_SCAN_AT, walk_folders

NAME = "library-watch"
INTERVAL = "scan_watch"
NIGHTLY = "scan_nightly"
STATUS = "scan_watch_status"
# When the watcher last started a full scan (UTC, ISO): one a night, even if it was stopped or failed.
FULL_STARTED = "scan_full_started"
KEYS = (INTERVAL, NIGHTLY, STATUS, FULL_SCAN_AT, FULL_STARTED)

# Minutes between looks, as offered; the first is the default.
INTERVALS = (15, 5, 60)
DEFAULT_INTERVAL = 15
# The nightly full scan: at this hour, server time. Started late (say, after a restart) only within this window.
NIGHTLY_HOUR = 2
NIGHTLY_WINDOW = timedelta(hours=6)
# Folders read from `media_folders` per statement while comparing.
BATCH = 200
# How long to wait when both are off (saving the settings wakes it).
OFF_WAIT_S = 15 * 60
# How soon to try again when a full scan was due but another scan was running.
RETRY_S = 5 * 60
START_DELAY_S = 90
# How soon to look again whether a new server has been set up (making the first account wakes the watcher too).
SETUP_WAIT_S = 60


@dataclass
class Config:
    # Minutes between looks; None when watching is off.
    interval: int | None = DEFAULT_INTERVAL
    nightly: bool = True
    # When the last full scan finished (naive UTC), or None if none has since folders were recorded.
    full_at: datetime | None = None
    # When the watcher last started a full scan (naive UTC).
    full_started: datetime | None = None
    # The last look: {"at": ISO UTC, "changed": folders, "run": id or None, "note": text or None}.
    status: dict | None = None


def load(db):
    found = dict(db.execute(select(Setting.key, Setting.value).where(Setting.key.in_(KEYS))).all())
    config = Config()
    interval = found.get(INTERVAL)
    if interval == "off":
        config.interval = None
    elif interval is not None and interval.isdigit() and int(interval) in INTERVALS:
        config.interval = int(interval)
    config.nightly = found.get(NIGHTLY, "true") == "true"
    config.full_at = _time(found.get(FULL_SCAN_AT))
    config.full_started = _time(found.get(FULL_STARTED))
    try:
        status = json.loads(found.get(STATUS) or "null")
        config.status = status if isinstance(status, dict) else None
    except ValueError:
        config.status = None
    return config


def _time(text):
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def read():
    with Session(engine()) as db:
        return load(db)


def save(db, interval, nightly):
    """Store the settings in the caller's write transaction. `interval` is minutes, or None for off."""
    set_setting(db, INTERVAL, "off" if interval is None else str(interval))
    set_setting(db, NIGHTLY, "true" if nightly else "false")


def _note(changed=0, run=None, note=None):
    with write_transaction() as db:
        status = {"at": utcnow().isoformat(), "changed": changed, "run": run, "note": note}
        set_setting(db, STATUS, json.dumps(status))


# --- What to do ------------------------------------------------------------------------------------------------


def nightly_due(now, config):
    """Whether the nightly full scan is due: it's between 02:00 and 08:00 (server time, `now` aware), no full scan
    has finished since today's 02:00, and the watcher hasn't started one since (one that was stopped stays so)."""
    at = now.replace(hour=NIGHTLY_HOUR, minute=0, second=0, microsecond=0)
    if not at <= now < at + NIGHTLY_WINDOW:
        return False
    since = at.astimezone(UTC).replace(tzinfo=None)
    return all(moment is None or moment < since for moment in (config.full_at, config.full_started))


def first_due(now, config):
    """Whether to start the first full scan, which watching needs: none has finished, and the watcher hasn't
    started one in the last day."""
    started = config.full_started
    return config.full_at is None and (started is None or started < _utc(now) - timedelta(days=1))


def _utc(now):
    return now.astimezone(UTC).replace(tzinfo=None)


def changed_folders(root):
    """The folders whose times differ from the stored ones, or that have no row: per BATCH folders walked, one read
    of `media_folders` by `path IN (...)` (unique)."""
    changed = []
    batch = []

    def compare():
        with Session(engine()) as read:
            paths = [path for path, *_times in batch]
            columns = (MediaFolder.path, MediaFolder.mtime, MediaFolder.ctime)
            stored = {tuple(row) for row in read.execute(select(*columns).where(MediaFolder.path.in_(paths)))}
        changed.extend(folder[0] for folder in batch if folder not in stored)
        background.still_working(("folders", paths[-1]))
        batch.clear()

    for folder in walk_folders(root):
        batch.append(folder)
        if len(batch) >= BATCH:
            compare()
    if batch:
        compare()
    return changed


def poll(app):
    """Look once: scan the folders that changed. Returns what happened, in words."""
    if scanning.active_run() is not None:
        return "a scan is running"
    try:
        root = scanning.content_root(app)
    except scanning.ScanError as error:
        _note(note=str(error))
        return str(error)
    changed = changed_folders(root)
    if not changed:
        _note()
        return "nothing changed"
    try:
        run_id = scanning.start(app, None, trigger="watch", folders=changed)
    except scanning.ScanError as error:
        _note(len(changed), note=str(error))
        return str(error)
    _note(len(changed), run_id)
    return f"scanning {len(changed)} changed folder{'' if len(changed) == 1 else 's'}"


def full_scan(app, now):
    """Start a full scan (shown as a scheduled scan). Returns what happened, and whether to try again soon."""
    if scanning.active_run() is not None:
        return "a scan is running", True
    try:
        run_id = scanning.start(app, None, trigger="nightly")
    except scanning.ScanError as error:
        _note(note=str(error))
        return str(error), True
    with write_transaction() as db:
        set_setting(db, FULL_STARTED, _utc(now).isoformat())
    return f"full scan {run_id}", False


def _set_up():
    """Whether the server has an account: `max(users.id)`, one seek."""
    with Session(engine()) as read:
        return read.scalar(select(func.max(User.id))) is not None


def turn(app, now=None):
    """One turn: start what's due. Returns `(what happened, seconds to wait)`."""
    now = now or datetime.now().astimezone()
    if not _set_up():
        return "waiting for the first account", SETUP_WAIT_S
    config = read()
    if config.interval is None and not config.nightly:
        return "off", OFF_WAIT_S
    retry = False
    if config.interval is not None and first_due(now, config):
        # Nothing to compare with until a full scan has recorded the folders.
        done, retry = full_scan(app, now)
    elif config.nightly and nightly_due(now, config):
        done, retry = full_scan(app, now)
    elif config.interval is not None and config.full_at is not None:
        done = poll(app)
    else:
        done = "waiting for a full scan"
    waits = [RETRY_S] if retry else []
    if config.interval is not None:
        waits.append(config.interval * 60)
    if config.nightly:
        waits.append((background.next_at(NIGHTLY_HOUR, now) - now).total_seconds())
    return done, max(1.0, min(waits))


def step(app):
    _done, wait = turn(app)
    return wait


# Started once per process when `NIGHTLY` is on (the container), like the caption and lookup workers.
SERVICE = background.Service(NAME, step, start_delay_s=START_DELAY_S, error_wait_s=60, label="Watch for new files")


def wake():
    background.wake(NAME)


def running():
    """Whether this server runs the watcher (not under `bin/dev`)."""
    return bool(current_app.config.get("NIGHTLY"))
