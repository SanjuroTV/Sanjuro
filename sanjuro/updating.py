"""Updating Sanjuro itself (docs/plans/2026-12-29-01-10-56-releases-and-updates.md). The launcher does it, as it has to stop this and
start another version (https://github.com/SanjuroTV/launcher); here is what Sanjuro has to do with it:

- it reads what the newest release is (`check`), keeps it (`newest`), and asks the launcher for it (`install`)
- it reads how that goes (`progress`)
- it starts nothing that mustn't be cut off once it's about to be stopped (`get_ready`, `stopping`)
- it lets nobody in while a new version is being tried (`unconfirmed`, which `outage` asks)

What the two share is in the data folder's `app/`: files, and the launcher's socket. Under `bin/dev`, and with a build of one's own,
there's no launcher to ask (`installed`), and none of the files.

No table scans: `get_ready` looks for active runs by their index.
"""

import datetime
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

from flask import current_app

from . import outside

# Whether it may ask by itself, once a day (`update_checks`): on until an admin turns it off.
AUTOMATIC = "updates_automatic"
# What an update takes besides a copy of the database, and what has to be left free after it (the launcher's `updating.py`).
TAKES = (200 + 1024) * 1024 * 1024
RELEASES = "https://github.com/SanjuroTV/Sanjuro/releases"
TIMEOUT_S = 20
ASK_S = 10
# How long `follow` waits for a launcher that's gone (it may be starting again), and for one that says nothing new. The second is longer
# than anything takes that has a limit there; a migration has none.
GONE_S = 60
SILENT_S = 30 * 60
# `get_ready`'s exit code when something is running that mustn't be cut off.
BUSY = 4
UPDATING = "Sanjuro is being updated. Try again when that’s done."
OWN_BUILD = "This Sanjuro is a build of its own, not a release, so it’s updated by deploying again."

# Why an update didn't happen, by what the launcher calls it (its `problems.py`). First those after which nothing
# had changed, then those it went back from.
NOTHING_CHANGED = {
    "internet": "The server can’t reach the internet.",
    "download": "The download didn’t work. The server’s log says why.",
    "room": "There isn’t enough free space on the disk where Sanjuro keeps its data.",
    "folder": "The folder where Sanjuro keeps its data can’t be written to.",
    "launcher": "This version needs a newer Docker image.",
    "release": "This version doesn’t work with this Docker image.",
    "outdated": "There’s a newer release by now. Check again.",
    "trial": "The new version doesn’t start on this server. The server’s log says why.",
    "busy": "A backup or a restore is running, or a plugin is being installed. Try again when that’s done.",
    "interrupted": "It was interrupted: the server was stopped.",
}
# The same on a server without Docker, whose launcher came as a Debian package (`launcher_package`).
WITHOUT_DOCKER = {
    "launcher": "This version needs a newer launcher.",
    "release": "This version needs a newer system than this server has.",
}
WENT_BACK = {
    "copy": "The database couldn’t be copied.",
    "migrate": "The new version couldn’t update the database.",
    "start": "The new version didn’t start, or didn’t keep running.",
}


class CantUpdate(Exception):
    """Why it can't be asked for, for the page or the command."""


def installed():
    """The release that runs, which the launcher says, or None for a build of one's own."""
    return os.environ.get("SANJURO_INSTALLED") or None


def folder(app=None):
    return Path((app or current_app).config["DATA_DIR"]) / "app"


def same_requirements(version):
    """Whether a version that was downloaded asks for the same Python packages as the one that runs."""
    try:
        new, here = ((folder() / name / "code" / "requirements.txt").read_bytes() for name in (str(version), str(installed())))
    except OSError:
        return False
    return new == here


def stopping():
    """Whether Sanjuro is about to be stopped for an update, so nothing may start that mustn't be cut off."""
    return (folder() / "stopping").exists()


def unconfirmed(app=None):
    """Whether this version is being tried after an update: it's undone if it doesn't stay up, with whatever was done since."""
    return (folder(app) / "unconfirmed").exists()


