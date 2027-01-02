"""Background work. In the container the services run in a process of their own (`run`, `flask background run`),
beside the web server's, so a busy or looping one can't slow playback. Runs go there too, except a restore, which
replaces the database under both. Requests reach that process through `channel`. There are three shapes, and every
thread for them starts here:

- **Runs** (`runs.py`): one-off jobs with a row each (scans, edits to many videos, backups, featured picks).
  `runs.claim` takes the slot and `runs.launch` starts the work with a heartbeat beside it.
- **Services**: loops that start with the background process, when `NIGHTLY` is on (the container sets it; `bin/dev`
  doesn't, and other `flask` commands never start them). With `SANJURO_BACKGROUND=web` there's no such process, and
  they start in the web server's, with its first request. A service's `step(app)` does one turn and returns how many
  seconds to wait before the next, a wait `wake(name)` cuts short; an error is logged and the loop waits
  `error_wait_s` (a full disk is logged once, until there's space again). The featured picks' nightly build and every
  background queue's runner (`sanjuro.queues`) are services. `next_at` finds the next time a daily one is due. A long
  turn says it's getting on with `still_working`; one that gets no further for half an hour is logged and shown on
  Plugins › Manage (`stuck`).
- **Children**: `run_child` runs a program and hands its lines to the caller's thread, keeping both pipes
  drained. A plugin runs its programs this way.

`start_thread` is the only place a thread is made (a test checks): it runs the function in the app's context,
so it can read and write the database, names the thread, and logs anything it raises instead of letting the
thread die unnoticed.
"""

import fcntl
import logging
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

from flask import current_app

from . import channel, full_disk, outage
from .db import after_commit
from .models import utcnow

# How often a running child is checked on (and its lines handed over).
POLL_S = 2


def start_thread(app, name, fn):
    """Run `fn()` on a new daemon thread, in `app`'s context. What it raises is logged."""

    def target():
        with app.app_context():
            try:
                fn()
            except Exception:  # noqa: BLE001  (logged: a thread's error has nowhere else to go)
                current_app.logger.exception("Background thread %s failed", name)

    thread = threading.Thread(target=target, name=name, daemon=True)
    thread.start()
    return thread


# --- Services ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Service:
    name: str
    # One turn: returns the seconds to wait before the next (0 to go again at once).
    step: Callable
    # How long after the process starts it starts, so a restart isn't slowed by it.
    start_delay_s: float = 60
    # How long to wait after a step raised.
    error_wait_s: float = 30
    # Run once before the first step (say, to put back work a restart interrupted). If it raises, it's tried again after
    # `error_wait_s`. It also runs after a turn that a full disk ended. A plugin's service runs it again when the plugin
    # is turned back on (`plugin_host.services`).
    setup: Callable | None = None
    # What Plugins › Manage calls it, for the core's, and the plugin whose it is.
    label: str = ""
    owner: str | None = None


# Where the app keeps its services.
SERVICES = "sanjuro.services"
_services_lock = threading.Lock()
# Each running service's wake-up, by name.
_wakes = {}
# How long a service waits before looking again whether an outage (a restore, or an admin's) is still on.
OUTAGE_WAIT_S = 10
# A service's turn this long did something worth a line in the log.
LOGGED_TURN_S = 1.0


def wake(name):
    """Cut a service's wait short, so it takes its next turn now (say, when work is queued to the front). Inside a
    write transaction it's woken after the commit, when it can see what was written.
    Nothing happens when it isn't running (`bin/dev`, tests)."""
    after_commit(lambda: channel.tell("wake", name=name))


def wake_all():
    """Every service of this process takes its next turn now."""
    for event in list(_wakes.values()):
        event.set()


@channel.handles("wake")
def _wake(name):
    event = _wakes.get(name)
    if event is not None:
        event.set()


