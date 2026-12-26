"""Walks: a queue's way through a whole table, in keyset batches by primary key, queuing what nothing else did
(`Walk`). The core reads each batch's ids in the owner's scope (so its manifest's `Read` and approved `Scan` apply)
and hands them to the walk's `rows(ctx, db, ids)`, which reads what it needs of them by primary key; the cursor and
the version it walks for are in `queue_walks`, by primary key.

Each walk is approved as a table scan when it's designed (docs/plans/…-plugin-queues.md, "Table scans and
approvals"); the host refuses a walk whose `scan` isn't one of its manifest's `Scan`s on that table.
"""

from datetime import datetime

from sqlalchemy import select

from ..db import write_transaction
from ..models import Base, QueueWalk
from ..schedule import night_of
from . import store


def _version(walk):
    return str(walk.version()) if walk.version is not None else None


def _row(db, key, walk):
    row = db.get(QueueWalk, (key, walk.name))
    if row is None:
        row = QueueWalk(queue=key, walk=walk.name, after=0, active=walk.every != "asked", version=_version(walk))
        db.add(row)
        db.flush()
    return row


def restart(db, key, walk):
    """Start a walk over, from the first row."""
    row = _row(db, key, walk)
    row.after, row.active, row.done_on, row.version = 0, True, None, _version(walk)


def due(row, walk, local_now):
    """Whether a walk has work to do now."""
    if row.active:
        return True
    if walk.every == "night":
        return row.done_on != night_of(local_now)
    if walk.every == "once":
        return row.version != _version(walk)
    return False


def turn(bound, local_now):
    """Take up to `per_turn` batches of each of the queue's walks that's due. Returns how many it queued."""
    queued = 0
    for walk in bound.spec.walks:
        with write_transaction() as db:
            row = _row(db, bound.key, walk)
            if not due(row, walk, local_now):
                continue
            starting = not row.active or row.after == 0
            if not row.active:
                row.after, row.active, row.version = 0, True, _version(walk)
            after = row.after
            if starting and walk.before is not None:
                with bound.scope():
                    walk.before(bound.context(), db)
        queued += _batches(bound, walk, after, local_now)
    return queued


def _batches(bound, walk, after, local_now):
    key = Base.metadata.tables[walk.table].c.id
    queued = 0
    ctx = bound.context()
    for _ in range(walk.per_turn):
        with ctx.read() as read:
            ids = list(read.scalars(select(key).where(key > after).order_by(key).limit(walk.batch)))
            items = list(walk.rows(ctx, read, ids) or []) if ids else []
            last = ids[-1] if ids else None
        with write_transaction() as db:
            if items:
                queued += store.enqueue(db, bound, items, again=walk.again)
            row = _row(db, bound.key, walk)
            if last is None:
                row.after, row.active = 0, False
                row.done_on = night_of(local_now) if isinstance(local_now, datetime) else None
                return queued
            row.after = after = last
    return queued


def state(db, key, walk):
    """`(active, after)` of a walk, for the page."""
    row = db.get(QueueWalk, (key, walk.name))
    return (bool(row.active), row.after) if row is not None else (walk.every != "asked", 0)
