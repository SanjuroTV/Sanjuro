"""Every queue's jobs (`queue_jobs`) and rows (`queue_status`): the only code that writes them. Runs in the core's
scope; plugins reach it through `ctx.queue(name)` (`queues.handle`).

Reads (docs/plans/2026-12-09-21-40-27-plugin-queues.md, "Tables"): a queue's jobs in order are a range of
`ix_queue_jobs_queue` from `queue = ? AND state = ?`, keyset on `(rank, id)`; finished ones a range of
`ix_queue_jobs_finished`, read backwards, and failed ones of `ix_queue_jobs_failed`; a subject's jobs `queue = ? AND subject_kind = ? AND subject_id IN (...)`
on `uq_queue_jobs_subject`, in chunks of 500; the queue's row by primary key. The totals are the triggers',
so nothing here counts a queue.
"""

from dataclasses import fields
from datetime import timedelta

from sqlalchemy import DateTime, bindparam, delete, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..models import QueueJob, QueueStatus, QueueWalk, utcnow
from ..schedule import night_of
from . import ASKED, BAND, FRONT, MOVED, Item, Job, Status

CHUNK = 500
PAGE = 50
# How far past the head `claim` looks for a job that may run (one waiting to try again stays where it is).
LOOKAHEAD = 50
PRUNE_BATCH = 500
# How far `failed_count` counts.
FAILED_MAX = 100


def job_of(row):
    return Job(
        id=row.id, queue=row.queue, kind=row.subject_kind, subject=row.subject_id, part=row.subject_part,
        state=row.state, rank=row.rank, reason=row.reason, tier=row.tier, weight=row.weight, attempts=row.attempts,
        retry_at=row.retry_at, data=row.data, checkpoint=row.checkpoint, result=row.result, done=row.done, of=row.of,
        outcome=row.outcome, detail=row.detail, queued_at=row.queued_at, finished_at=row.finished_at,
        took_s=row.took_s, moved_by=row.moved_by,
    )  # fmt: skip


_STATUS_FIELDS = [f.name for f in fields(Status)]


def status_of(row):
    return Status(**{name: getattr(row, name) for name in _STATUS_FIELDS})


def ensure(db, key):
    """The queue's row, made the first time it's needed (the triggers count into it)."""
    db.execute(sqlite_insert(QueueStatus).values(queue=key, state="idle").on_conflict_do_nothing())


def status(db, key):
    row = db.get(QueueStatus, key)
    if row is None:
        ensure(db, key)
        db.flush()
        row = db.get(QueueStatus, key)
    return status_of(row)


def rank_for(spec, reason, at, tier=0, offset=0.0):
    if reason == ASKED:
        # In the moved ones' band, whose ranks are all before the moment they were moved: after those, in turn.
        return at.timestamp() + offset
    bands = spec.bands()
    if reason not in bands:
        raise ValueError(f"{spec.name} has no reason {reason!r}")
    band = bands[reason] if reason == MOVED else tier * len(bands) + bands[reason]
    return band * BAND + at.timestamp() + offset


def _head_rank(db, key):
    """The first queued job's rank: one seek on `ix_queue_jobs_queue`."""
    return db.scalar(
        select(QueueJob.rank).where(QueueJob.queue == key, QueueJob.state == "queued").order_by(QueueJob.rank, QueueJob.id).limit(1)
    )


def asked(db, key):
    """Whether something moved to the front or asked for is waiting or running. Those come before everything else, so it's
    the first queued job and the first running one: a seek each on `ix_queue_jobs_queue`."""
    return any(
        db.scalar(
            select(QueueJob.reason).where(QueueJob.queue == key, QueueJob.state == state).order_by(QueueJob.rank, QueueJob.id).limit(1)
        ) in FRONT
        for state in ("queued", "running")
    )  # fmt: skip


def _front_rank(db, key, now, offset=0.0):
    floor = now.timestamp()
    head = _head_rank(db, key)
    return min(head if head is not None else floor, floor) - 1 + offset


def _rows_for(db, key, kind, ids):
    """`{(subject id, part): row}` for these subjects: `uq_queue_jobs_subject`, in chunks."""
    found = {}
    ids = list(dict.fromkeys(ids))
    for start in range(0, len(ids), CHUNK):
        chunk = ids[start : start + CHUNK]
        for row in db.scalars(
            select(QueueJob).where(QueueJob.queue == key, QueueJob.subject_kind == kind, QueueJob.subject_id.in_(chunk))
        ):
            found[(row.subject_id, row.subject_part)] = row
    return found


