"""`ctx.queue(name)`: a plugin's handle on one of its queues. Every call runs in the core's scope (`core_api`), and
reaches only that queue: the key comes from the plugin's own name. Calls that change the queue take the caller's
write session; those that read, its read session. Jobs and the status come back as copies (`Job`, `Status`)."""

from functools import wraps

from ..plugin_host.access import core_api
from . import registry, runner, store, walks


def _writes(fn):
    """A call that changes the queue: in the core's scope, flushed there (a flush in the plugin's would be
    refused)."""

    @core_api
    @wraps(fn)
    def run(self, db, *args, **kwargs):
        found = fn(self, db, *args, **kwargs)
        db.flush()
        return found

    return run


class QueueHandle:
    def __init__(self, owner, name):
        self.bound = registry.get(f"{owner}.{name}")
        if self.bound is None:
            raise KeyError(f"{owner} has no queue named {name}")
        self.key = self.bound.key
        self.spec = self.bound.spec

    def _kind(self, kind):
        return kind or self.spec.subject

    @_writes
    def enqueue(self, db, items, *, again=False, now=None, user_id=None):
        """Queue `Item`s (or `(id, reason)`), or move them up; `again` queues finished ones again. Returns how many
        were queued or moved."""
        return store.enqueue(db, self.bound, items, again=again, now=now, user_id=user_id)

    @_writes
    def to_front(self, db, job_id, user_id=None):
        return store.to_front(db, self.key, job_id, user_id)

    @_writes
    def again(self, db, job_id, user_id=None, checkpoint=None):
        """A finished or held job, queued again at the front, to pick up from `checkpoint`."""
        return store.again(db, self.key, job_id, user_id, checkpoint=checkpoint)

    @_writes
    def finish(self, db, job_id, outcome, detail=None, result=None):
        """Finish a job by hand (a held one someone decided)."""
        return store.finish(db, self.key, job_id, outcome, detail=detail, result=result)

    @_writes
    def forget(self, db, ids, kind=None, part=None):
        """Take these subjects' jobs out of the queue, whatever their state."""
        store.forget(db, self.key, self._kind(kind), list(ids), part)

    @_writes
    def retier(self, db, tiers, kind=None):
        """Move queued jobs to another tier: `{subject id: tier}`."""
        store.retier(db, self.bound, self._kind(kind), dict(tiers))

    @core_api
    def jobs_for(self, db, ids, kind=None):
        """`{(subject id, part): Job}` for these subjects."""
        return store.jobs_for(db, self.key, self._kind(kind), list(ids))

    @core_api
    def job(self, db, job_id):
        return store.job(db, self.key, job_id)

    @core_api
    def status(self, db):
        return store.status(db, self.key)

    @core_api
    def state(self, db):
        """What the queue is doing, as its page says it (`working`, `empty`, `paused`, `window`…)."""
        return runner.current_state(db, self.bound)

    @core_api
    def last_night(self, db):
        """`(jobs, weight)` done last night."""
        return store.last_night(store.status(db, self.key), runner.local_now())

    @_writes
    def restart_walk(self, db, name):
        """Start one of its walks over, from the first row."""
        walk = next(w for w in self.spec.walks if w.name == name)
        walks.restart(db, self.key, walk)

    @core_api
    def walking(self, db, name):
        """Whether one of its walks is under way."""
        walk = next(w for w in self.spec.walks if w.name == name)
        return walks.state(db, self.key, walk)[0]

    def wake(self):
        """Take its next turn now (work was queued to the front)."""
        runner.wake(self.key)
