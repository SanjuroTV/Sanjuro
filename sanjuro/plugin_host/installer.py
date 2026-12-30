"""Installing a plugin, or another version of it, from its file (`packages`) while the server is up:

1. The file is read and unpacked beside the others, and its code run in a process of its own (`trial`). Until here
   nothing has changed.
2. The plugin is off while its code is put in place and its migrations run, in one transaction, in a process that has the
   new code. If they fail, the version there was comes back.
3. The server's processes load it (`reload`). One that still has the old code keeps the plugin off (`state.RELOADING`).

Interrupted between 2 and 3, the next start finishes it: it runs the migrations of the code that's in place
(`migrate.upgrade_installed`).
"""

from flask import current_app
from sqlalchemy.orm import Session

from .. import runs
from ..db import engine, write_transaction
from ..models import BackupRun, Plugin as PluginRow
from . import directory, lifecycle, packages, registry, reload, state, trial

UPDATING = "Another version of it is being installed."


def look(path):
    """What a plugin's file says it is, its SHA-256, and what's installed of it: `(said, digest, state.Row or None)`.
    None of its code is run. Raises PluginError when this server can't have it."""
    try:
        said, digest = packages.read(path)
    except packages.BadPackage as error:
        raise lifecycle.PluginError(str(error)) from None
    why = registry.api_fault(said["api"])
    if why:
        raise lifecycle.PluginError(f"{said['label']} can’t be installed. {why}")
    copy = directory.copy()
    listed = copy.directory.plugins.get(said["name"]) if copy is not None else None
    if listed is not None and (why := listed.blocked_why(said["version"])):
        raise lifecycle.PluginError(f"{said['label']} {said['version']} can’t be installed: it was blocked. {why}")
    state.refresh()
    return said, digest, state.recorded(said["name"])


def install(path, *, user_id=None, load=True):
    """Install a plugin's file, approving all it says it uses. Returns `(said, whether the server is loading it)`. `load`: False
    when the caller has the server load it (`reload`), after installing others too."""
    said, digest, row = look(path)
    root, name, label = current_app.config["PLUGIN_CODE"], said["name"], said["label"]

    def fail(why, error=None):
        raise lifecycle.PluginError(f"{label} couldn’t be installed, and nothing was changed. {why}") from error

    if registry.folder(name) is not None and not registry.installed_here(name):
        fail("SANJURO_PLUGIN_PATH has another copy of it, which is used instead.")
    with Session(engine()) as db:
        run_id = runs.active_id(db, BackupRun)
        if run_id is not None and db.get(BackupRun, run_id).kind == "restore":
            fail("A backup is being restored. Try again when it has finished.")
    try:
        with packages.lock(root), packages.unpacked(root, path) as folder:
            lifecycle.not_while_stopping()  # under the lock, which `updating.get_ready` doesn't get past
            _agrees(trial.run("look", name, config=current_app.config, folder=folder), said, fail)
            before = packages.current(root, name)
            after = packages.place(root, folder, said, digest)
            _put_in(root, name, before, after, row, user_id, fail)
            packages.tidy(root, name, (before, after))
    except BlockingIOError as error:
        fail("Another plugin is being installed. Try again in a minute.", error)
    except (packages.BadPackage, trial.Failed) as error:
        fail(str(error), error)
    state.stale()
    state.refresh_if_stale()
    return said, load and reload.reload()


def borrow(path):
    """Put a plugin's file in place and load it into this process, for a restore to install (`restoring`). Nothing's
    recorded. Raises PluginError, having changed nothing."""
    said, digest, _row = look(path)
    root, name = current_app.config["PLUGIN_CODE"], said["name"]

    def fail(why, error=None):
        raise lifecycle.PluginError(f"{said['label']} couldn’t be installed, and nothing was changed. {why}") from error

    if name in registry.available() or name in registry.faults():
        fail("Its code is already on this server.")
    try:
        with packages.lock(root), packages.unpacked(root, path) as folder:
            _agrees(trial.run("look", name, config=current_app.config, folder=folder), said, fail)
            after = packages.place(root, folder, said, digest)
            packages.use(root, name, after)
            fault = registry.load(name, after)
            if fault is not None:
                packages.remove(root, name)
                fail(fault.why)
            state.never_set_up(name)
    except BlockingIOError as error:
        fail("Another plugin is being installed. Try again in a minute.", error)
    except (packages.BadPackage, trial.Failed) as error:
        fail(str(error), error)


def _agrees(found, said, fail):
    """It was loaded with its plugin.json beside it, which the registry has compared; the file is what was looked at."""
    if any(found["plugin"][f] != said[f] for f in ("name", "version", "access_hash")):
        fail("It isn’t what its plugin.json says.")


def _put_in(root, name, before, after, row, user_id, fail):
    if row is not None:
        _note(name, UPDATING)
    packages.use(root, name, after)
    try:
        trial.run("install", name, config=current_app.config, user_id=user_id)
    except BaseException as error:
        packages.use(root, name, before)
        if after != before:
            packages.tidy(root, name, (before,))
        if row is not None:
            _note(name, row.problem)
        elif before is None:
            packages.remove(root, name)
        if isinstance(error, trial.Failed):
            fail(str(error), error)
        raise


def _note(name, problem):
    """Why it's off, in every process."""
    with write_transaction() as db:
        db.get(PluginRow, name).problem = problem
        state.bump(db)
