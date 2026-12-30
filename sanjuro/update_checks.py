"""Looking for a new release of Sanjuro once a day (`updating.check`), unless an admin turned that off on **Updates**, or there's nothing to
update: a build of one's own never asks. The request says nothing about this server."""

import time

from . import background, updating
from .db import get_db
from .settings import get_setting, set_setting

EVERY_S = 24 * 3600
# After an answer that couldn't be used, and how often it looks whether it's time.
AGAIN_S = 3600


def automatic(db):
    """Whether the server may ask by itself."""
    return get_setting(db, updating.AUTOMATIC, "true") == "true"


def set_automatic(db, on):
    set_setting(db, updating.AUTOMATIC, "true" if on else "false")


def wait_s():
    """Seconds until it's worth asking again: 0 when it is now."""
    asked, now = updating.asked(), time.time()
    due = asked.get("checked", 0) + EVERY_S
    if asked.get("problem"):
        due = max(due, asked["tried"] + AGAIN_S)
    # A clock that was ahead when it last asked doesn't keep it from asking.
    return 0 if asked.get("tried", 0) > now + 60 else max(0, due - now)


def step(_app):
    if updating.installed() is not None and automatic(get_db()):
        if wait_s() == 0:
            try:
                updating.check()
            except updating.CantUpdate:
                pass  # kept, for the page, and logged
        return min(max(wait_s(), 60), AGAIN_S)
    return AGAIN_S


SERVICE = background.Service("sanjuro-updates", step, start_delay_s=90, error_wait_s=AGAIN_S, label="Look for new versions of Sanjuro")
