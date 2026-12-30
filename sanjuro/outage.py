"""Outages: while one is on, pages answer 503 and background work waits (docs/plans/2026-12-20-19-14-07-outage.md).

There's one while a backup is being restored (its run in `backup_runs`), and while an admin has switched one on (the
`outage` setting, kept through restores and never in a backup). During a restore nobody gets in; during an admin's
outage admins still do. There's a third kind: while a version is being tried after an update, nobody gets in and work waits, as
whatever was done would be lost if it's undone (`updating.unconfirmed`, a file of the launcher's).

Each process keeps what it knows in memory (`current`), read from the database the first time it's needed and again
when something says it changed. A request reads only memory. Whatever changes it calls `changed` after its commit:
this process reads it again, and tells background work and the web server (`channel`) to do the same. A message only
ever says "read it again", so one that's lost or late can't leave a process wrong for longer than it takes to start:
each reads as it starts.

Reads: the active backup run's kind, a seek on `ix_backup_runs_active`; the setting, by its key.
"""

import json
import threading
from dataclasses import dataclass
from datetime import datetime

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import channel, updating
from .db import after_commit, engine

KEY = "outage"
MESSAGE_MAX = 500
_EXTENSION = "sanjuro.outage"


@dataclass(frozen=True)
class Switched:
    """An admin's outage."""

    message: str
    since: datetime  # naive UTC
    by: int | None  # the account that switched it on; None from a `flask` command


@dataclass(frozen=True)
class State:
    restoring: bool = False
    admins: Switched | None = None
    unconfirmed: bool = False

    @property
    def on(self):
        """Background work waits."""
        return self.restoring or self.unconfirmed or self.admins is not None


class _Copy:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = None


def _copy(app):
    copy = app.extensions.get(_EXTENSION)
    if copy is None:
        copy = app.extensions.setdefault(_EXTENSION, _Copy())
    return copy


def current(app=None):
    """What this process knows: from memory, read the first time."""
    copy = _copy(app or current_app)
    state = copy.state
    if state is not None and state.unconfirmed and not updating.unconfirmed(app):
        # The launcher doesn't say so: it only deletes its file, which is looked for while there was one.
        with copy.lock:
            if copy.state is state:
                copy.state = None
            state = copy.state
    if state is None:
        with copy.lock:
            if copy.state is None:
                copy.state = _read()
            state = copy.state
    return state


def reload():
    """Read it again."""
    copy = _copy(current_app)
    with copy.lock:
        copy.state = _read()


def _read():
    from .models import BackupRun, Setting

    with Session(engine()) as read:
        restoring = read.scalar(select(BackupRun.kind).where(BackupRun.active == 1)) == "restore"
        raw = read.scalar(select(Setting.value).where(Setting.key == KEY))
    return State(restoring=restoring, admins=_parse(raw), unconfirmed=updating.unconfirmed())


def _parse(raw):
    if not raw:
        return None
    try:
        found = json.loads(raw)
        return Switched(str(found.get("message") or ""), datetime.fromisoformat(found["since"]), found.get("by"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return Switched("", datetime(1970, 1, 1), None)  # still on: switching it off writes a good one


def changed():
    """After a commit that started or ended one: read it again here, and have the others do the same."""
    reload()
    channel.tell("outage")
    channel.tell_server("outage")


@channel.handles("outage")
@channel.handles("outage", at=channel.SERVER)
def _told():
    reload()


def switch_on(db, message, by=None):
    """An admin's outage, in the caller's write transaction. Switching it on again changes the message and keeps
    since when."""
    from .models import Setting, utcnow

    message = " ".join((message or "").split())[:MESSAGE_MAX]
    row = db.get(Setting, KEY)
    before = _parse(row.value) if row is not None else None
    since = before.since if before is not None else utcnow()
    value = json.dumps({"message": message, "since": since.isoformat(), "by": before.by if before is not None else by})
    if row is None:
        db.add(Setting(key=KEY, value=value))
    else:
        row.value = value
    after_commit(changed)


def switch_off(db):
    """End an admin's outage, in the caller's write transaction. False when there wasn't one."""
    from .models import Setting

    row = db.get(Setting, KEY)
    if row is None:
        return False
    db.delete(row)
    after_commit(changed)
    return True