def get_ready():
    """Start nothing more that mustn't be cut off. False, and nothing changes, when a backup or a restore is running, or a plugin is being
    installed. The launcher takes it back by deleting the file. Claiming a run (`runs.claim`) holds the same lock, so none slips in between."""
    from . import runs
    from .db import write_transaction
    from .models import BackupRun, PluginRun
    from .plugin_host import packages

    for model in (BackupRun, PluginRun):
        runs.reap_stale(model)
    try:
        # A plugin can also be installed or uninstalled without a run, by a page or a command: then this is held.
        with packages.changing(current_app.config["PLUGIN_CODE"], alone=True), write_transaction() as db:
            if any(runs.active_id(db, model) is not None for model in (BackupRun, PluginRun)):
                return False
            (folder() / "stopping").touch()
    except BlockingIOError:
        return False
    return True


# --- The newest release -----------------------------------------------------------------------------------------


def number(version):
    return tuple(map(int, version.split(".")))


def _is_release(said):
    try:
        return bool(re.fullmatch(r"\d+\.\d+\.\d+", said["version"]) and re.fullmatch(r"[0-9a-f]{64}", said["file"]["sha256"]))
    except (KeyError, TypeError):
        return False


def check():
    """Ask what the newest release is, and keep the answer (`newest`), and how that went (`asked`). Raises CantUpdate."""
    if installed() is None:
        raise CantUpdate(OWN_BUILD)
    now = int(time.time())
    try:
        said = _ask_for_newest()
    except CantUpdate as error:
        _write("asked.json", {**asked(), "tried": now, "problem": str(error)})
        raise
    _write("release.json", said)
    _write("asked.json", {"tried": now, "checked": now, "problem": ""})
    return said


def asked():
    """When it was asked for: `{"checked", "tried", "problem"}`, in seconds since 1970, `checked` the last time that it worked. Empty before
    the first."""
    return _read("asked.json") or {}


def _ask_for_newest():
    base = (os.environ.get("SANJURO_RELEASES") or RELEASES).rstrip("/")
    try:
        status, _headers, body = outside.get(f"{base}/latest/download/release.json", TIMEOUT_S)
    except Exception as error:  # noqa: BLE001  (urllib raises many kinds)
        current_app.logger.warning("The newest release couldn't be read: %r", error)
        raise CantUpdate("The list of releases couldn’t be reached. Is the server connected to the internet?") from None
    try:
        said = json.loads(body) if status == 200 else None
    except ValueError:
        said = None
    if not _is_release(said):
        current_app.logger.warning("The newest release couldn't be read: status %s", status)
        raise CantUpdate("The list of releases couldn’t be read. Try again later.")
    return said


def newest():
    """The newest release, as last heard: its `release.json`, or None."""
    said = _read("release.json")
    return said if _is_release(said) else None


def offered():
    """The release this server can be updated to, as last heard, or None."""
    said, now = newest(), installed()
    return said if said is not None and now is not None and number(said["version"]) > number(now) else None


def notes(version):
    """What a release says is new in it: the newest one's, or the one's that runs. "" when it isn't known."""
    for said in (newest(), _read(f"{version}/release.json")):
        if said and said.get("version") == version and isinstance(said.get("notes"), str):
            return said["notes"]
    return ""


def announced():
    """The release to tell admins of outside **Updates**: not one that this server has tried and gone back from."""
    said, last = offered(), progress() or {}
    if said is not None and last.get("version") == said["version"] and last.get("state") == "failed" and last.get("why") in {"trial", *WENT_BACK}:
        return None
    return said


# --- What's in the way ------------------------------------------------------------------------------------------


def fits(said):
    """Whether this server's launcher and its Python can run a release. Both come with the Docker image, or with the system."""
    return launcher_fits(said) and python_fits(said)


def launcher_fits(said):
    try:
        return said["launcher"] <= int(os.environ.get("SANJURO_LAUNCHER") or 0)
    except (KeyError, TypeError, ValueError):
        return False


def python_fits(said):
    try:
        return f"{sys.version_info.major}.{sys.version_info.minor}" in said["python"]
    except (KeyError, TypeError):
        return False


def room():
    """`(bytes an update needs on the data folder's disk, bytes that are free)`."""
    size = sum(path.stat().st_size for path in folder().parent.glob("sanjuro.db*") if path.name in ("sanjuro.db", "sanjuro.db-wal"))
    return TAKES + size, shutil.disk_usage(folder().parent).free


