"""When something was last played on this server, kept in memory, by the web process (whose queue pages say whether a
queue waits for someone to finish) and by the one background work runs in. `/media` requests and progress saves touch
it; API clients play through `/media` too."""

import time

from . import channel

# How often background work is told, at most.
TELL_EVERY_S = 1.0

_last = 0.0
_told = 0.0


# Who was playing something, and when (`time.monotonic`): in the web process alone, which hears of it.
_playing = {}
# A player asks for more of the video, or saves its place, more often than this, so whoever hasn't been heard of for so long isn't watching any more.
WATCHING_S = 90


def touch(profile_id=None):
    global _told
    _played()
    if profile_id is not None:
        _playing[profile_id] = _last
    if _last - _told >= TELL_EVERY_S:
        _told = _last
        channel.tell("played")


@channel.handles("played")
def _played():
    global _last
    _last = time.monotonic()


def watching():
    """How many profiles are playing something now, as far as the web process has heard."""
    since = time.monotonic() - WATCHING_S
    for profile_id, at in list(_playing.items()):
        if at < since:
            _playing.pop(profile_id, None)
    return len(_playing)


def quiet_for():
    """Seconds since the last playback, or a very large number if nothing has played since the server started."""
    return time.monotonic() - _last if _last else float("inf")
