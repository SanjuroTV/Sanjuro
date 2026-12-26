"""What went wrong in a plugin lately, kept in memory, by the web process and the one background work runs in each,
for Plugins › Manage: an event handler, a turn of its service, a page part or a database read its manifest didn't
name. It's cleared when the plugin is turned off or on, and on restart. The log has the details."""

import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from .. import channel

_lock = threading.Lock()
_last = {}


@dataclass(frozen=True)
class Problem:
    what: str
    detail: str
    at: datetime


def report(name, what, error=None):
    detail = ""
    if error is not None and ("not authorized" in str(error) or "is prohibited" in str(error)):
        detail = "it read or wrote data it didn’t say it uses"
    elif error is not None:
        detail = type(error).__name__
    with _lock:
        _last[name] = Problem(what, detail, datetime.now(timezone.utc).replace(tzinfo=None))


def last(name):
    return every().get(name)


def every(ask=True):
    """`{plugin: its last problem}`, here or in background work, whichever is later. Only those here when background
    work doesn't answer, or without `ask` (when it's known that it doesn't: asking takes a second)."""
    with _lock:
        found = dict(_last)
    if not ask:
        return found
    try:
        theirs = channel.ask("problems")
    except channel.Unavailable:
        return found
    for name, p in theirs.items():
        problem = Problem(p["what"], p["detail"], datetime.fromisoformat(p["at"]))
        if name not in found or found[name].at < problem.at:
            found[name] = problem
    return found


@channel.handles("problems")
def _problems():
    with _lock:
        return {name: {"what": p.what, "detail": p.detail, "at": p.at.isoformat()} for name, p in _last.items()}


def clear(name):
    _clear(name)
    channel.tell("clear", name=name)


@channel.handles("clear")
def _clear(name):
    with _lock:
        _last.pop(name, None)
