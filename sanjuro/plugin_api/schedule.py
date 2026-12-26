"""When background work runs, the same for every queue: the server's nightly window and "while nobody's
watching" (set by an admin), whether a backup is being restored, and how long since anything was played."""

from .. import activity, schedule as _schedule
from ..plugin_host.access import core_api
from ..schedule import IDLE_AFTER_S, Schedule, decide, local_now, night_of

__all__ = ["IDLE_AFTER_S", "Schedule", "decide", "load", "local_now", "night_of", "quiet_for", "restoring"]


@core_api
def load(db):
    """The schedule (`Schedule`: `window`, `idle`, `in_window(now)`, `next_start(now)`)."""
    return _schedule.load(db)


def quiet_for():
    """Seconds since anything was last played on this server."""
    return activity.quiet_for()


@core_api
def restoring(db=None):
    """Whether a backup is being restored (by this process or another): work waits until it's done. From memory
    (`sanjuro.outage`); `db` isn't used, and is kept for plugins that pass it."""
    from .. import outage

    return outage.current().restoring
