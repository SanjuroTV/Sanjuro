"""Installing, turning on and off, and uninstalling plugins. Each is quick (a plugin's migrations make a few
tables), so it runs in the request or the command that asked for it.

Installing approves everything the plugin's manifest says it uses: there's nothing to pick item by item. It's
approved again, the same way, when a new version needs more.
"""

import functools
import json
import shutil
from pathlib import Path

from flask import current_app
from sqlalchemy import delete

from .. import migrate, updating
from ..db import engine, write_transaction
from ..models import Plugin as PluginRow, ProfilePref, Setting, utcnow
from . import libraries, packages, problems, registry, state


# What's recorded when a plugin's migrations fail at a start (`migrate.upgrade_installed`).
TABLES_FAILED = "Its tables couldn’t be updated; the server’s log says why. It’s tried again when the server restarts."


class PluginError(Exception):
    """Why a change to a plugin can't be made, for the page or the command."""


def tables_json(plugin):
    """Its tables as `plugins.tables` keeps them, to drop them when its code is gone: its own now and those an
    earlier version kept."""
    return json.dumps([*plugin.tables, *plugin.dropped])


def _plugin(name):
    plugin = registry.available().get(name)
    if plugin is None and state.installed(name):
        raise PluginError(f"{state.label(name)} can’t be used. {state.why(name)}")
    if plugin is None:
        raise PluginError(f"There’s no plugin named {name}.")
    return plugin


def not_while_stopping():
    """Its files and tables change one after the other, which being stopped for an update of Sanjuro would cut off."""
    if updating.stopping():
        raise PluginError(updating.UPDATING)


def _kept_whole(change):
    """For what changes a plugin's tables and rows one after the other: Sanjuro isn't stopped for an update meanwhile
    (`updating.get_ready`), and it isn't begun once Sanjuro is about to be."""

    @functools.wraps(change)
    def whole(*args, **more):
        with packages.changing(current_app.config["PLUGIN_CODE"]):
            not_while_stopping()
            return change(*args, **more)

    return whole


@_kept_whole
def install(name, *, user_id=None, keep_state=False):
    """Install a plugin (or approve a newer version's access): run its migrations, record what was approved, and
    turn it on. `keep_state`: one that was installed and off stays off (another version of it)."""
    plugin = _plugin(name)
    try:
        migrate.upgrade_branch(engine(), name)
    except Exception as error:  # noqa: BLE001  (they run in one transaction, so nothing of them stays)
        current_app.logger.exception("The %s plugin's migrations failed", name)
        raise PluginError(f"{plugin.label} couldn’t be installed: its tables couldn’t be made. Nothing was changed.") from error
    with write_transaction() as db:
        row = db.get(PluginRow, name)
        if row is None:
            row = PluginRow(name=name, installed_at=utcnow(), installed_by=user_id)
            db.add(row)
        if not keep_state or row.state is None:
            row.state = state.ENABLED
        row.version, row.access_hash = plugin.version, plugin.access_hash()
        row.label, row.tables, row.problem = plugin.label, tables_json(plugin), None
        row.changed_at, row.changed_by = utcnow(), user_id
        state.bump(db)
    state.refresh()
    libraries.look()


def _set_state(name, wanted, user_id):
    plugin = _plugin(name)
    with write_transaction() as db:
        row = db.get(PluginRow, name)
        if row is None:
            raise PluginError(f"{plugin.label} isn’t installed.")
        if wanted == state.ENABLED and row.problem:
            raise PluginError(f"{plugin.label} can’t be turned on. {row.problem}")
        if wanted == state.ENABLED and state.status(name) == state.BLOCKED:
            raise PluginError(f"{plugin.label} can’t be turned on. {state.why(name)}")
        if wanted == state.ENABLED and row.access_hash != plugin.access_hash():
            raise PluginError(f"This version of {plugin.label} needs more than was approved: install it again to approve it.")
        row.state, row.changed_at, row.changed_by = wanted, utcnow(), user_id
        state.bump(db)
    problems.clear(name)
    state.refresh()
    libraries.look()


def enable(name, *, user_id=None):
    _set_state(name, state.ENABLED, user_id)


def disable(name, *, user_id=None):
    _set_state(name, state.DISABLED, user_id)


def files(name, app=None):
    """The plugin's own folder: `DATA_DIR/plugins/<name>/`."""
    return Path((app or current_app).config["DATA_DIR"]) / "plugins" / name


def _prefix_range(column, prefix):
    """Keys starting with `prefix`, as a range on the column's index."""
    return (column >= prefix) & (column < prefix[:-1] + chr(ord(prefix[-1]) + 1))


@_kept_whole
def uninstall(name, *, user_id=None):
    """Delete its settings, preferences and files, then drop its tables. Turned off first, so nothing of it runs
    meanwhile; a backup is offered before (the dialog). Without its code, the tables recorded when it was installed
    are dropped. One installed from a file loses its code too, and the server loads the plugins again without it. Returns
    its label."""
    from ..queues import store as queue_store
    from . import reload

    plugin, row, label = registry.available().get(name), state.recorded(name), state.label(name)
    if row is None:
        raise PluginError(f"There’s no plugin named {name} installed.")
    if plugin is None and row.tables is None:
        raise PluginError(f"{label} can’t be uninstalled without its code: which tables are its own was never recorded.")
    with write_transaction() as db:
        queue_store.delete_queues(db, name)
        db.execute(delete(Setting).where(_prefix_range(Setting.key, f"plugin.{name}.")))
        db.execute(delete(ProfilePref).where(_prefix_range(ProfilePref.key, f"{name}.")))
        db.execute(delete(PluginRow).where(PluginRow.name == name))
        state.bump(db)
    state.refresh()
    _drop_tables(name, plugin, row)
    shutil.rmtree(files(name), ignore_errors=True)
    libraries.remove(name)
    problems.clear(name)
    if packages.remove(current_app.config["PLUGIN_CODE"], name):
        reload.reload()
    return label


def _drop_tables(name, plugin, row):
    """By its own migrations, or by name when its code is gone or they fail."""
    if plugin is not None:
        try:
            return migrate.downgrade_branch(engine(), name)
        except Exception:  # noqa: BLE001  (it's leaving: its tables go either way)
            current_app.logger.exception("The %s plugin's migrations couldn't be undone; dropping its tables", name)
    own = [*(row.tables or ()), *((*plugin.tables, *plugin.dropped) if plugin is not None else ())]
    migrate.drop_tables(engine(), name, dict.fromkeys(own))
