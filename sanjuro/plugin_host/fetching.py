"""Installing and updating plugins from the directory: a run (`runs`, `PluginRun`) that downloads the files the list names,
checks that they're those files, installs them (`installer`), and has the server load them all at once. It goes on when
its page is left. One of several that fails doesn't stop the others.

What was approved is what's installed: the page sends the SHA-256 of the version whose uses it showed, and the file has
to have it, and say the same uses.
"""

import hashlib
import tempfile
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path

from flask import current_app
from sqlalchemy.orm import Session

from .. import outside, runs
from ..db import engine, write_transaction
from ..models import PluginRun
from . import directory, installer, lifecycle, packages, registry, reload, state

DOWNLOAD_S = 600
MAX_SUGGESTED = 6
BUSY = "Another plugin is being installed. Try again when it’s done."
CHANGED = "The list has changed since this page was opened. Look at what the plugin uses now, and install it again."
CHANGED_UPDATE = "What there is to update has changed since this page was opened. Look at it again."


@dataclass(frozen=True)
class Update:
    """A newer version of an installed plugin that this server can use."""

    name: str
    label: str
    repo: str
    before: str
    release: directory.Release
    # What it uses that wasn't approved, `[(group, text)]`: with any, someone has to approve it.
    more: tuple

    @property
    def version(self):
        return self.release.version

    @property
    def changelog(self):
        """Everything between the two versions, on GitHub: the list only has releases whose tag is `v` and the version."""
        return f"https://github.com/{self.repo}/compare/v{self.before}...v{self.version}"


def update_of(name, copy=None):
    """The `Update` there is for an installed plugin, or None. Only for one installed from a file: a
    checkout's versions are its author's. Reads its plugin.json when there is one."""
    copy, row = copy or directory.copy(), state.recorded(name)
    listed = copy.directory.plugins.get(name) if copy is not None else None
    release = listed.usable if listed is not None else None
    if row is None or release is None or directory.number_of(release.version) <= directory.number_of(row.version):
        return None
    folder = packages.current(current_app.config["PLUGIN_CODE"], name)
    if folder is None or (registry.folder(name) is not None and not registry.installed_here(name)):
        return None
    try:
        said = packages.said_in(folder)
        approved = {item["key"] for item in said["access"]} if said["access_hash"] == row.access_hash else set()
    except packages.BadPackage:
        approved = set()
    more = tuple((item["group"], item["text"]) for item in release.said["access"] if item["key"] not in approved)
    return Update(name, listed.label, listed.repo, row.version, release, more)


def updates():
    """Every `Update` there is, by label."""
    copy = directory.copy()
    found = [update_of(name, copy) for name in state.names()] if copy is not None else []
    return sorted(filter(None, found), key=lambda u: (u.label.casefold(), u.name))


def suggested(copy):
    """What the directory suggests to a new server, in its order: `[(Listed, whether it's ticked to begin with)]`. Sanjuro's own
    only, that this server can use and doesn't have. The directory allows six (its `suggested.json`)."""
    found = [(copy.directory.plugins[name], ticked) for name, ticked in copy.directory.suggested] if copy is not None else []
    return [
        (p, ticked) for p, ticked in found
        if p.ours and p.usable is not None and state.status(p.name) == state.AVAILABLE and p.name not in registry.available()
    ][:MAX_SUGGESTED]  # fmt: skip


def can_install(name):
    """Whether the directory's version may be installed: it isn't installed yet, or its code is gone."""
    return state.status(name) in (state.AVAILABLE, state.MISSING)


def start(wanted, *, user_id=None):
    """Start installing listed plugins, `{name: the SHA-256 of the version that was shown}`. Returns the run's id. Raises
    PluginError and `runs.Busy`."""
    copy, chosen = directory.copy(), []
    for name, sha256 in wanted.items():
        listed = copy.directory.plugins.get(name) if copy is not None else None
        release = listed.usable if listed is not None else None
        if release is None or release.sha256 != sha256:
            raise lifecycle.PluginError(CHANGED)
        if not can_install(name):
            raise lifecycle.PluginError(f"{state.label(name)} is already installed.")
        chosen.append((name, listed.label, None, release))
    if not chosen:
        raise lifecycle.PluginError(CHANGED)
    return _start(chosen, user_id)


