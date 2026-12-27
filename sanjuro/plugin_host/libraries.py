"""The Python packages a plugin brings for its own programs (`Plugin.libraries`): exact versions, with their hashes, in the
`requirements.txt` beside its package (`packages.requirements`).

They're downloaded from pypi.org by background work once the plugin is on (`SERVICE`), so installing it never waits for them.
Until they're here its queues wait (`runner.decide`), and its programs don't start. A download that fails is tried again.

They're kept in `DATA_DIR/plugin-libraries/<name>/<key>/`, where the key is of what's asked for, this Python and this kind of
machine: another version of the plugin that asks for the same has them at once, and a new Python gets its own. A folder is
moved into place when it's whole. Only the plugin's own programs have it on their path (`context.run_child`), never the
server's processes, so two plugins can need different versions of one package.

pip takes only ready-made wheels, so nothing of a package is run as it's installed, and refuses a file whose hash isn't
listed.
"""

import fcntl
import hashlib
import os
import shutil
import sys
import sysconfig
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from flask import current_app

from .. import background, channel
from ..models import utcnow
from . import packages, registry, state

NAME = "plugin-libraries"
# How long after the server starts, and how often it looks when nothing tells it to (`look`).
START_DELAY_S = 5
LOOK_S = 3600
# The wait after a failure, then after each one more.
AGAIN_S = (60, 5 * 60, 30 * 60, 3 * 3600)
LIMIT_S = 3 * 3600
# What's always left free on the disk, which has the library too.
LEAVE_FREE = 1024 * 1024 * 1024

# {name: (how many times in a row it failed, when it's tried again, why)}, and the one being downloaded, `(name, its
# folder)`. In the process that does it.
_failed = {}
_now = [None]


class Failed(Exception):
    """Why a plugin's libraries couldn't be downloaded, to go in a sentence."""


class Stopped(Exception):
    """It was told to stop: the plugin was turned off, or uninstalled."""


def root(app=None):
    return Path((app or current_app).config["DATA_DIR"]) / "plugin-libraries"


def file_of(name):
    """A plugin's requirements.txt, or None when it brings no packages."""
    folder, plugin = registry.folder(name), registry.available().get(name)
    return Path(folder) / packages.REQUIREMENTS if folder is not None and plugin is not None and plugin.libraries else None


def _place(name):
    kind = f"{sys.implementation.cache_tag} {sysconfig.get_platform()}"
    asked = file_of(name).read_bytes()
    return root() / name / hashlib.sha256(kind.encode() + b"\n" + asked).hexdigest()[:16]


def folder(name):
    """Where a plugin's libraries are, or None while they aren't here."""
    if file_of(name) is None:
        return None
    place = _place(name)
    return place if place.is_dir() else None


def missing(name):
    """Whether a plugin's programs wait for libraries. A small file read and a look at the disk."""
    return file_of(name) is not None and folder(name) is None


def waiting(name):
    """What to say of a plugin that waits for its libraries: `(a sentence, whether something is wrong)`, or None."""
    if not missing(name):
        return None
    if not current_app.config.get("NIGHTLY"):  # nothing here downloads them by itself
        return f"Its libraries aren’t here: flask plugins libraries {name} downloads them", True
    try:
        now = channel.ask("libraries")
    except channel.Unavailable:
        now = {"name": None, "size": 0, "failed": {}}
    if name in now["failed"]:
        from ..queues.pages import tried_again

        again, why = now["failed"][name]
        return f"Its libraries couldn’t be downloaded: {why}. It’s tried again {tried_again(datetime.fromisoformat(again))}", True
    if now["name"] == name:
        size = f": {now['size'] / 1e6:,.0f} MB so far" if now["size"] >= 1e6 else ""
        return f"Downloading its libraries{size}", False
    return "Waiting for its libraries to be downloaded", False


@channel.handles("libraries")
def _said():
    doing = _now[0]
    return {
        # What's downloaded: the packages' files, which pip keeps until it has unpacked them all.
        "name": doing[0] if doing else None, "size": size_of(doing[1], ".whl") if doing else 0,
        "failed": {name: [again.isoformat(), why] for name, (_times, again, why) in _failed.items()},
    }  # fmt: skip


def look():
    """Have background work look now: a plugin was installed, or turned on or off."""
    background.wake(NAME)


def size_of(folder, ending=""):
    """The bytes of the files in a folder: those with this ending."""
    total = 0
    for path, _folders, files in os.walk(folder):
        for file in files:
            if not file.endswith(ending):
                continue
            try:
                total += os.lstat(os.path.join(path, file)).st_size
            except OSError:
                pass  # moved meanwhile
    return total