def serve(app, services):
    """The app's services, for when `NIGHTLY` is on: the background process starts them (`run`), or, when there's none,
    this one with its first request, once."""
    services = app.extensions[SERVICES] = [*services, WATCH]
    if not app.config.get("NIGHTLY") or app.config.get("BACKGROUND_APART"):
        return

    started = []

    def start():
        with _services_lock:
            if not started:
                started.extend(_start(app, services))

    app.before_request(start)


def _start(app, services):
    return [start_thread(app, s.name, _loop(app, s)) for s in services]


class LogFile(RotatingFileHandler):
    """A log file that says nothing of its own when the disk is full: each line is in the process's output too."""

    def handleError(self, record):
        if not full_disk.caused(sys.exc_info()[1]):
            super().handleError(record)


def keep_log(app):
    """Have the background process keep its log in the data folder too, `logs/background.log`, where a new container
    doesn't lose it: what ran and for how long, when queues waited, and what went wrong. A few megabytes at most.
    Returns its handler, or None when the file can't be written: the work goes on, with the container's log alone."""
    app.logger.setLevel(logging.INFO)
    folder = Path(app.config["DATA_DIR"]) / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = LogFile(folder / "background.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    except OSError as error:
        app.logger.warning("Background work's log can't be kept in %s: %s", folder, error)
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    app.logger.addHandler(handler)  # plugins' loggers are under it
    return handler


class AlreadyRunning(Exception):
    pass


# Set to end the background process, in that process.
_stop = None


def end():
    """End the background process, which the launcher starts again. False when this isn't it."""
    if _stop is None:
        return False
    _stop.set()
    return True


def in_its_own_process():
    return _stop is not None


def run(app):
    """The background process: answers messages (`channel`) and runs the services until it's told to stop (SIGTERM, or
    `end`).
    What it was doing is put back when it next starts, as after any restart. Raises AlreadyRunning: two would do
    everything twice."""
    app.config["BACKGROUND_APART"] = False  # messages sent from here are handled here
    lock = open(Path(app.config["DATA_DIR"]) / "background.lock", "w")  # held until the process ends, however it does
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise AlreadyRunning from None
    from . import runs

    with app.app_context():
        runs.end_left_over()
    global _stop
    stop = _stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    # The socket first, then what's kept is read, then messages are answered: a change made while this process was
    # starting is either read here or told after.
    answer = channel.listen(app)
    with app.app_context():
        outage.reload()
    start_thread(app, "channel", answer)
    if app.config.get("NIGHTLY"):
        _start(app, app.extensions[SERVICES])
    stop.wait()
    lock.close()


def _loop(app, service):
    """The service's loop, for `start_thread`. Each turn has an app context of its own, so what it read ends with it: the
    thread's own context never ends, and a read left open there would see the database as it was then for good, and keep
    SQLite from copying anything newer out of its log (`-wal`), which would only grow."""
    woken = _wakes.setdefault(service.name, threading.Event())

    def loop():
        time.sleep(service.start_delay_s)
        ready = service.setup is None
        no_room = False
        while True:
            try:
                if outage.current().on:
                    time.sleep(OUTAGE_WAIT_S)
                    continue
                _turns[service.name] = _thread.turn = Turn(service, utcnow())
                if not ready:
                    with app.app_context():
                        service.setup(app)
                    ready = True
                began = time.monotonic()
                with app.app_context():
                    wait = service.step(app)
                if (took := time.monotonic() - began) >= LOGGED_TURN_S:
                    app.logger.info("%s: a turn took %.1f s", service.name, took)
                no_room = False
            except Exception as error:  # noqa: BLE001  (logged; the loop goes on)
                if not full_disk.caused(error):
                    current_app.logger.exception("%s failed", service.name)
                elif not no_room:
                    # Every turn fails until there's space again, so it's said once.
                    current_app.logger.error("%s has to wait: %s", service.name, full_disk.WHY)
                if no_room := full_disk.caused(error):
                    # What the turn was halfway through (a queue's job) couldn't be put back either.
                    ready = service.setup is None
                wait = service.error_wait_s
            finally:
                _thread.turn = None
                _turns.pop(service.name, None)
            if wait:
                woken.wait(wait)
            woken.clear()

    return loop


# --- Stuck services ---------------------------------------------------------------------------------------------

# A turn that gets no further for this long is taken to be stuck. It's only logged and shown: stopping one by itself
# would need to know what it was halfway through. Longer than any one step that can't say how far it is (telling the
# language of a video on a slow server).
STUCK_AFTER = timedelta(minutes=30)
STUCK_CHECK_S = 5 * 60


@dataclass
class Turn:
    service: Service
    # When the turn began, or last got further (naive UTC).
    since: datetime
    logged: bool = False
    # The places it has said it got to (`still_working`).
    seen: set = field(default_factory=set)


# The turn each service is on, by name, and the one this thread is on.
_turns = {}
_thread = threading.local()


@dataclass(frozen=True)
class Stuck:
    label: str
    owner: str | None
    since: datetime


def still_working(where):
    """Say that the service's turn on this thread got further, so it isn't taken to be stuck. The work itself calls
    it as it finishes each part, never a timer beside it, which would go on while the work went round in a loop.
    `where` is how far it is (hashable: the part done, with a word for which walk it's on). Only a place it hasn't
    been this turn counts, so a loop over the same parts still shows. Nothing happens outside a service's turn."""
    turn = getattr(_thread, "turn", None)
    if turn is not None and where not in turn.seen:
        turn.seen.add(where)
        turn.since, turn.logged = utcnow(), False


def _stuck_turns():
    before = utcnow() - STUCK_AFTER
    return [turn for turn in list(_turns.values()) if turn.since < before]


def stuck():
    """The services whose turn has got no further for STUCK_AFTER. Raises `channel.Unavailable`."""
    return [Stuck(s["label"], s["owner"], datetime.fromisoformat(s["since"])) for s in channel.ask("stuck")]


@channel.handles("stuck")
def _stuck():
    return [
        {"label": t.service.label or t.service.name, "owner": t.service.owner, "since": t.since.isoformat()}
        for t in _stuck_turns()
    ]


def _log_stuck(app):
    """Log each stuck turn once."""
    for turn in _stuck_turns():
        if not turn.logged:
            turn.logged = True
            current_app.logger.warning("%s has got no further since %s UTC: it may be stuck",
                                       turn.service.name, f"{turn.since:%Y-%m-%d %H:%M}")  # fmt: skip
    return STUCK_CHECK_S


WATCH = Service("stuck-services", _log_stuck)


def next_at(hour, now):
    """The next `hour`:00 after `now` (aware, local), for a service that runs daily."""
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


# --- Children ---------------------------------------------------------------------------------------------------


def run_child(command, should_stop, on_line, cwd=None, env=None):
    """Run a program; call `on_line` for each line it prints, on this thread (which can write the database).
    Checks `should_stop()` every POLL_S and stops the child (SIGTERM, then a kill after 10 s) when it says so.

    Returns its lines, or None if it was stopped. A child that fails raises `RuntimeError` with its last error
    line. The reader threads only collect lines, so neither pipe fills and blocks the child."""
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd, env=env)
    app = current_app._get_current_object()
    lines, pending, errors = [], deque(), deque(maxlen=20)

    def read(stream, into):
        for line in stream:
            if line.strip():
                into.append(line.strip())

    readers = [start_thread(app, "child-stdout", lambda: read(child.stdout, pending)), start_thread(app, "child-stderr", lambda: read(child.stderr, errors))]

    def drain():
        while pending:
            line = pending.popleft()
            lines.append(line)
            on_line(line)

    stopped = False
    while child.poll() is None:
        drain()
        if should_stop():
            child.send_signal(signal.SIGTERM)
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            stopped = True
            break
        time.sleep(POLL_S)
    for reader in readers:
        reader.join(timeout=5)
    if stopped:
        return None
    drain()
    if child.returncode != 0:
        error = RuntimeError(errors[-1] if errors else f"exited with {child.returncode}")
        error.add_note("\n".join(errors))  # for a log that shows the exception
        raise error
    return lines
