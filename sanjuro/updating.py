"""Updating Sanjuro itself (docs/plans/2026-12-29-01-10-56-releases-and-updates.md). The launcher does it (`launcher/`), as it has to
stop this and start another version; here is what Sanjuro has to do with it:

- it reads what the newest release is (`check`), keeps it (`newest`), and asks the launcher for it (`install`)
- it reads how that goes (`progress`)
- it starts nothing that mustn't be cut off once it's about to be stopped (`get_ready`, `stopping`)
- it lets nobody in while a new version is being tried (`unconfirmed`, which `outage` asks)

What the two share is in the data folder's `app/`: files, and the launcher's socket. Under `bin/dev`, and with a build of one's own,
there's no launcher to ask (`installed`), and none of the files.

No table scans: `get_ready` looks for active runs by their index.
"""

import json
import os
import re
import socket
import time
from pathlib import Path

from flask import current_app

from . import outside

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

# Why an update didn't happen, by what the launcher calls it (`launcher/sanjuro_launcher/problems.py`). First those after which nothing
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
        # A plugin can also be installed or uninstalled without a run, by a command: then one of these is held.
        code = current_app.config["PLUGIN_CODE"]
        with packages.lock(code), packages.changing(code, alone=True), write_transaction() as db:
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
    """Ask what the newest release is, and keep the answer (`newest`). Raises CantUpdate."""
    if installed() is None:
        raise CantUpdate(OWN_BUILD)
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
    new = folder() / f"release.json.{os.getpid()}"
    new.write_text(json.dumps(said))
    new.replace(folder() / "release.json")
    return said


def newest():
    """The newest release, as last heard: its `release.json`, or None."""
    said = _read("release.json")
    return said if _is_release(said) else None


def offered():
    """The release this server can be updated to, as last heard, or None."""
    said, now = newest(), installed()
    return said if said is not None and now is not None and number(said["version"]) > number(now) else None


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
    return f"{NOTHING_CHANGED.get(kind, 'The server’s log says why.')} Nothing was changed."


def _read(name):
    try:
        found = json.loads((folder() / name).read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None
