"""The helper that some servers have (docs/plans/2026-12-31-18-40-00-videos-folder.md): a program with the rights to mount drives, which
Sanjuro doesn't have. It keeps the chosen folder at the media folder's path, and answers a few questions on a socket.

`SANJURO_HELPER` is the socket's path. Without it, as in Docker, there's no helper: nothing here is asked, and the pages about drives don't
exist. One question on each connection, a line of JSON each way. What it can be asked is the helper's own to say (`docs/helper.md` in the
Pijuro repository).

Whoever calls this decides who may: a page shows places and changes things only for a signed-in admin. A viewer's page asks one thing, whether
the drive is there, and only when a video's file isn't.
"""

import json
import os
import socket
import time

from flask import current_app

from . import channel

# Mounting waits for a drive to wake up, and a network folder may not answer at all.
SLOW_S = 150
QUICK_S = 25
# For a page that only mentions it.
GLANCE_S = 3
MOST = 8 * 1024 * 1024
CHOSEN = "sanjuro.videos_chosen"


class Problem(Exception):
    """It wasn't done. `why` is one of the helper's words, or "away" when the helper itself doesn't answer."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


def path():
    return current_app.config.get("HELPER")


def present():
    """Whether this server has one. It may still not answer."""
    return bool(path())


def ask(question, *, within=QUICK_S, **given):
    """Its answer, a dict. Raises `Problem`."""
    until = time.monotonic() + within
    said = b""
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(within)
            sock.connect(path())
            sock.sendall(json.dumps({"ask": question, **given}).encode() + b"\n")
            while not said.endswith(b"\n"):
                sock.settimeout(max(0.01, until - time.monotonic()))
                part = sock.recv(65536)
                if not part or len(said) > MOST:
                    break
                said += part
        answer = json.loads(said)
    except (OSError, ValueError) as error:
        current_app.logger.warning("The helper didn't answer %s (%s)", question, type(error).__name__)
        raise Problem("away") from None
    if not isinstance(answer, dict) or not answer.get("ok"):
        raise Problem(str(answer.get("why")) if isinstance(answer, dict) else "failed")
    return answer


def places(within=QUICK_S):
    return ask("places", within=within)


def glance():
    """What's there, for a page that's about something else: None when there's no helper, or it doesn't answer soon."""
    if not present():
        return None
    try:
        return places(GLANCE_S)
    except Problem:
        return None


def folder_chosen():
    """Whether a folder of videos is chosen, on a drive that's here or not. True without a helper: the server was started with one. None when
    the helper doesn't answer. Once one is, there always is, so each process then remembers it."""
    if not present() or current_app.extensions.get(CHOSEN):
        return True
    try:
        chosen = places(GLANCE_S).get("chosen") is not None
    except Problem:
        return None
    if chosen:
        current_app.extensions[CHOSEN] = True
    return chosen


def whats_away(chosen):
    """What to say isn't there, by what the chosen folder is on."""
    if chosen.get("kind") == "elsewhere":
        return "The network folder with your videos isn’t available."
    if chosen.get("kind") == "card":
        return f"The folder with your videos, {chosen.get('at')}, is gone."
    return "The drive with your videos isn’t connected."


def set_zone(zone):
    """Set the system's time zone, and have every process go by it: a running program keeps the one it started with."""
    ask("zone", zone=zone)
    _zone_changed()
    channel.tell("zone")


@channel.handles("zone")
def _zone_changed():
    if os.environ.get("TZ"):
        return
    time.tzset()
    from . import background

    # They sleep until a time of day, which is another moment now.
    background.wake_all()
