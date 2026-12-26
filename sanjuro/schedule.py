"""When background work runs: the nightly window and "while nobody's watching", shared by every queue
(`sanjuro.queues`) and service that works on its own. Kept in `settings` (`nightly_window`, server time, and
`nightly_idle`) and read in one statement by primary key.

`decide` is the one rule every such worker follows, so they all start and stop together.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from sqlalchemy import select

from . import activity
from .models import Setting
from .settings import set_setting

WINDOW = "nightly_window"
IDLE = "nightly_idle"
KEYS = (WINDOW, IDLE)
DEFAULT_WINDOW = (time(1, 0), time(7, 0))
# Nothing has been played for this long: work allowed "while nobody's watching" may run.
IDLE_AFTER_S = 10 * 60


@dataclass
class Schedule:
    window: tuple = DEFAULT_WINDOW
    idle: bool = False

    def in_window(self, now):
        """Whether `now` (a local time) falls in the nightly window, which may run past midnight."""
        start, end = self.window
        t = now.time() if hasattr(now, "time") else now
        if start == end:
            return False
        if start < end:
            return start <= t < end
        return t >= start or t < end

    def text(self):
        """The window in the server's zone, `01:00–07:00` (pages show it converted: `web.times.window_text`)."""
        return f"{self.window[0]:%H:%M}–{self.window[1]:%H:%M}"

    def next_start(self, now_local):
        """When the window next opens, after `now_local`."""
        start = datetime.combine(now_local.date(), self.window[0], now_local.tzinfo)
        return start if start > now_local else start + timedelta(days=1)

    def length_s(self):
        start, end = self.window
        return ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) % (24 * 60) * 60


def parse_time(text, fallback):
    try:
        hours, minutes = (int(part) for part in text.split(":"))
        return time(hours, minutes)
    except (AttributeError, ValueError):
        return fallback


def _window(text):
    start, _, end = (text or "").partition("-")
    return (parse_time(start, DEFAULT_WINDOW[0]), parse_time(end, DEFAULT_WINDOW[1]))


def load(db):
    found = dict(db.execute(select(Setting.key, Setting.value).where(Setting.key.in_(KEYS))).all())
    schedule = Schedule(idle=found.get(IDLE) == "true")
    if found.get(WINDOW):
        schedule.window = _window(found[WINDOW])
    return schedule


def save(db, schedule):
    """Inside the caller's write transaction."""
    set_setting(db, WINDOW, f"{schedule.window[0]:%H:%M}-{schedule.window[1]:%H:%M}")
    set_setting(db, IDLE, "true" if schedule.idle else "false")


def export(db):
    schedule = load(db)
    return {"window": f"{schedule.window[0]:%H:%M}-{schedule.window[1]:%H:%M}", "idle": schedule.idle}


def restore(db, data):
    """Take a backup's schedule: returns whether anything changed. Unreadable parts are left as they are."""
    if not isinstance(data, dict):
        return False
    before = load(db)
    after = Schedule(window=before.window, idle=before.idle)
    if isinstance(data.get("window"), str):
        start, _, end = data["window"].partition("-")
        after.window = (parse_time(start, before.window[0]), parse_time(end, before.window[1]))
    if isinstance(data.get("idle"), bool):
        after.idle = data["idle"]
    if after == before:
        return False
    save(db, after)
    return True


def local_now():
    return datetime.now().astimezone()


def night_of(local_now):
    """The night a moment belongs to, by its evening's date: work done past midnight counts for the night before."""
    return (local_now - timedelta(hours=12)).date().isoformat()


def decide(schedule, now_local, quiet_s=None, *, enabled=True, paused=False, can_run=True, restoring=False):
    """What a background worker should be doing: "run", or the state it's waiting in (unavailable, off, paused,
    busy while a backup is restored, window outside it, watching while someone plays something)."""
    if not can_run:
        return "unavailable"
    if not enabled:
        return "off"
    if paused:
        return "paused"
    if restoring:
        return "busy"
    if schedule.in_window(now_local):
        return "run"
    if schedule.idle:
        quiet_s = activity.quiet_for() if quiet_s is None else quiet_s
        return "run" if quiet_s >= IDLE_AFTER_S else "watching"
    return "window"
