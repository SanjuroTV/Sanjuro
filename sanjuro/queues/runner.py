"""Running a queue: one background thread per queue (a `background.Service`), so a light queue never waits behind
a heavy one. Each turn:

1. Decide whether to work (`decide`): its owner is on and the queue is (`Queue.on`), it isn't paused, this server
   can do the work (`Queue.can_run`), no backup is being restored, and for a nightly queue the server's schedule
   allows it (the window, or "while nobody's watching"). Otherwise note why, and wait.
   A queue whose `on` answers `ASKED` works only on what was moved to the front or asked for, and takes no walks.
   A plugin's queue also waits until the Python packages its programs use are downloaded (`plugin_host.libraries`).
2. Take part of its walks (`walks`), and once a day its housekeeping: prune old finished jobs, fade stale reasons,
   and its own `daily`.
3. A heavy queue waits for a heavy slot (`slots`).
4. Claim the next job that may run (`store.claim`, with the queue's `ready`), run `process` in its owner's scope,
   and apply what it returns (`Done`, `Failed`, `Later`, `Hold`, `Gone`, `Stopped`). An exception counts as
   `Failed`, logged and shown on Plugins › Manage.

While a job runs, `Run.should_stop` decides again every `RECHECK_S` (and at once when someone presses play outside
the window). Under `bin/dev` no thread runs: `flask plugins run NAME` takes a turn (`turn`), as the server would.
"""

import time

from flask import current_app
from sqlalchemy.orm import Session

from .. import activity, background, outage, schedule
from ..plugin_host.access import core_api
from ..db import engine, write_transaction
from ..models import QueueJob, QueueStatus, utcnow
from . import ASKED, Done, Failed, Gone, Hold, Later, Stopped, registry, slots, store, walks

START_DELAY_S = 90
# How long to wait when it isn't time to work, or there's nothing to do.
WAIT_S = 30
EMPTY_S = 60
OFF_S = 120
# How long to wait for a heavy slot before looking again (a slot given back wakes it sooner).
SLOT_S = 15
# How often a running job's settings and schedule are read again.
RECHECK_S = 10
# How often a running job's progress is written for the page.
SHOW_S = 5
# A heartbeat older than this: the worker died with its process.
STALE_S = 5 * 60
# States that mean "it would work now".
WORKING = "working"
# What each queue last decided, to log it when it changes.
_decided = {}


def service_name(key):
    return f"queue:{key}"


def wake(key):
    background.wake(service_name(key))


def local_now():
    return schedule.local_now()


def switch(db, bound):
    """The queue's own switch (`Queue.on`): True, False, or `ASKED`, only what someone asked for."""
    return True if bound.spec.on is None else bound.call(bound.spec.on, db)


def decide(db, bound, now_local=None, quiet_s=None, s=None):
    """What a queue should be doing: "run", or why not (`off`, `libraries`, `unavailable`, `paused`, `busy` (a restore), `outage`, `window`,
    `watching`)."""
    spec = bound.spec
    if not bound.enabled():
        return "off"
    if bound.lacks_libraries():
        return "libraries"
    if spec.can_run is not None and not spec.can_run():
        return "unavailable"
    on = switch(db, bound)
    if not on or (on == ASKED and not store.asked(db, bound.key)):
        return "off"
    s = s or store.status(db, bound.key)
    if s.paused:
        return "paused"
    state = outage.current()
    if state.restoring or state.unconfirmed:
        return "busy"
    if state.admins is not None:
        return "outage"
    if spec.when == "anytime":
        return "run"
    return schedule.decide(schedule.load(db), now_local or local_now(), quiet_s)


def current_state(db, bound, s=None):
    """The state to show: the worker's own while it's alive, else what it would decide now."""
    s = s or store.status(db, bound.key)
    state = decide(db, bound, s=s)
    if state != "run":
        return state
    fresh = s.heartbeat_at is not None and (utcnow() - s.heartbeat_at).total_seconds() < STALE_S
    if fresh and s.state in (WORKING, "empty", "resting", "waiting"):
        return s.state
    if not current_app.config.get("NIGHTLY"):
        return "no_worker"
    return "empty" if s.queued == 0 else WORKING


