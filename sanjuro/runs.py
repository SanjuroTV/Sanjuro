"""Background runs: library scans, edits to many videos, backup exports and restores, featured picks, and installing
plugins from the directory.

Each kind has its own table (`scan_runs`, `edit_runs`, `backup_runs`, `featured_runs`, `plugin_runs`) with the same bookkeeping columns:
`state`, `active` (1 while it runs, NULL after; unique, so one run of a table at a time), `started_at`,
`finished_at`, `heartbeat_at` and `error`. This module claims the slot, keeps the heartbeat, marks a run
whose process died as interrupted, and starts the work: each kind registers the function that does it (`work`), which
takes what it needs from the run's row, so a run can be started by its kind and id.

Some kinds would write the same rows at once, so they wait for each other (`BLOCKED_BY`): a restore waits for
scans and background edits, and they wait for it. The check and the claim happen in one `BEGIN IMMEDIATE`
transaction, which holds SQLite's write lock, so two claims can't both pass the check.

Reads: every check is a seek on a table's unique `active` index; every write is by primary key.
"""

import threading
import time
from datetime import timedelta

from flask import current_app
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import background, channel, full_disk, outage, updating
from .db import after_commit, engine, write_transaction
from .models import BackupRun, EditRun, FeaturedRun, PluginRun, ScanRun, Video, utcnow

# A run whose heartbeat is older than this is taken to have died with its process.
STALE_AFTER = timedelta(minutes=5)
# How often a thread run's heartbeat is written, whatever the work is doing.
HEARTBEAT_EVERY_S = 30.0

# What a claim of each kind has to wait for, and what the person is told.
BLOCKED_BY = {
    "scan": {"restore": "A backup is being restored. Scan when it has finished."},
    "edit": {"restore": "A backup is being restored. Try again when it has finished."},
    "featured": {"restore": "A backup is being restored. Featured picks are built when it has finished."},
    "plugin": {"restore": "A backup is being restored. Install it when that has finished."},
    "restore": {
        "scan": "A scan is running. Restore when it has finished.",
        "edit": "An edit to many videos is running. Restore when it’s done.",
        "plugin": "A plugin is being installed. Restore when it’s done.",
    },
}
# The table each kind's runs are in.
MODELS = {"scan": ScanRun, "edit": EditRun, "export": BackupRun, "restore": BackupRun, "featured": FeaturedRun, "plugin": PluginRun}
# How the scans no one asked for start (`scan_runs.trigger`): the folder watcher's. Any scanner may stop these.
AUTOMATIC_SCANS = ("watch", "nightly")
# The kinds still run in the web process: a restore replaces the database under both.
IN_WEB = {"restore"}
# How long to wait for background work that's being started again, as after a plugin is installed.
PATIENCE_S = 15.0
NOT_RUNNING = "Background work isn’t running. Try again in a minute."
NOT_STARTED = "Background work couldn’t start it. The server’s log says why."
# What does each kind's work (`work`).
_WORK = {}
# What to do about a run that was cut off with its process (`cut_off`).
_CUT_OFF = {}


class Busy(Exception):
    pass


def _interrupted_scan(db, run):
    run.current_path = None
    run.video_id_after = db.scalar(select(func.max(Video.id))) or 0


# Why a run was marked interrupted, for its page; and anything else its table records then.
INTERRUPTED = {
    ScanRun: (
        "The scan stopped reporting progress; the server may have restarted. Start a new scan to continue.",
        _interrupted_scan,
    ),
    EditRun: ("It stopped reporting progress; the server may have restarted. The videos done so far keep their changes.", None),
    BackupRun: ("It stopped reporting progress; the server may have restarted.", None),
    PluginRun: ("It stopped reporting progress; the server may have restarted. Install it again.", None),
    FeaturedRun: ("It stopped reporting progress; the server may have restarted. The next one builds them.", None),
}


def cut_off(model):
    """The decorated function is called with the write session and a run of `model` that was just marked interrupted, by whoever
    noticed first: after a power cut a page can, before background work has started. It can return what the run's page then says."""

    def register(function):
        _CUT_OFF[model] = function
        return function

    return register


def active_id(read, model):
    """The running run's id: a seek on the unique `active` index."""
    return read.scalar(select(model.id).where(model.active == 1))


