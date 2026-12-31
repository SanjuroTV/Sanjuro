"""What's left of setting up a new server (docs/plans/2026-12-24-12-20-12-welcome.md).

The `welcome` setting says what the admin is still to be shown: after the first account is made, who can join and the
intro (`{"kind": "new"}`, with `"plugins": id` once some are being installed, and `"settled": true` when that step is over,
which the first scan waits for); after a new server's restore, how it went (`{"kind": "restore", "run": id}`). Leaving it for
Home forgets it, and that ends the setup. A server set up before this has none. It's never in a backup, and a later
restore drops it.

Until the setup has ended, nothing but its pages answers (`_setting_up` in `sanjuro/__init__.py` asks `unfinished` on
each request). That reads `max(users.id)` and the setting by its key, one seek each. Once it has ended, which is for
good, each process remembers it and reads nothing.
"""

import json

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import helper
from .db import engine
from .models import Setting, User
from .settings import get_setting, set_setting

KEY = "welcome"
NEW = "new"
RESTORE = "restore"
# `unfinished`: there's no account yet.
NO_ACCOUNT = "no-account"
_ENDED = "sanjuro_set_up"


def pending(db):
    """What's still to be shown, or None."""
    raw = get_setting(db, KEY)
    try:
        found = json.loads(raw) if raw else None
    except ValueError:
        return None
    return found if isinstance(found, dict) and found.get("kind") in (NEW, RESTORE) else None


def unfinished():
    """How far setting up this server is: NO_ACCOUNT, NEW or RESTORE (its admin still has pages to see), or None once
    it has ended. In a session of its own, so the request's is left as it was."""
    if current_app.extensions.get(_ENDED):
        return None
    with Session(engine()) as read:
        if read.scalar(select(func.max(User.id))) is None:
            return NO_ACCOUNT
        found = pending(read)
    if found is not None:
        return found["kind"]
    current_app.extensions[_ENDED] = True
    return None


def begin(db, kind, run=None):
    """In the caller's write transaction."""
    set_setting(db, KEY, json.dumps({"kind": kind, "run": run} if run is not None else {"kind": kind}))


def note(db, **more):
    """Add to what's kept of a new library's setup. In the caller's write transaction."""
    found = pending(db)
    if found is not None and found["kind"] == NEW:
        set_setting(db, KEY, json.dumps({**found, **more}))


def may_scan(db):
    """Whether scans may start by themselves: there's an account, a new library's plugins are settled, as background work
    can't load them during a scan, and the folder of videos is chosen, where that's done in the setup (`helper`). Two seeks."""
    if db.scalar(select(func.max(User.id))) is None:
        return False
    found = pending(db)
    if found is not None and found["kind"] == NEW and not found.get("settled"):
        return False
    chosen = helper.folder_chosen()
    # A helper that doesn't answer holds up only a server that's being set up.
    return chosen or (chosen is None and found is None)


def finish(db):
    """In the caller's write transaction."""
    row = db.get(Setting, KEY)
    if row is not None:
        db.delete(row)
