"""Start, stop and report on library scans run from the web.

A scan runs in a background thread of the process that started it. Its state,
progress and stop request live in its `scan_runs` row, so every server process
can show and control it. The unique `active` column allows one active scan.

A scan starts in one of three ways (`scan_runs.trigger`): someone presses Scan (`manual`), the watcher finds
changed folders (`watch`), or the nightly full scan (`nightly`); see `watch.py`. Who may stop one: `may_stop`.
"""

import os
from functools import partial
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import helper, runs, whole_files
from ..db import engine, write_transaction
from ..models import MediaFile, ScanRun, Video
from ..settings import get_setting
from .probe import ToolMissing, probe_file, read_chapters, require_tool
from .scan import FULL_SCAN_AT, FolderGone, scan
from . import art, tries
from . import subtitles as subtitle_files
from .thumbs import make_for, thumb_path


class ScanError(Exception):
    pass


class NoFolder(ScanError):
    """The media folder isn't there, or is empty though the library has videos."""


class NotStarter(Exception):
    """Raised when someone who may not stop a scan asks to."""


# A new or changed file whose time is less than this many seconds ago is left for later by automatic scans: it
# may still be being copied.
SETTLE_S = 120


@dataclass(frozen=True)
class RunStatus:
    """A snapshot of one `scan_runs` row for display."""

    id: int
    state: str
    active: bool
    started_at: datetime
    finished_at: datetime | None
    heartbeat_at: datetime | None
    started_by: int | None
    starter_name: str | None
    current_path: str | None
    counts: dict
    errors: list
    error: str | None
    stop_requested: bool
    video_id_before: int | None = None
    video_id_after: int | None = None
    trigger: str = "manual"
    folders: int | None = None

    @property
    def automatic(self):
        return self.trigger in runs.AUTOMATIC_SCANS

    @property
    def new_videos(self):
        """`(before, after)`: the ids of the videos this run added, when it recorded them and added any."""
        if self.video_id_before is None or self.video_id_after is None or not self.counts.get("added"):
            return None
        return (self.video_id_before, self.video_id_after)


def _snapshot(read, run, starters=None):
    """A detached copy of a run. `starters` caches accounts' names (`accounts.label`) by id across several runs."""
    from ..auth import profiles as profile_rules

    starters = {} if starters is None else starters
    if run.started_by and run.started_by not in starters:
        starters[run.started_by] = profile_rules.first_names(read, [run.started_by]).get(run.started_by)
    starter_name = starters.get(run.started_by) if run.started_by else None
    return RunStatus(
        id=run.id,
        state=run.state,
        active=run.active is not None,
        started_at=run.started_at,
        finished_at=run.finished_at,
        heartbeat_at=run.heartbeat_at,
        started_by=run.started_by,
        starter_name=starter_name,
        current_path=run.current_path,
        counts=dict(run.counts or {}),
        errors=[line for line in (run.errors or "").split("\n") if line],
        error=run.error,
        stop_requested=run.stop_requested,
        video_id_before=run.video_id_before,
        video_id_after=run.video_id_after,
        trigger=run.trigger or "manual",
        folders=run.folders,
    )


def newest_video_id(db):
    """`max(videos.id)`, a single seek; 0 for an empty library."""
    return db.scalar(select(func.max(Video.id))) or 0


def reap_stale():
    """Mark an active scan whose heartbeat stopped as interrupted, freeing the slot."""
    runs.reap_stale(ScanRun)


def active_run():
    reap_stale()
    with Session(engine()) as read:
        run_id = runs.active_id(read, ScanRun)
        return _snapshot(read, read.get(ScanRun, run_id)) if run_id is not None else None


MATCHING = "matching"
LOOKING = "looking"


