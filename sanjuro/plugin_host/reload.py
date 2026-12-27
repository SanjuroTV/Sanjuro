"""Loading the plugins' code again, without stopping the server: code is read as a process starts, so each process is
replaced by a new one.

- The web server gets gunicorn's reload signal (HUP): a new worker starts, and the old one finishes what it's sending, for
  up to 30 seconds. It waits for a restore, which runs in it.
- Background work ends, and its supervisor starts it again (docker/supervise.py). It waits for scans, edits, backups,
  the featured picks and a plugin being installed. A queue's job is put back in its queue, as at any restart.

Elsewhere (`bin/dev`) nothing can start them again, and the answer says so.
"""

import os
import signal
import time

from flask import current_app
from sqlalchemy.orm import Session

from .. import background, channel, runs
from ..db import engine
from ..models import BackupRun, EditRun, FeaturedRun, PluginRun, ScanRun
from . import registry

# How often it looks whether what it waits for has ended: a seek on each table's `active` index.
POLL_S = 3.0
# How long to wait for a process that's starting to answer.
PATIENCE_S = 20.0


def reload():
    """Have every process load the plugins again when it can. False when one couldn't be told: the server has to be
    restarted by hand, or isn't running."""
    web = _told(channel.ask_server)
    if background.in_its_own_process():
        return _background() and web
    apart = current_app.config.get("BACKGROUND_APART")
    return web and (not apart or _told(channel.ask))


def everywhere(versions):
    """Whether the web server (this process) and background work have both loaded these plugins, `{name: version}`. Until
    background work has, a scan would hold it up: it waits for one to end."""
    if any(_loaded().get(name) != version for name, version in versions.items()):
        return False
    try:
        there = channel.ask("loaded")
    except channel.Unavailable:  # it's being started again
        return False
    return all(there.get(name) == version for name, version in versions.items())


@channel.handles("loaded")
def _loaded():
    return {name: plugin.version for name, plugin in registry.available().items()}


def _told(ask):
    until = time.monotonic() + PATIENCE_S
    while True:
        try:
            return ask("reload")
        except channel.Unavailable:
            # Not running, or just starting: only gunicorn's and the supervisor's come back by themselves.
            if not current_app.config.get("BACKGROUND_APART") or time.monotonic() >= until:
                return False
            time.sleep(1)


@channel.handles("reload", at=channel.SERVER)
def _server():
    if not channel.under_gunicorn():
        return False
    master = os.getppid()
    apart = current_app.config.get("BACKGROUND_APART")
    _when_free(_restoring if apart else _busy, lambda: os.kill(master, signal.SIGHUP))
    return True


@channel.handles("reload")
def _background():
    if not background.in_its_own_process():
        return False
    _when_free(_working, background.end)
    return True


def _when_free(busy, then):
    app = current_app._get_current_object()

    def wait():
        while busy():
            time.sleep(POLL_S)
        app.logger.info("Loading the plugins again")
        then()

    background.start_thread(app, "reload", wait)


def _restoring():
    """The one kind of run the web server does itself."""
    with Session(engine()) as db:
        run_id = runs.active_id(db, BackupRun)
        return run_id is not None and db.get(BackupRun, run_id).kind in runs.IN_WEB


def _working():
    """A run of background work's own."""
    with Session(engine()) as db:
        if any(runs.active_id(db, model) is not None for model in (ScanRun, EditRun, FeaturedRun, PluginRun)):
            return True
        run_id = runs.active_id(db, BackupRun)
        return run_id is not None and db.get(BackupRun, run_id).kind not in runs.IN_WEB


def _busy():
    return _restoring() or _working()
