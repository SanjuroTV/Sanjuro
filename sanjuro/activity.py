"""When something was last played on this server, kept in memory, by the web process (whose queue pages say whether a
queue waits for someone to finish) and by the one background work runs in. `/media` requests and progress saves touch
it; API clients play through `/media` too."""

import time

from . import channel

# How often background work is told, at most.
TELL_EVERY_S = 1.0

_last = 0.0
_told = 0.0


def touch():
    global _told
    _played()
    if _last - _told >= TELL_EVERY_S:
        _told = _last
        channel.tell("played")


@channel.handles("played")
def _played():
    global _last
    _last = time.monotonic()


def quiet_for():
    """Seconds since the last playback, or a very large number if nothing has played since the server started."""
    return time.monotonic() - _last if _last else float("inf")
