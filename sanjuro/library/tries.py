"""Trying the watcher's full scan again when the videos' folder wasn't there, or went away during it: a drive that's unplugged, or a
network folder that dropped out. It waits longer each time (`WAITS`).

`scan_full_started` says when the watcher last started a full scan, and keeps it from starting another that night. `again` takes that back,
and says in `scan_full_again` how many times it's been tried and when to try next. Both are settings, read and written by key.
"""

import json
from datetime import datetime, timedelta

from ..models import Setting
from ..settings import get_setting, set_setting

# The watcher's name as a service (`watch.SERVICE`).
WATCHER = "library-watch"
# When the watcher last started a full scan (UTC, ISO): one a night, even if it was stopped or failed for another reason.
FULL_STARTED = "scan_full_started"
# {"tries": how many, "at": when to try next (UTC, ISO)}.
AGAIN = "scan_full_again"
WAITS = tuple(timedelta(minutes=m) for m in (5, 10, 20, 40, 60))


def parse(raw):
    """`(tries, when to try next)` from the setting, `(0, None)` when there's nothing to try again."""
    try:
        found = json.loads(raw or "null")
        return int(found["tries"]), datetime.fromisoformat(found["at"])
    except (ValueError, TypeError, KeyError):
        return 0, None


def again(db, now):
    """Have the watcher try again later. Returns how long that is. In the caller's write transaction; `now` is naive UTC."""
    tries, at = parse(get_setting(db, AGAIN))
    if at is None or now - at > WAITS[-1]:
        tries = 0  # left from another night
    wait = WAITS[min(tries, len(WAITS) - 1)]
    set_setting(db, AGAIN, json.dumps({"tries": tries + 1, "at": (now + wait).isoformat()}))
    not_started(db)
    return wait


def not_started(db):
    """Take back that the watcher started one. In the caller's write transaction."""
    _drop(db, FULL_STARTED)


def done(db):
    """A full scan has finished: there's nothing to try again. In the caller's write transaction."""
    _drop(db, AGAIN)


def _drop(db, key):
    row = db.get(Setting, key)
    if row is not None:
        db.delete(row)