def _item(value):
    if isinstance(value, Item):
        return value
    if isinstance(value, dict):
        return Item(**value)
    return Item(*value)


def enqueue(db, bound, items, *, again=False, now=None, user_id=None):
    """Queue subjects, or move them up. `items`: `Item`s (or `(id, reason)`), in the order they run when their
    bands are equal. A queued job keeps the better rank; running and held jobs stay as they are; a finished one is
    queued again only with `again`. Reason "moved" puts them just before the head, in order,
    and "asked" after what's already moved or asked for. Returns how many were
    queued or moved."""
    spec, key = bound.spec, bound.key
    items = [_item(i) for i in items]
    if not items:
        return 0
    now = now or utcnow()
    ensure(db, key)
    changed = 0
    by_kind = {}
    for offset, item in enumerate(items):
        kind = item.kind or spec.subject
        if kind not in spec.subjects:
            raise ValueError(f"{spec.name} holds no {kind!r}")
        by_kind.setdefault(kind, []).append((offset, item))
    moved = sum(1 for i in items if i.reason == MOVED)
    front = _front_rank(db, key, now) - moved * 1e-3 if moved else None
    for kind, entries in by_kind.items():
        rows = _rows_for(db, key, kind, [item.id for _o, item in entries])
        for offset, item in entries:
            if item.reason == MOVED:
                rank = front + offset * 1e-3
            else:
                rank = rank_for(spec, item.reason, now, item.tier, offset * 1e-3)
            row = rows.get((item.id, item.part))
            if row is None:
                row = QueueJob(
                    queue=key, subject_kind=kind, subject_id=item.id, subject_part=item.part, state="queued",
                    rank=rank, reason=item.reason, tier=item.tier, weight=item.weight or 0.0, attempts=0,
                    data=item.data, queued_at=now, done=0.0, of=0.0,
                    moved_by=user_id if item.reason == MOVED else None,
                )  # fmt: skip
                db.add(row)
                rows[(item.id, item.part)] = row
                changed += 1
            elif row.state == "queued" and item.reason != MOVED and row.tier != item.tier and row.reason != MOVED:
                # A signal moves a job up within the tier it's in (`retier` moves it across).
                rank = rank_for(spec, item.reason, now, row.tier, offset * 1e-3)
                if rank < row.rank:
                    row.rank, row.reason, row.queued_at, row.retry_at = rank, item.reason, now, None
                    changed += 1
            elif row.state == "queued" and (item.reason == MOVED or row.reason != MOVED) and rank < row.rank:
                row.rank, row.reason, row.queued_at, row.retry_at = rank, item.reason, now, None
                if item.reason == MOVED:
                    row.moved_by = user_id
                changed += 1
            elif row.state == "finished" and again:
                row.state, row.rank, row.reason, row.tier, row.queued_at = "queued", rank, item.reason, item.tier, now
                row.weight = item.weight or row.weight
                row.attempts, row.retry_at, row.outcome, row.detail, row.finished_at, row.took_s = 0, None, None, None, None, None
                row.checkpoint, row.result, row.done, row.of = None, None, 0.0, 0.0
                if item.data is not None:
                    row.data = item.data
                row.moved_by = user_id if item.reason == MOVED else None
                changed += 1
    db.flush()
    return changed


def get(db, key, job_id):
    row = db.get(QueueJob, job_id)
    return row if row is not None and row.queue == key else None


def to_front(db, key, job_id, user_id=None, now=None):
    """Put a queued job just before the head. Returns False when it isn't queued."""
    row = get(db, key, job_id)
    if row is None or row.state != "queued":
        return False
    head = _head_rank(db, key)
    if head is not None and head == row.rank:
        row.reason, row.moved_by = MOVED, user_id
        return True
    row.rank = _front_rank(db, key, now or utcnow())
    row.reason, row.moved_by, row.retry_at = MOVED, user_id, None
    return True