def _set_state(key, state, **values):
    with write_transaction() as db:
        store.set_state(db, key, state, **values)


def _daily(bound, now):
    """Once a day: queue old failures again, prune finished jobs, fade stale reasons, and the queue's own housekeeping."""
    today = now.date().isoformat()
    with write_transaction() as db:
        store.ensure(db, bound.key)
        row = db.get(QueueStatus, bound.key)
        if row.daily_on == today:
            return
        row.daily_on = today
        store.retry_failed(db, bound.key, bound.spec.retry_failed_days, now)
        store.prune(db, bound.key, bound.spec.keep_finished_days, now)
        store.fade(db, bound, now)
    if bound.spec.daily is not None:
        bound.call(bound.spec.daily)


def turn(app, key):
    """One turn of a queue. Returns the seconds to wait before the next."""
    from ..plugin_host import state as plugin_state

    bound = registry.get(key)
    if bound is None:
        return OFF_S
    plugin_state.refresh()
    spec = bound.spec
    now = utcnow()
    with Session(engine()) as db:
        state = decide(db, bound, local_now(), activity.quiet_for())
        limit = slots.count(db) if spec.heavy else 0
        asked_only = state == "run" and switch(db, bound) == ASKED
    if _decided.get(key) != state:
        _decided[key] = state
        app.logger.info("%s: %s", service_name(key), state)
    if state != "run":
        slots.forget(key)
        if bound.enabled():
            _set_state(key, state, job_id=None, waiting_for=None)
        return OFF_S if state == "off" else WAIT_S
    if not asked_only:
        walks.turn(bound, local_now())
    _daily(bound, now)
    if spec.heavy and not slots.acquire(key, limit):
        _set_state(key, "waiting", waiting_for=slots.holder(), job_id=None)
        return SLOT_S
    try:
        return _next(app, bound, now, asked_only)
    finally:
        if spec.heavy:
            slots.release(key)


def _next(app, bound, now, asked_only=False):
    key, spec = bound.key, bound.spec
    with write_transaction() as db:
        ready = (lambda jobs: bound.call(spec.ready, db, jobs)) if spec.ready is not None else None
        job, soonest = store.claim(db, bound, now, ready, asked_only)
    if job is None:
        if soonest is not None:
            _set_state(key, "resting", job_id=None, waiting_for=None)
            return min(EMPTY_S * 10, max(5, (soonest - now).total_seconds()))
        _set_state(key, "empty", job_id=None, waiting_for=None)
        return EMPTY_S
    _set_state(key, WORKING, job_id=job.id, progress_done=job.done, progress_of=job.of, progress_note=None, waiting_for=None)
    run = Run(bound, job)
    started = time.monotonic()
    try:
        outcome = bound.call(spec.process, job, run)
    except Exception as error:  # noqa: BLE001  (logged and shown; the job is tried again or fails)
        current_app.logger.exception("%s failed on job %s", key, job.id)
        _problem(bound, error)
        outcome = Failed()
    apply(bound, job, outcome, run, time.monotonic() - started)
    _set_state(key, WORKING, job_id=None, progress_done=0, progress_of=0, progress_note=None)
    return 0


def _problem(bound, error):
    from ..plugin_host import problems, registry as plugins

    if bound.owner in plugins.available():
        problems.report(bound.owner, "failed in the background", error)


