"""For tests of plugins' queues (`sanjuro.queues`): run the next job now, whatever the schedule, as the runner would,
and read a queue in order."""

from sqlalchemy import event

from sanjuro.db import engine, get_db, write_transaction
from sanjuro.models import utcnow
from sanjuro.queues import registry, runner, store


class Unstopped(runner.Run):
    """A run nothing stops (the schedule, a missing program), as `run_once` takes it."""

    def should_stop(self):
        return False


def run_once(key):
    """Take the next job and run it, whatever the window: `(job, what process returned)`, or None when nothing's
    queued. Inside an app context."""
    bound = registry.get(key)
    with write_transaction() as db:
        job, _soonest = store.claim(db, bound, utcnow())
    if job is None:
        return None
    run = Unstopped(bound, job)
    outcome = bound.call(bound.spec.process, job, run)
    runner.apply(bound, job, outcome, run, 1.0)
    return job, outcome


def page(db, key, state="queued"):
    return store.page(db, key, state)


def job_of(db, key, subject, kind=None, part=0):
    bound = registry.get(key)
    return store.jobs_for(db, key, kind or bound.spec.subject, [subject]).get((subject, part))


def status(key):
    db = get_db()
    db.rollback()
    return store.status(db, key)


def statements(app, client, url):
    """How many statements a page takes."""
    seen = []
    with app.app_context():
        target = engine()

    def count(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    event.listen(target, "before_cursor_execute", count)
    try:
        assert client.get(url).status_code == 200, url
    finally:
        event.remove(target, "before_cursor_execute", count)
    return len(seen)