def reap_stale(model, now=utcnow, whatever_its_age=False, only=lambda run: True):
    """Mark an active run whose heartbeat stopped as interrupted, freeing the slot. `whatever_its_age`: when it's known
    that no one is running it (the heartbeat can even be in the future, if the clock was set back). `only(run)` says
    which runs, by their row."""
    cutoff = now() - STALE_AFTER

    def alive(heartbeat):
        return not whatever_its_age and heartbeat is not None and heartbeat >= cutoff

    with Session(engine()) as read:
        run_id = active_id(read, model)
        heartbeat = read.scalar(select(model.heartbeat_at).where(model.id == run_id)) if run_id is not None else None
    if run_id is None or alive(heartbeat):
        return
    error, more = INTERRUPTED[model]
    # On a full disk it stays as it is, and the pages that look for one can still be read.
    with full_disk.without_it(), write_transaction() as db:
        run = db.get(model, run_id)
        if run.active is None or alive(run.heartbeat_at) or not only(run):
            return
        run.state, run.active, run.finished_at, run.error = "interrupted", None, now(), error
        if more is not None:
            more(db, run)
        if model in _CUT_OFF:
            run.error = _CUT_OFF[model](db, run) or run.error
        _restore_changed(run)


def end_left_over():
    """As the background process starts: end what the last one left running, so it can be started again at once. Every
    run but a restore is its own. (A `flask` command's scan or featured picks build is cut off too, if one happens to
    be running: start it again.) Not one that's still being sent here (`_ask_patiently`): just claimed, with no heartbeat since."""
    recent = utcnow() - timedelta(seconds=2 * PATIENCE_S)

    def left(run):
        return run.heartbeat_at != run.started_at or run.started_at < recent

    for model in (ScanRun, EditRun, FeaturedRun, PluginRun):
        reap_stale(model, whatever_its_age=True, only=left)
    reap_stale(BackupRun, whatever_its_age=True, only=lambda run: run.kind not in IN_WEB and left(run))


def init_app(app):
    """With a server's first request, mark what its last process left running as interrupted. With background work in
    a process of its own that's a restore: otherwise one cut off by a restart would keep every page at 503. With one
    process it's edits, backups and plugins too; scans and featured picks wait, as a `flask` command can be running one.
    Not in tests, which add such runs themselves; `flask` commands get no requests."""
    lock = threading.Lock()
    done = []

    def first():
        if done or app.testing:
            return
        with lock:
            if not done:
                if app.config.get("BACKGROUND_APART"):
                    reap_stale(BackupRun, whatever_its_age=True, only=lambda run: run.kind in IN_WEB)
                else:
                    for model in (EditRun, BackupRun, PluginRun):
                        reap_stale(model, whatever_its_age=True)
                done.append(True)

    app.before_request(first)


def _running(db):
    """The kinds running now: one seek per table."""
    kinds = set()
    if active_id(db, ScanRun) is not None:
        kinds.add("scan")
    if active_id(db, EditRun) is not None:
        kinds.add("edit")
    if active_id(db, PluginRun) is not None:
        kinds.add("plugin")
    backup = db.scalar(select(BackupRun.kind).where(BackupRun.active == 1))
    if backup is not None:
        kinds.add(backup)
    return kinds


def claim(kind, busy, values):
    """Start a run of `kind`: a new active row. Returns its id.

    `values` are its other columns, or a function of the write session that returns them (to read in the
    same transaction). Raises Busy with `busy` when one of its table is running, or with the reason when a
    kind it waits for is.
    """
    model = MODELS[kind]
    blockers = BLOCKED_BY.get(kind, {})
    for reaped in {model, *(MODELS[other] for other in blockers)}:
        reap_stale(reaped)
    now = utcnow()
    try:
        with write_transaction() as db:
            if updating.stopping():
                raise Busy(updating.UPDATING)
            running = _running(db)
            for other, message in blockers.items():
                if other in running:
                    raise Busy(message)
            columns = values(db) if callable(values) else values
            run = model(state="running", active=1, started_at=now, heartbeat_at=now, **columns)
            db.add(run)
            db.flush()
            _restore_changed(run)
            return run.id
    except IntegrityError:
        raise Busy(busy) from None


def end(run, state, error=None):
    """Mark a run done in the caller's write transaction. False when it had already ended (say, reaped)."""
    if run.active is None:
        return False
    run.state, run.active, run.finished_at, run.error = state, None, utcnow(), error
    _restore_changed(run)
    return True


def _restore_changed(run):
    """A restore that starts or ends starts or ends an outage: every process reads it again after the commit."""
    if isinstance(run, BackupRun) and run.kind == "restore":
        after_commit(outage.changed)


def beat(model, run_id):
    """Write the run's heartbeat while it's still active: one primary-key write."""
    with write_transaction() as db:
        db.execute(update(model).where(model.id == run_id, model.active == 1).values(heartbeat_at=utcnow()))


