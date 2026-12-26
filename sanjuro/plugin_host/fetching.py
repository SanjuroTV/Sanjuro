"""Installing a plugin from the directory, from its page: a run (`runs`, `PluginRun`) that downloads the file the list
names, checks that it's that file, and installs it (`installer`). It goes on when the page is left.

What was approved is what's installed: the page sends the SHA-256 of the version whose uses it showed, and the file has
to have it, and say the same uses.
"""

import hashlib
import tempfile
from http.client import HTTPException
from pathlib import Path

from flask import current_app
from sqlalchemy.orm import Session

from .. import outside, runs
from ..db import engine, write_transaction
from ..models import PluginRun
from . import directory, installer, lifecycle, state

DOWNLOAD_S = 600
BUSY = "Another plugin is being installed. Try again when it’s done."
CHANGED = "The list has changed since this page was opened. Look at what the plugin uses now, and install it again."


def can_install(name):
    """Whether the directory's version may be installed: it isn't installed yet, or its code is gone."""
    return state.status(name) in (state.AVAILABLE, state.MISSING)


def start(name, sha256, *, user_id=None):
    """Start installing the listed version with this SHA-256. Returns the run's id. Raises PluginError and `runs.Busy`."""
    copy = directory.copy()
    listed = copy.directory.plugins.get(name) if copy is not None else None
    release = listed.usable if listed is not None else None
    if release is None or release.sha256 != sha256:
        raise lifecycle.PluginError(CHANGED)
    if not can_install(name):
        raise lifecycle.PluginError(f"{state.label(name)} is already installed.")
    run_id = runs.claim("plugin", BUSY, {"name": name, "label": listed.label, "version": release.version, "step": "download"})
    runs.launch(
        "plugin", run_id, url=release.url, sha256=sha256, size=release.size, access_hash=release.said["access_hash"], user_id=user_id,
    )  # fmt: skip
    return run_id


@runs.work("plugin")
def _install(app, run_id, *, url, sha256, size, access_hash, user_id):
    with Session(engine()) as read:
        run = read.get(PluginRun, run_id)
        name, label, version = run.name, run.label, run.version
    try:
        with tempfile.TemporaryDirectory(prefix="sanjuro-plugin-") as folder:
            path = Path(folder) / f"{name}-{version}.zip"
            _download(url, path, sha256, size, label)
            said, _digest, _row = installer.look(path)
            if (said["name"], said["version"], said["access_hash"]) != (name, version, access_hash):
                raise lifecycle.PluginError(f"{label} couldn’t be installed: its file isn’t what the list says. Nothing was changed.")
            _step(run_id, "install")
            _said, loading = installer.install(path, user_id=user_id)
    except lifecycle.PluginError as error:
        with write_transaction() as db:
            runs.end(db.get(PluginRun, run_id), "failed", str(error))
        return
    with write_transaction() as db:
        run = db.get(PluginRun, run_id)
        run.step = "load" if loading else "restart"
        runs.end(run, "finished")


def _download(url, path, sha256, size, label):
    def fail(why):
        raise lifecycle.PluginError(f"{label} couldn’t be downloaded: {why}. Nothing was changed.") from None

    try:
        status = outside.download(url, path, size, DOWNLOAD_S)
    except (OSError, HTTPException, ValueError) as error:
        current_app.logger.warning("Downloading %s failed: %s", url, error)
        fail("its server didn’t answer, or stopped halfway")
    if status != 200:
        fail(f"its server answered {status}")
    with open(path, "rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != sha256:
            fail("the file isn’t the one the list names")


def _step(run_id, step):
    with write_transaction() as db:
        db.get(PluginRun, run_id).step = step