def start_updates(wanted, *, approved=False, user_id=None):
    """Start updating plugins, `{name: the SHA-256 of the version that was shown}`. `approved`: what they use beyond what was
    approved before was shown, and approved. Returns the run's id. Raises PluginError and `runs.Busy`."""
    found = [(update_of(name), sha256) for name, sha256 in wanted.items()]
    if not found or any(u is None or u.release.sha256 != sha256 or (u.more and not approved) for u, sha256 in found):
        raise lifecycle.PluginError(CHANGED_UPDATE)
    return _start([(u.name, u.label, u.before, u.release) for u, _sha256 in found], user_id)


def _start(chosen, user_id):
    items = [{"name": n, "label": label, "version": r.version, "before": before, "error": None} for n, label, before, r in chosen]
    run_id = runs.claim("plugin", BUSY, {"items": items, "step": "download"})
    runs.launch("plugin", run_id, files=[file_of(r) for _n, _label, _before, r in chosen], user_id=user_id)
    return run_id


def file_of(release):
    """What `fetch` needs to download a release and check it, as JSON values."""
    return {"url": release.url, "sha256": release.sha256, "size": release.size, "access_hash": release.said["access_hash"]}


@runs.work("plugin")
def _install(app, run_id, *, files, user_id):
    with Session(engine()) as read:
        items = [dict(item) for item in read.get(PluginRun, run_id).items]
    installed = loading = False
    with tempfile.TemporaryDirectory(prefix="sanjuro-plugin-") as folder:
        ready = []
        for item, file in zip(items, files, strict=True):
            try:
                ready.append((item, fetch(folder, item["name"], item["label"], item["version"], **file)))
            except lifecycle.PluginError as error:
                item["error"] = str(error)
        try:
            if ready:
                _step(run_id, "install")
            for item, path in ready:
                try:
                    installer.install(path, user_id=user_id, load=False)
                    installed = True
                except lifecycle.PluginError as error:
                    item["error"] = str(error)
        finally:
            if installed:
                loading = reload.reload()
    errors = [item["error"] for item in items if item["error"]]
    with write_transaction() as db:
        run = db.get(PluginRun, run_id)
        run.items = items
        if installed:
            run.step = "load" if loading else "restart"
        runs.end(run, "finished" if installed else "failed", "\n".join(errors) or None)


def fetch(folder, name, label, version, *, url, sha256, size, access_hash):
    """Download a listed version into a folder, and check that it's what the list says. Returns its path. Raises PluginError."""
    path = Path(folder) / f"{name}-{version}.zip"
    _download(url, path, sha256, size, label)
    said, _digest, _row = installer.look(path)
    if (said["name"], said["version"], said["access_hash"]) != (name, version, access_hash):
        raise lifecycle.PluginError(f"{label} couldn’t be installed: its file isn’t what the list says. Nothing was changed.")
    return path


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


def steps(step, items):
    """A run's steps, as its pages list them: `[(state, text)]`, each to come (`todo`), happening (`now`) or `done`, and worded so.
    `step`: the one it's at. `items`: the plugins it says it of."""
    one, updating = len(items) == 1, all(item["before"] for item in items)
    it, its = (items[0]["label"],) * 2 if one else ("the plugins", "Plugins")
    words = {
        "download": (f"Download {it}", f"Downloading {it}…", f"{its} downloaded"),
        "install": (f"Update {it}", f"Updating {it}…", f"{its} updated") if updating else (f"Install {it}", f"Installing {it}…", f"{its} installed"),
        "load": (f"Activate {it}", f"Activating {it}…", f"{its} activated"),
    }
    at = list(words).index(step)
    return [("done", done) if i < at else ("now", now) if i == at else ("todo", todo) for i, (todo, now, done) in enumerate(words.values())]


def _step(run_id, step):
    with write_transaction() as db:
        db.get(PluginRun, run_id).step = step