def work(kind):
    """Register the function that does a kind's runs: `fn(app, run_id, **given)`, called in the app's context. It
    ends the run itself; one that raises leaves it ended as failed."""

    def register(fn):
        _WORK[kind] = fn
        return fn

    return register


def launch(kind, run_id, **given):
    """Start a claimed run's work, in the background process (`IN_WEB`: in this one), in a thread with a heartbeat
    beside it. When background work doesn't answer, the run ends as failed, which its page shows. `given` is what the
    work needs that isn't in the run's row (JSON values; a backup's password is only ever here, in memory).

    The heartbeat is written every HEARTBEAT_EVERY_S while the thread lives, so a long ffmpeg call or a big
    batch never looks like a dead server. With `JOB_RUNNER = "inline"` (tests, and `flask` commands that wait for
    it) the work runs here, to the end.
    """
    if kind in IN_WEB or current_app.config.get("JOB_RUNNER") == "inline":
        channel.here("run", kind=kind, run_id=run_id, given=given)
        return
    try:
        _ask_patiently(kind=kind, run_id=run_id, given=given)
    except channel.Unavailable as error:
        with write_transaction() as db:
            run = db.get(MODELS[kind], run_id)
            if run.active is None or run.heartbeat_at > run.started_at:
                return  # it was slow to answer, but has picked the run up (`_pick_up`)
            end(run, "failed", NOT_STARTED if isinstance(error, channel.Failed) else NOT_RUNNING)
        current_app.logger.warning("%s-%d wasn't started: %s", kind, run_id, error)


def _ask_patiently(**message):
    """Ask for a run, again while the process isn't there. Never when it may have heard: it would be done twice."""
    until = time.monotonic() + PATIENCE_S
    while True:
        try:
            return channel.ask("run", **message)
        except channel.NotRunning:
            if time.monotonic() >= until:
                raise
            time.sleep(0.25)


@channel.handles("run")
def _run(kind, run_id, given):
    app = current_app._get_current_object()
    if app.config.get("JOB_RUNNER", "thread") == "inline":
        with app.app_context():
            _do(app, kind, run_id, given)
        return
    done = threading.Event()
    name = f"{kind}-{run_id}"

    def heartbeat():
        while not done.wait(HEARTBEAT_EVERY_S):
            try:
                beat(MODELS[kind], run_id)
            except Exception:  # noqa: BLE001  (a missed beat is retried; the work goes on)
                current_app.logger.exception("Heartbeat for %s failed", name)

    def run():
        try:
            _do(app, kind, run_id, given)
        finally:
            done.set()

    background.start_thread(app, f"{name}-heartbeat", heartbeat)
    background.start_thread(app, name, run)


def _do(app, kind, run_id, given):
    app.logger.info("%s-%d started", kind, run_id)
    began = time.monotonic()
    try:
        _done(app, kind, run_id, given)
    finally:
        app.logger.info("%s-%d ended in %.1f s: %s", kind, run_id, time.monotonic() - began, _how_it_ended(kind, run_id))


def _how_it_ended(kind, run_id):
    """For the log: never raises, as the run is over and a line about it mustn't make it look failed."""
    try:
        with Session(engine()) as read:
            run = read.get(MODELS[kind], run_id)
            if run is None:
                return "its row is gone"
            # The first line of what went wrong; the page shows it whole.
            return f"{run.state} ({run.error.strip().splitlines()[0][:200]})" if (run.error or "").strip() else run.state
    except Exception as error:  # noqa: BLE001
        return f"its row couldn't be read ({type(error).__name__})"


def _pick_up(model, run_id):
    """Write the run's first heartbeat, later than its start, which says that it has been picked up. False when it has
    ended. Both this and `launch` giving up on it hold the write lock, so only one of them happens."""
    with write_transaction() as db:
        picked = update(model).where(model.id == run_id, model.active == 1).values(heartbeat_at=utcnow())
        return db.execute(picked).rowcount == 1


def _refresh_plugins():
    """A plugin may have been turned on or off in the web process since."""
    from .plugin_host import state

    state.refresh()


def _done(app, kind, run_id, given):
    try:
        if not _pick_up(MODELS[kind], run_id):
            return  # the message came late, and whoever sent it has said it failed
        _refresh_plugins()
        _WORK[kind](app, run_id, **given)
    except Exception as error:
        with write_transaction() as db:
            run = db.get(MODELS[kind], run_id)
            if run is not None:
                end(run, "failed", full_disk.words(error))
        raise