def again(db, key, job_id, user_id=None, now=None, checkpoint=None):
    """Queue a finished or held job again, at the front (Run again; someone chose), with `checkpoint` to pick up
    from. Returns False when it's running or gone."""
    row = get(db, key, job_id)
    if row is None or row.state in ("running",):
        return False
    if row.state == "queued":
        if checkpoint is not None:
            row.checkpoint = checkpoint
        return to_front(db, key, job_id, user_id, now)
    row.state, row.rank, row.reason, row.moved_by = "queued", _front_rank(db, key, now or utcnow()), MOVED, user_id
    row.attempts, row.retry_at, row.outcome, row.detail, row.finished_at, row.took_s = 0, None, None, None, None, None
    row.done, row.of, row.checkpoint = 0.0, 0.0, checkpoint
    return True


def forget(db, key, kind, ids, part=None):
    """Take these subjects' jobs out, whatever their state. `part` None: all of a subject's parts."""
    rows = _rows_for(db, key, kind, ids)
    for (_sid, row_part), row in rows.items():
        if part is None or row_part == part:
            db.delete(row)
    db.flush()


def jobs_for(db, key, kind, ids):
    """`{(subject id, part): Job}`."""
    return {k: job_of(row) for k, row in _rows_for(db, key, kind, ids).items()}


def job(db, key, job_id):
    row = get(db, key, job_id)
    return job_of(row) if row is not None else None