def apply(bound, job, outcome, run=None, took_s=None):
    """Write what a job's `process` returned."""
    key = bound.key
    with write_transaction() as db:
        row = db.get(QueueJob, job.id)
        if row is None or row.state != "running":
            # Taken out of the queue while it ran (its settings changed): nothing to write.
            return
        if outcome is None:
            outcome = Done()
        if isinstance(outcome, Stopped):
            store.release(db, key, job.id, *(run.shown if run is not None else (0.0, 0.0)))
        elif isinstance(outcome, Done):
            store.finish(db, key, job.id, outcome.outcome, detail=outcome.detail, result=outcome.result,
                         took_s=took_s, local_now=local_now())  # fmt: skip
        elif isinstance(outcome, Failed):
            store.fail(db, bound, job.id, outcome.why, local_now=local_now())
        elif isinstance(outcome, Later):
            store.later(db, key, job.id, outcome.until, outcome.why)
        elif isinstance(outcome, Hold):
            store.hold(db, key, job.id, outcome.data, outcome.detail)
        elif isinstance(outcome, Gone):
            store.finish(db, key, job.id, "gone", detail=outcome.detail)
        else:
            raise TypeError(f"{key}'s process returned {outcome!r}")


class Run:
    """A running job's handle to the runner (`process(ctx, job, run)`)."""

    def __init__(self, bound, job):
        self.bound = bound
        self.job = job
        self.started = time.monotonic()
        self.shown = (job.done, job.of)
        self._checked = (0.0, True)
        self._written = 0.0

    @core_api
    def should_stop(self):
        """True once the queue may no longer work: paused, turned off, a restore, the schedule, or `max_s`."""
        now = time.monotonic()
        spec = self.bound.spec
        if spec.max_s is not None and now - self.started > spec.max_s:
            return True
        at, go = self._checked
        if now - at >= RECHECK_S:
            with Session(engine()) as db:
                go = decide(db, self.bound, local_now(), activity.quiet_for()) == "run"
                row = db.get(QueueJob, self.job.id)
                go = go and row is not None and row.state == "running"
            self._checked = (now, go)
        elif go and spec.when == "nightly" and activity.quiet_for() < RECHECK_S / 2:
            # Someone just pressed play: outside the window, stop now rather than at the next check.
            with Session(engine()) as db:
                if not schedule.load(db).in_window(local_now()):
                    go = False
                    self._checked = (now, go)
        return not go

    @core_api
    def progress(self, done, of=None, note=None, force=False):
        """How far it has got, for the queue page: written at most every `SHOW_S`."""
        of = self.shown[1] if of is None else of
        self.shown = (float(done or 0), float(of or 0))
        background.still_working(("progress", self.shown[0]))
        now = time.monotonic()
        if force or now - self._written >= SHOW_S:
            self._written = now
            _set_state(self.bound.key, WORKING, job_id=self.job.id, progress_done=self.shown[0],
                       progress_of=self.shown[1], progress_note=note)  # fmt: skip

    @core_api
    def checkpoint(self, data):
        """Where to pick up if it's stopped (kept on the job)."""
        with write_transaction() as db:
            store.set_checkpoint(db, self.bound.key, self.job.id, data)

    @core_api
    def still_running(self, db):
        """Whether the job is still in the queue and running (not taken out while it ran): its row by primary key."""
        row = db.get(QueueJob, self.job.id)
        return row is not None and row.state == "running"


def _setup(key):
    def setup(app):
        with write_transaction() as db:
            store.ensure(db, key)
            store.requeue_running(db, key)

    return setup


def services():
    """A service per queue. They all start with the server; a turn does nothing but note why while its owner is
    off, so turning one on needs no restart."""
    return [
        background.Service(
            service_name(key), _step(key), start_delay_s=START_DELAY_S, error_wait_s=WAIT_S, setup=_setup(key),
            label=registry.get(key).spec.label, owner=registry.get(key).owner,
        )  # fmt: skip
        for key in registry.every()
    ]


def _step(key):
    def step(app):
        return turn(app, key)

    return step


def take_turn(app, key):
    """One turn now (`flask plugins run`): `(state it ended in, seconds it would wait)`."""
    wait = turn(app, key)
    with Session(engine()) as db:
        return store.status(db, key).state, wait

