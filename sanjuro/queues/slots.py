"""The server's heavy slots: a heavy queue (`Queue.heavy`: it reads whole video files, or runs a big model) runs a
job only while it holds one. There's one by default (Plugins › Manage, Background tasks: `heavy_slots`); a queue
gives its slot back after each job, and a queue that has waited goes before one that just had a turn, so two
nightly queues take turns instead of one taking the night. In memory: every queue runs in the same process.
"""

import threading
from collections import deque

from sqlalchemy import select

from ..models import Setting

SETTING = "heavy_slots"
DEFAULT = 1
CHOICES = (1, 2)

_lock = threading.Lock()
_holders = set()
_waiting = deque()


def count(db):
    """How many heavy jobs may run at once: the setting, by primary key."""
    value = db.scalar(select(Setting.value).where(Setting.key == SETTING))
    try:
        found = int(value)
    except (TypeError, ValueError):
        return DEFAULT
    return found if found in CHOICES else DEFAULT


def acquire(key, limit):
    """Take a slot for `key`, or None: then `(holder, waiting)`, the queue holding one, and `key` waits its turn."""
    with _lock:
        if key in _holders:
            return True
        free = len(_holders) < limit
        first = not _waiting or _waiting[0] == key
        if free and first:
            if _waiting and _waiting[0] == key:
                _waiting.popleft()
            _holders.add(key)
            return True
        if key not in _waiting:
            _waiting.append(key)
        return False


def holder():
    with _lock:
        return next(iter(sorted(_holders)), None)


def release(key):
    """Give the slot back, and wake the queue whose turn is next."""
    with _lock:
        _holders.discard(key)
        nxt = _waiting[0] if _waiting else None
    if nxt is not None:
        from .runner import wake

        wake(nxt)


def forget(key):
    """A queue that stopped wanting a slot (its work is done, or it's off)."""
    with _lock:
        _holders.discard(key)
        try:
            _waiting.remove(key)
        except ValueError:
            pass


def reset():
    """For the tests."""
    with _lock:
        _holders.clear()
        _waiting.clear()