def retier(db, bound, kind, tiers):
    """Move queued jobs to another tier (`{subject id: tier}`), keeping their reason and when they were queued.
    Moved jobs stay first."""
    bands = bound.spec.bands()
    for (sid, _part), row in _rows_for(db, bound.key, kind, list(tiers)).items():
        tier = tiers[sid]
        if row.state != "queued" or row.tier == tier:
            continue
        row.tier = tier
        if row.reason != MOVED and row.reason in bands:
            row.rank += ((tier * len(bands) + bands[row.reason]) - int(row.rank // BAND)) * BAND
    db.flush()


def finish(db, key, job_id, outcome, *, detail=None, result=None, took_s=None, now=None, local_now=None, counts=None):
    """Finished with `outcome`. A "done" job (or `counts`) counts toward the night it finished in."""
    row = get(db, key, job_id)
    if row is None or row.state == "finished":
        return False
    row.state, row.outcome, row.detail, row.finished_at = "finished", outcome, detail, now or utcnow()
    row.retry_at = None
    if result is not None:
        row.result = result
    if took_s is not None:
        row.took_s = took_s
    row.checkpoint = None
    if (outcome == "done" if counts is None else counts) and local_now is not None:
        count_night(db, key, local_now, row.weight)
    return True


def hold(db, key, job_id, data=None, detail=None):
    row = get(db, key, job_id)
    if row is None:
        return False
    row.state, row.retry_at, row.detail = "held", None, detail
    if data is not None:
        row.data = data
    return True


def release(db, key, job_id, done=0.0, of=0.0):
    """A stopped job, back at its place: it picks up from its checkpoint."""
    row = get(db, key, job_id)
    if row is None or row.state != "running":
        return False
    row.state, row.done, row.of = "queued", done, of
    return True


def later(db, key, job_id, until, why=None):
    row = get(db, key, job_id)
    if row is None:
        return False
    row.state, row.retry_at = "queued", until
    if why is not None:
        row.detail = why
    return True


def fail(db, bound, job_id, why, now=None, local_now=None):
    """Try again after the queue's backoff, or finish as failed after its `attempts`."""
    spec = bound.spec
    row = get(db, bound.key, job_id)
    if row is None:
        return False
    now = now or utcnow()
    row.attempts += 1
    if row.attempts >= spec.attempts:
        return finish(db, bound.key, job_id, "failed", detail=why, now=now, local_now=local_now)
    wait = spec.backoff_s[min(row.attempts, len(spec.backoff_s)) - 1]
    row.state, row.retry_at, row.detail = "queued", now + timedelta(seconds=wait), why
    return True


def set_checkpoint(db, key, job_id, checkpoint):
    db.execute(update(QueueJob).where(QueueJob.id == job_id, QueueJob.queue == key).values(checkpoint=checkpoint))


def page(db, key, state="queued", after=None, limit=PAGE):
    """A queue's jobs in `state`, in order: `limit` after `(rank, id)`."""
    query = select(QueueJob).where(QueueJob.queue == key, QueueJob.state == state)
    if after is not None:
        rank, job_id = after
        query = query.where((QueueJob.rank > rank) | ((QueueJob.rank == rank) & (QueueJob.id > job_id)))
    return [job_of(r) for r in db.scalars(query.order_by(QueueJob.rank, QueueJob.id).limit(limit))]


def running(db, key):
    """The running job, or None: the start of the `running` range."""
    row = db.scalars(
        select(QueueJob).where(QueueJob.queue == key, QueueJob.state == "running").order_by(QueueJob.rank, QueueJob.id).limit(1)
    ).first()
    return job_of(row) if row is not None else None


def finished(db, key, limit=20):
    """Recently finished, newest first, but for what failed (`failed` has those): `ix_queue_jobs_finished` read
    backwards, past the failed ones."""
    rows = db.scalars(
        select(QueueJob)
        .where(QueueJob.queue == key, QueueJob.state == "finished", QueueJob.outcome.is_distinct_from("failed"))
        .order_by(QueueJob.finished_at.desc(), QueueJob.id.desc())
        .limit(limit)
    )
    return [job_of(r) for r in rows]


def claim(db, bound, now, ready=None, asked_only=False):
    """Take the first job that may run now: of the next `LOOKAHEAD`, the first `lookahead` whose `retry_at` has
    passed, and of those the first `ready` (the queue's, `{job id: until or False}` for those that can't) doesn't
    hold. `asked_only`: of those moved to the front or asked for, which come first. Returns `(job or None, soonest time one
    may run, or None)`."""
    key, spec = bound.key, bound.spec
    rows = list(
        db.scalars(
            select(QueueJob)
            .where(QueueJob.queue == key, QueueJob.state == "queued")
            .order_by(QueueJob.rank, QueueJob.id)
            .limit(max(spec.lookahead, LOOKAHEAD))
        )
    )
    soonest = None
    candidates = []
    for row in rows:
        if asked_only and row.reason not in FRONT:
            break
        if row.retry_at is not None and row.retry_at > now:
            soonest = row.retry_at if soonest is None else min(soonest, row.retry_at)
            continue
        candidates.append(row)
    candidates = candidates[: max(1, spec.lookahead)]
    held = ready([job_of(r) for r in candidates]) if ready is not None and candidates else {}
    for row in candidates:
        until = (held or {}).get(row.id)
        if until is False:
            continue
        if until is not None:
            soonest = until if soonest is None else min(soonest, until)
            continue
        row.state = "running"
        db.flush()
        return job_of(row), soonest
    return None, soonest


def requeue_running(db, key):
    """Running jobs left by a server that stopped: back in the queue at their place."""
    db.execute(update(QueueJob).where(QueueJob.queue == key, QueueJob.state == "running").values(state="queued"))


def set_state(db, key, state=None, **values):
    ensure(db, key)
    if state is not None:
        values["state"] = state
    values["heartbeat_at"] = utcnow()
    db.execute(update(QueueStatus).where(QueueStatus.queue == key).values(**values))


def set_paused(db, key, paused):
    ensure(db, key)
    db.execute(update(QueueStatus).where(QueueStatus.queue == key).values(paused=paused))


def count_night(db, key, local_now, weight):
    row = db.get(QueueStatus, key)
    if row is None:
        return
    night = night_of(local_now)
    if row.night != night:
        if row.night is not None:
            row.last_night, row.last_night_done, row.last_night_weight = row.night, row.night_done, row.night_weight
        row.night, row.night_done, row.night_weight = night, 0, 0.0
    row.night_done += 1
    row.night_weight += weight or 0.0


def last_night(s, local_now):
    """`(jobs, weight)` done in the night before this one."""
    night = night_of(local_now)
    previous = night_of(local_now - timedelta(days=1))
    if s.night == previous:
        return s.night_done, s.night_weight
    if s.night == night and s.last_night == previous:
        return s.last_night_done, s.last_night_weight
    return 0, 0.0


def _failed(what, rest=""):
    """A read of a queue's failed jobs on `ix_queue_jobs_failed`, which is named: left to choose, SQLite takes
    `ix_queue_jobs_finished` and reads every finished job. What the index holds is spelled out, not bound, so SQLite
    can tell that it applies."""
    return text(
        f"SELECT {what} FROM queue_jobs INDEXED BY ix_queue_jobs_failed"
        f" WHERE queue = :queue AND state = 'finished' AND outcome = 'failed' {rest} LIMIT :limit"
    )


FAILED_NEWEST = _failed("*", "ORDER BY finished_at DESC, id DESC")
FAILED_BEFORE = _failed("*", "AND finished_at < :before").bindparams(bindparam("before", type_=DateTime))
FAILED_COUNT = text(f"SELECT count(*) FROM ({_failed('id').text})")


def failed(db, key, limit=20):
    """Jobs that failed every attempt, newest first: `ix_queue_jobs_failed` read backwards."""
    rows = db.scalars(select(QueueJob).from_statement(FAILED_NEWEST), {"queue": key, "limit": limit})
    return [job_of(r) for r in rows]


def failed_count(db, key):
    """How many jobs failed every attempt, counted no further than `FAILED_MAX`."""
    return db.scalar(FAILED_COUNT, {"queue": key, "limit": FAILED_MAX})


def retry_failed(db, key, days, now=None):
    """Queue the jobs that failed more than `days` ago again, at their old place and with all their attempts: what
    was wrong may be right by now. Ranges at the start of `ix_queue_jobs_failed`, a batch at a time. Returns how
    many."""
    cutoff = (now or utcnow()) - timedelta(days=days)
    total = 0
    while True:
        rows = list(db.scalars(select(QueueJob).from_statement(FAILED_BEFORE), {"queue": key, "before": cutoff, "limit": PRUNE_BATCH}))
        if not rows:
            return total
        for row in rows:
            row.state, row.attempts = "queued", 0
            row.outcome, row.detail, row.finished_at, row.took_s = None, None, None, None
            row.done, row.of = 0.0, 0.0
        db.flush()
        total += len(rows)


def next_try(db, key):
    """When the first of the next `LOOKAHEAD` jobs that failed is tried again, or None: one range of
    `ix_queue_jobs_queue`."""
    return min((j.retry_at for j in page(db, key, limit=LOOKAHEAD) if j.attempts and j.retry_at is not None), default=None)


def prune(db, key, days, now=None):
    """Delete finished jobs older than `days`: ranges at the start of `ix_queue_jobs_finished`, a batch at a time."""
    cutoff = (now or utcnow()) - timedelta(days=days)
    total = 0
    while True:
        ids = list(
            db.scalars(
                select(QueueJob.id)
                .where(QueueJob.queue == key, QueueJob.state == "finished", QueueJob.finished_at < cutoff)
                .limit(PRUNE_BATCH)
            )
        )
        if not ids:
            return total
        db.execute(delete(QueueJob).where(QueueJob.id.in_(ids)))
        total += len(ids)


def fade(db, bound, now=None):
    """Reasons that fade (`Reason.fades_to`) and have been in the queue longer than their `after_days` become the
    one they fade to, keeping when they were queued. Reads each fading band of each tier: ranges of
    `ix_queue_jobs_queue`."""
    spec, key = bound.spec, bound.key
    now = now or utcnow()
    bands = spec.bands()
    width = len(bands)
    for reason in spec.reasons:
        if not reason.fades_to:
            continue
        cutoff = now - timedelta(days=reason.after_days)
        for tier in range(max(1, len(spec.tiers))):
            band = tier * width + bands[reason.key]
            stale = db.scalars(
                select(QueueJob).where(
                    QueueJob.queue == key, QueueJob.state == "queued",
                    QueueJob.rank >= band * BAND, QueueJob.rank < (band + 1) * BAND,
                    QueueJob.queued_at < cutoff,
                )  # fmt: skip
            ).all()
            for row in stale:
                row.rank = row.rank - band * BAND + (tier * width + bands[reason.fades_to]) * BAND
                row.reason = reason.fades_to
    db.flush()


def delete_queues(db, owner):
    """Everything of an owner's queues (`"<owner>.<name>"`; it was uninstalled, and its code may be gone): ranges of
    `uq_queue_jobs_subject` and the primary keys."""
    for table in (QueueJob, QueueWalk, QueueStatus):
        db.execute(delete(table).where(table.queue >= f"{owner}.", table.queue < f"{owner}/"))  # `/` follows `.`