def busy():
    """What's running that mustn't be cut off, as a sentence, or "". (`get_ready` looks again, for good.)"""
    from . import runs
    from .db import get_db
    from .models import BackupRun, PluginRun
    from .plugin_host import packages

    if (run_id := runs.active_id(get_db(), BackupRun)) is not None:
        return "A backup is being restored." if get_db().get(BackupRun, run_id).kind == "restore" else "A backup is being made."
    if runs.active_id(get_db(), PluginRun) is not None:
        return "A plugin is being installed."
    return "A plugin is being installed or uninstalled." if packages.is_changing(current_app.config["PLUGIN_CODE"]) else ""


def plugins_left_behind(said):
    """The names of the plugins that are on here and won't work with a release: it has another plugin API."""
    from .plugin_host import enabled_plugins, registry

    api = said.get("plugin_api")
    return sorted(plugin.label for plugin in enabled_plugins() if registry.api_fault(plugin.api, api)) if isinstance(api, str) else []


def image():
    """The Docker image this runs in, which says so itself: `(its version, the day it was built or None)`, or None without one."""
    version = os.environ.get("SANJURO_IMAGE")
    if not version:
        return None
    try:
        return version, datetime.date.fromisoformat(os.environ.get("SANJURO_IMAGE_BUILT", ""))
    except ValueError:
        return version, None


def launcher_package():
    """The version of the Debian package that the launcher came in, which it says itself, or None in Docker. With one, pages speak of `apt`."""
    return os.environ.get("SANJURO_LAUNCHER_PACKAGE") or None


# --- The launcher ------------------------------------------------------------------------------------------------


def install(said):
    """Ask the launcher for a release. It answers at once, and `progress` says how it goes. Raises CantUpdate."""
    if installed() is None:
        raise CantUpdate(OWN_BUILD)
    asked = {"install": said["version"], "sha256": said["file"]["sha256"]}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as launcher:
            launcher.settimeout(ASK_S)
            launcher.connect(str(folder() / "launcher.sock"))
            launcher.sendall(json.dumps(asked).encode() + b"\n")
            answer = json.loads(launcher.makefile("rb").readline())
    except (OSError, ValueError) as error:
        current_app.logger.warning("The launcher didn't answer: %r", error)
        raise CantUpdate("Sanjuro isn’t running, or its launcher doesn’t answer. Start Sanjuro again, then try once more.") from None
    if answer.get("refused") == "running":
        raise CantUpdate("An update is already under way.")
    if not answer.get("started"):
        raise CantUpdate("The launcher didn’t take the request.")


def launcher_answers():
    """Whether a launcher is there to be asked."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as launcher:
            launcher.settimeout(ASK_S)
            launcher.connect(str(folder() / "launcher.sock"))
        return True
    except OSError:
        return False


def progress():
    """How the last update is going or went, as the launcher keeps it: `{"version", "state": "running" | "done" | "failed", "step", "detail",
    "why", "at"}`, or None."""
    found = (_read("state.json") or {}).get("update")
    return found if isinstance(found, dict) else None


def follow(version):
    """How the update to this version goes: `progress` each time it changes, until it's done or failed. Raises CantUpdate when nothing is
    heard of it any more."""
    last, heard = None, time.monotonic()
    there = heard
    while True:
        found, now = progress(), time.monotonic()
        if found is not None and found.get("version") != version:
            found = None
        if found is not None and found != last:
            last, heard = found, now
            yield found
            if found.get("state") != "running":
                return
        if found is not None and launcher_answers():
            there = now
        if now - there > GONE_S:
            raise CantUpdate(
                "The update stopped partway: the launcher is gone. When Sanjuro starts again it goes back to the version it had, "
                "unless the update was already done. The server’s log says more."
            )
        if now - heard > SILENT_S:
            raise CantUpdate("Nothing has been heard of the update for a while. It may still be running: the server’s log says more.")
        time.sleep(0.5)


def why(kind):
    """Why an update failed, in words, and what that left."""
    if kind in WENT_BACK:
        return f"{WENT_BACK[kind]} Sanjuro went back to the version it had, with everything as it was."
    known = {**NOTHING_CHANGED, **(WITHOUT_DOCKER if launcher_package() else {})}
    return f"{known.get(kind, 'The server’s log says why.')} Nothing was changed."


def _read(name):
    try:
        found = json.loads((folder() / name).read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def _write(name, what):
    new = folder() / f"{name}.{os.getpid()}-{threading.get_ident()}"
    new.write_text(json.dumps(what))
    new.replace(folder() / name)