def finding(db):
    """Why a page of videos may be empty for now: the library's first full scan is running, or the first since a restore,
    which forgets when the last one finished (`FULL_SCAN_AT`). MATCHING when it's looking for the files of videos that
    have none (all of them, after a restore), else LOOKING. None at any other time: once a full scan has finished, what's
    empty is empty. A setting by its key, then a seek on the unique `active` index and one on
    `ix_media_files_status_path`."""
    if get_setting(db, FULL_SCAN_AT) is not None:
        return None
    run = db.execute(select(ScanRun.folders).where(ScanRun.active == 1)).first()
    if run is None or run.folders is not None:
        return None
    missing = db.scalar(select(MediaFile.id).where(MediaFile.status == "missing").limit(1))
    return LOOKING if missing is None else MATCHING


def last_run():
    """The most recent run: `max(id)` is a single seek."""
    with Session(engine()) as read:
        run_id = read.scalar(select(func.max(ScanRun.id)))
        return _snapshot(read, read.get(ScanRun, run_id)) if run_id is not None else None


def recent_runs(limit=8):
    """The newest runs, newest first: one `max(id)` seek, then one primary-key lookup per id.

    Single-id lookups stay seeks at any table size; a range or `IN` list becomes a
    table scan when SQLite's statistics say the table is tiny.
    """
    with Session(engine()) as read:
        newest = read.scalar(select(func.max(ScanRun.id)))
        if newest is None:
            return []
        found = (read.get(ScanRun, run_id) for run_id in range(newest, max(newest - limit, 0), -1))
        starters = {}
        return [_snapshot(read, run, starters) for run in found if run is not None]


def content_root(app):
    """The media folder, with links followed. Raises NoFolder when it isn't there, or is empty though the library has videos: a drive
    that's unplugged often leaves the empty folder it was connected at, and a scan of that would take every video for missing."""
    configured = Path(app.config["CONTENT_DIR"])
    root = configured.resolve()
    if app.config.get("HELPER") and (not root.is_dir() or _empty(root)):
        with app.app_context():
            there = helper.glance()
        chosen = there and there["chosen"]
        if there and not (chosen and chosen["available"]):
            raise NoFolder(helper.whats_away(chosen) if chosen else "No folder with videos has been chosen yet.")
    if not root.is_dir():
        raise NoFolder(
            f"The media folder {configured} doesn't exist. Create it, or make it a symlink to your videos."
        )
    if _empty(root) and _has_files(app):
        raise NoFolder(
            f"The media folder {configured} is empty, though the library has videos. Connect the drive they’re on. "
            "If you did empty it, add a video and scan again."
        )
    return root


def _empty(root):
    """Whether there's nothing in it but hidden entries. One that can't be read isn't said to be."""
    try:
        with os.scandir(root) as entries:
            return all(entry.name.startswith(".") for entry in entries)
    except OSError:
        return False


def _has_files(app):
    """Whether the library has files that aren't missing: at most a seek for each status, on `ix_media_files_status_path`."""
    with app.app_context(), Session(engine()) as read:
        return any(
            read.scalar(select(MediaFile.id).where(MediaFile.status == status).limit(1)) is not None
            for status in ("ok", "unplayable")
        )


MISSING = "missing"
UNREADABLE = "unreadable"


def folder_problem(app):
    """Why the media folder can't be scanned: MISSING, UNREADABLE, or None. A scan can't say: a folder it can't open
    looks empty to it. Opens the folder and reads its first entry."""
    try:
        with os.scandir(content_root(app)) as entries:
            next(entries, None)
    except ScanError:
        return MISSING
    except OSError:
        return UNREADABLE
    return None


def start(app, user_id, *, trigger="manual", folders=None):
    """Claim the active slot and start scanning. Returns the run id or raises ScanError.

    `trigger` is how it started (`manual`, `watch`, `nightly`); `folders` scans just those folders (a watch run).
    Automatic scans leave files that are still changing for later (`SETTLE_S`); a manual one takes them, since
    whoever pressed Scan expects their file to show up."""
    root = content_root(app)
    probe = app.config.get("LIBRARY_PROBE") or probe_file
    if probe is probe_file:
        try:
            require_tool("ffprobe")
        except ToolMissing as error:
            raise ScanError(str(error)) from None

    def values(db):
        if folders is None:
            tries.goes_on(db)  # whoever starts it, it's the one that was cut off
        return {
            "started_by": user_id,
            "trigger": trigger,
            "folders": len(folders) if folders is not None else None,
            "counts": {},
            "errors": "",
            "video_id_before": newest_video_id(db),
        }

    try:
        run_id = runs.claim("scan", "A scan is already running.", values)
    except runs.Busy as error:
        raise ScanError(str(error)) from None

    # The folders themselves aren't in the row, only how many.
    runs.launch("scan", run_id, root=str(root), folders=folders)
    return run_id


