"""Installing, turning on and off, and uninstalling plugins. Each is quick (a plugin's migrations make a few
tables), so it runs in the request or the command that asked for it.

Installing approves everything the plugin's manifest says it uses: there's nothing to pick item by item. A plugin
that didn't come with Sanjuro is approved again, the same way, when a new version needs more.
"""

import shutil
from pathlib import Path

from flask import current_app
from sqlalchemy import delete

from .. import migrate
from ..db import engine, write_transaction
from ..models import Plugin as PluginRow, ProfilePref, Setting, utcnow
from . import problems, registry, state


class PluginError(Exception):
    """Why a change to a plugin can't be made, for the page or the command."""


def _plugin(name):
    plugin = registry.available().get(name)
    if plugin is None:
        raise PluginError(f"There’s no plugin named {name}.")
    return plugin


def install(name, *, user_id=None):
    """Install a plugin (or approve a newer version's access): run its migrations, record what was approved, and
    turn it on."""
    plugin = _plugin(name)
    migrate.upgrade_branch(engine(), name)
    with write_transaction() as db:
        row = db.get(PluginRow, name)
        if row is None:
            row = PluginRow(name=name, installed_at=utcnow(), installed_by=user_id)
            db.add(row)
        row.version, row.state, row.access_hash = plugin.version, state.ENABLED, plugin.access_hash()
        row.changed_at, row.changed_by = utcnow(), user_id
        state.bump(db)
    state.refresh()


def _set_state(name, wanted, user_id):
    plugin = _plugin(name)
    with write_transaction() as db:
        row = db.get(PluginRow, name)
        if row is None:
            raise PluginError(f"{plugin.label} isn’t installed.")
        if wanted == state.ENABLED and row.access_hash != plugin.access_hash() and not registry.bundled(name):
            raise PluginError(f"This version of {plugin.label} needs more than was approved: install it again to approve it.")
        if registry.bundled(name):
            # A bundled plugin's access is approved with the release.
            row.version, row.access_hash = plugin.version, plugin.access_hash()
        row.state, row.changed_at, row.changed_by = wanted, utcnow(), user_id
        state.bump(db)
    problems.clear(name)
    state.refresh()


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


def uninstall(name, *, user_id=None):
    """Delete its settings, preferences and files, then drop its tables. Turned off first, so nothing of it runs
    meanwhile; a backup is offered before (the dialog)."""
    from ..queues import registry as queues, store as queue_store

    plugin = _plugin(name)
    with write_transaction() as db:
        for bound in queues.of(name):
            queue_store.delete_queue(db, bound.key)
        db.execute(delete(Setting).where(_prefix_range(Setting.key, f"plugin.{name}.")))
        db.execute(delete(ProfilePref).where(_prefix_range(ProfilePref.key, f"{name}.")))
        db.execute(delete(PluginRow).where(PluginRow.name == name))
        state.bump(db)
    state.refresh()
    migrate.downgrade_branch(engine(), name)
    shutil.rmtree(files(name), ignore_errors=True)
    return plugin