def _step(app):
    state.refresh()
    wanted = [plugin.name for plugin in state.enabled_plugins() if missing(plugin.name)]
    for name in [n for n in _failed if n not in wanted]:
        del _failed[name]
    for name in wanted:
        if name in _failed and _failed[name][1] > utcnow():
            continue
        try:
            download(name, lambda name=name: not _still_on(name))
        except Stopped:
            continue
        except Exception as error:  # noqa: BLE001  (logged, shown and tried again; the other plugins' go on)
            app.logger.warning("The %s plugin's libraries couldn't be downloaded", name, exc_info=error)
            times = _failed.get(name, (0,))[0]
            again = utcnow() + timedelta(seconds=AGAIN_S[min(times, len(AGAIN_S) - 1)])
            _failed[name] = (times + 1, again, str(error) if isinstance(error, Failed) else "the server’s log says why")
        else:
            _failed.pop(name, None)
            _wake_queues(name)
    soonest = min((again for _times, again, _why in _failed.values()), default=None)
    return LOOK_S if soonest is None else max(1, min(LOOK_S, (soonest - utcnow()).total_seconds()))


def _still_on(name):
    state.refresh()
    return state.enabled(name)


def _wake_queues(name):
    from ..queues import registry as queues, runner

    for bound in queues.of(name):
        runner.wake(bound.key)


SERVICE = background.Service(NAME, _step, start_delay_s=START_DELAY_S, error_wait_s=300, label="Download plugins’ libraries")


def download(name, should_stop=lambda: False):
    """Download a plugin's libraries, unless they're here. Returns their folder. Raises Failed, or Stopped."""
    asked, place = file_of(name), _place(name)
    if place.is_dir():
        return place
    began, home = time.monotonic(), place.parent
    home.mkdir(parents=True, exist_ok=True)
    with _alone(home):
        # What one that was cut off left, and the libraries of versions before.
        for old in home.iterdir():
            if old.is_dir() and old != place:
                shutil.rmtree(old, ignore_errors=True)
        work = Path(tempfile.mkdtemp(prefix=".new-", dir=home))
        _now[0] = (name, work)
        try:
            current_app.logger.info("Downloading the %s plugin's libraries", name)
            _pip(asked, work, should_stop, began)
            made = work / "libraries"
            made.chmod(0o755)
            made.rename(place)
        finally:
            _now[0] = None
            shutil.rmtree(work, ignore_errors=True)
    current_app.logger.info("The %s plugin's libraries are here: %.0f MB in %.0f s", name, size_of(place) / 1e6, time.monotonic() - began)
    return place


def _pip(asked, work, should_stop, began):
    (work / "tmp").mkdir()
    # pip unpacks in TMPDIR: here, on the disk they stay on.
    env = {**os.environ, "TMPDIR": str(work / "tmp"), "HOME": str(work / "tmp")}
    command = [
        *(["nice", "-n", "19"] if shutil.which("nice") else []),
        # `-P`: nothing of the folder it runs in is imported. `--isolated`: no settings of whoever runs the server.
        sys.executable, "-P", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input", "install",
        "--no-cache-dir", "--progress-bar", "off", "--only-binary", ":all:", "--require-hashes",
        "--target", str(work / "libraries"), *current_app.config.get("PLUGIN_LIBRARIES_ARGS", ()), "-r", str(asked),
    ]  # fmt: skip
    why = []

    def stop():
        background.still_working((NAME, size_of(work)))
        if should_stop():
            why.append(None)
        elif time.monotonic() - began > LIMIT_S:
            why.append("it took too long")
        elif shutil.disk_usage(work).free < LEAVE_FREE:
            why.append("there isn’t enough free space")
        return bool(why)

    if shutil.disk_usage(work).free < LEAVE_FREE:
        raise Failed("there isn’t enough free space")
    try:
        done = background.run_child(command, stop, lambda _line: None, cwd=work, env=env)
    except RuntimeError as error:
        if should_stop():  # uninstalled, and its folder with it
            raise Stopped from None
        raise Failed("the server’s log says why") from error
    if done is None:
        if why[0] is None:
            raise Stopped
        raise Failed(why[0])


@contextmanager
def _alone(home):
    """One download of a plugin's at a time, across processes (`flask plugins libraries`)."""
    with open(home / ".lock", "w") as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failed("another process is downloading them") from None
        yield


def remove(name):
    """Delete a plugin's libraries: it's uninstalled."""
    shutil.rmtree(root() / name, ignore_errors=True)