@runs.cut_off(ScanRun)
def _starts_again(db, run):
    """A full scan that no one was stopping is started again by the watcher. One of changed folders needs nothing: they still look
    changed, so the watcher's next look finds them."""
    if run.folders is not None or run.stop_requested:
        return None
    tries.cut_off(db, run.finished_at)
    return "The server went away during the scan. The scan starts again by itself."


@runs.work("scan")
def _work(app, run_id, root, folders=None):
    with Session(engine()) as read:
        trigger = read.get(ScanRun, run_id).trigger
    probe = app.config.get("LIBRARY_PROBE") or probe_file
    thumbnail = app.config.get("LIBRARY_THUMBNAILER") or make_for(app)
    # A stand-in (the tests) may write none, so only real stills are looked for.
    has_still = None if app.config.get("LIBRARY_THUMBNAILER") else partial(_has_still, app.config["DATA_DIR"])
    subtitles = app.config.get("LIBRARY_SUBTITLER") or subtitles_for(app)
    # A stand-in probe (the tests) doesn't ask ffprobe for chapters unless one is configured. A real scan does,
    # once, for files probed before chapters were stored.
    chapters = app.config.get("LIBRARY_CHAPTERS", read_chapters if probe is probe_file else None)
    # Black bars likewise: a real scan looks for them (about a second at each of several points), on new files
    # and once on files scanned before this, so stills can be cropped.
    bars = app.config.get("LIBRARY_BARS", art.bars_for if probe is probe_file else None)

    try:
        scan(
            root, run_id=run_id, probe=probe, thumbnail=thumbnail, subtitles=subtitles,
            data_dir=app.config["DATA_DIR"], read_chapters=chapters, find_bars=bars, has_still=has_still,
            folders=folders,
            settle_s=SETTLE_S if trigger in runs.AUTOMATIC_SCANS else None,
        )
    except FolderGone as error:
        current_app.logger.warning("Scan %s: %s", run_id, error)
    except Exception:
        # scan() has already recorded the failure on the run.
        current_app.logger.exception("Scan %s failed", run_id)


def _has_still(data_dir, video_id):
    return whole_files.there(thumb_path(data_dir, video_id))


def subtitles_for(app):
    """A scanner callback that extracts a file's text subtitle tracks once, into the data folder."""
    data_dir = app.config["DATA_DIR"]

    def extract(fingerprint, source, probe):
        subtitle_files.extract(source, data_dir, fingerprint, probe)

    return extract


def may_stop(run, principal):
    """Whether someone may stop a scan: whoever started it, any admin, and for an automatic scan anyone who may
    scan. `run` is a `ScanRun` or a `RunStatus`."""
    from ..auth.permissions import can

    if principal.is_superuser:
        return True
    if (run.trigger or "manual") in runs.AUTOMATIC_SCANS:
        return can(principal, "library.scan")
    return principal.user is not None and run.started_by is not None and run.started_by == principal.user.id


def request_stop(run_id, principal):
    """Ask a running scan to stop (see `may_stop`). Returns False if it had already ended.

    Raises LookupError for an unknown run and NotStarter for anyone who may not stop it.
    """
    with write_transaction() as db:
        run = db.get(ScanRun, run_id)
        if run is None:
            raise LookupError(run_id)
        if not may_stop(run, principal):
            raise NotStarter(run_id)
        if run.active is None:
            return False
        run.stop_requested = True
        run.state = "stopping"
        return True
