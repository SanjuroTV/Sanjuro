"""Trying a full scan again that didn't get to its end.

- The watcher's, when the videos' folder wasn't there, or went away during it: a drive that's unplugged, or a network folder that
  dropped out. It waits longer each time (`WAITS`).
- Anyone's that was cut off with Sanjuro itself, by a power cut or a restart (`cut_off`). The first time it starts again at once. If that's
  cut off too, it waits as above, as the scan may be what brings the server down.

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
# Set while a full scan that was cut off waits to be started again.
CUT_OFF = "scan_full_cut_off"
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
    tries = _tries(db, now, WAITS[-1])  # older ones are left from another night
    return _wait(db, now, tries, WAITS[min(tries, len(WAITS) - 1)])


def cut_off(db, now):
    """A full scan was cut off, as the server went away: have the watcher start it again. In the caller's write transaction."""
    # A scan can take hours before it's cut off again, and one that finishes forgets the count.
    tries = _tries(db, now, timedelta(days=1))
    set_setting(db, CUT_OFF, "true")
    _wait(db, now, tries, WAITS[min(tries, len(WAITS)) - 1] if tries else timedelta(0))


def goes_on(db):
    """A full scan starts, so none that was cut off waits for it any more. In the caller's write transaction."""
    _drop(db, CUT_OFF)


def _tries(db, now, lately):
    """How often it's been tried already. 0 when the last try was due longer than `lately` ago."""
    tries, at = parse(get_setting(db, AGAIN))
    return 0 if at is None or now - at > lately else tries


def _wait(db, now, tries, wait):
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
