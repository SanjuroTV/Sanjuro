"""Plugins' parts of a backup (docs/plans/2026-12-08-19-25-00-plugins.md, Backups).

A backup's manifest has a `plugins` field: each installed plugin's version, schema revision, state and its
section (version, files, counts), whose files are under `plugins/<name>/`. Restoring gives each plugin in the
backup the backup's state and loads its section through its `replace`; one installed here but not in the backup is
kept, turned off, with its tables emptied (the restore replaces this server's data). One installed here whose code is
gone isn't in a backup, since only its code can write its part, and a restore keeps it, emptied, unless it's downloaded for the restore
(`restoring`) because the backup has it.
"""

import json

from sqlalchemy import delete

from .. import migrate
from ..db import engine, write_transaction
from ..models import Plugin as PluginRow, utcnow
from . import access, directory, lifecycle, packages, registry, state
from .context import context


class _Out:
    """Where a plugin's export writes: `json(file, data)` into `plugins/<name>/`."""

    def __init__(self, writer, name):
        self.writer = writer
        self.name = name

    def json(self, file, data):
        self.writer.json(f"plugins/{self.name}/{file}", data)


class Section:
    """A plugin's part of a backup being restored: `json(file, default)` reads `plugins/<name>/<file>`, whose size
    and checksum were checked with the rest."""

    def __init__(self, backup, name, entry):
        self.backup = backup
        self.name = name
        self.version = entry["version"]
        self.files = entry.get("files") or {}

    def json(self, file, default=None):
        path = f"plugins/{self.name}/{file}"
        if path not in self.files:
            return default
        try:
            data = json.loads(self.backup.zip.read(path))
        except (KeyError, ValueError, RuntimeError):
            return default
        return data if default is None or isinstance(data, type(default)) else default


def export(db, writer):
    """Write each installed plugin's section, in its scope. Returns the manifest's `plugins` field."""
    state.refresh(db)
    copy, found = directory.copy(), {}
    for name, plugin in registry.available().items():
        status = state.status(name)
        if status == state.AVAILABLE:
            continue
        entry = {
            "label": plugin.label,
            "version": plugin.version,
            "schema": migrate.branch_head(engine(), name),
            "state": status,
        }
        if registry.installed_here(name) and copy is not None and name in copy.directory.plugins:
            # Whose it is: another's plugin with the same name is never downloaded for it.
            entry["repo"] = copy.directory.plugins[name].repo
        if plugin.backup is not None:
            writer.section = f"plugins/{name}"
            with context(name).scope():
                counts = plugin.backup.export(context(name), db, _Out(writer, name))
            entry["section"] = {
                "version": plugin.backup.version,
                "files": writer.files.get(writer.section, {}),
                "counts": counts or {},
            }
            writer.section = None
        found[name] = entry
    return found


def check(field):
    """The backup's plugins this server can restore, `{name: entry}`, and the labels of those it can't (their code
    isn't here). Raises ValueError, saying why and what to do, for one newer than this server's."""
    restorable, left_out = {}, []
    for name, entry in (field if isinstance(field, dict) else {}).items():
        plugin = registry.available().get(name)
        if plugin is None or not isinstance(entry, dict):
            left_out.append(str(name)[:64])
            continue
        schema = entry.get("schema")
        if schema is not None and not (isinstance(schema, str) and migrate.known(schema, branch=name)):
            raise ValueError(*_newer(name, plugin))
        section = entry.get("section")
        if section is not None:
            version = section.get("version") if isinstance(section, dict) else None
            if not isinstance(version, int) or version < 1:
                raise ValueError(f"its {plugin.label} can’t be read")
            if plugin.backup is None or version > plugin.backup.version:
                raise ValueError(*_newer(name, plugin))
        restorable[name] = entry
    return restorable, left_out


def _newer(name, plugin):
    what = "this server" if registry.bundled(name) else f"{plugin.label} in Library → Plugins"
    return f"its {plugin.label} is newer than this server’s", f"Update {what}, then upload it again."


def absent(field):
    """The backup's plugins whose code isn't here, `{name: entry}`: those `restoring` may be able to download."""
    return {
        name: entry for name, entry in (field if isinstance(field, dict) else {}).items()
        if name not in registry.available() and isinstance(entry, dict) and packages.NAME.fullmatch(name)
    }  # fmt: skip


def section_files(entry):
    section = entry.get("section")
    files = section.get("files") if isinstance(section, dict) else None
    return files if isinstance(files, dict) else {}


def here(app):
    """This server's installed plugins: `{name: status}`, as `stage` needs them."""
    return {name: state.status(name, app) for name in registry.available() if state.installed(name, app)}


def without_code(app):
    """This server's installed plugins whose code is gone: `{name: state.Row}`, as `stage` and the copy need them."""
    return {name: state.recorded(name, app) for name in state.without_code(app)}


@access.core_api
def stage(backup, restorable, installed, stranded=None):
    """In a staging library being restored (its app's context): migrate the plugins it will have, record their
    states, and load each one's section in its scope. `stranded`: those here without code, recorded as they are.
    Returns `{name: counts}`."""
    available = registry.available()
    names = list(dict.fromkeys([*restorable, *installed]))
    for name in names:
        migrate.upgrade_branch(engine(), name)
    with write_transaction() as db:
        # The migrations record the plugins a new server starts with. One that's neither here nor in the backup isn't
        # installed, and has no tables. Reads all of `plugins`, a row per plugin installed.
        db.execute(delete(PluginRow).where(PluginRow.name.not_in(names)))
        for name in names:
            plugin = available[name]
            entry = restorable.get(name)
            wanted = entry.get("state") if entry is not None else state.DISABLED
            if wanted not in (state.ENABLED, state.DISABLED):
                # A plugin waiting for its newer access to be approved there is restored off.
                wanted = state.DISABLED
            # The staging library's migrations may have recorded it already (a plugin every server has).
            row = db.get(PluginRow, name) or PluginRow(name=name, installed_at=utcnow())
            row.version, row.state, row.access_hash = plugin.version, wanted, plugin.access_hash()
            row.label, row.tables = plugin.label, lifecycle.tables_json(plugin)
            db.add(row)
        for name, kept in (stranded or {}).items():
            db.add(PluginRow(
                name=name, version=kept.version, state=state.DISABLED, access_hash=kept.access_hash, installed_at=utcnow(),
                label=kept.label, tables=None if kept.tables is None else json.dumps(kept.tables),
            ))  # fmt: skip
        state.bump(db)
    counts = {}
    for name, entry in restorable.items():
        plugin = available[name]
        section = entry.get("section")
        if plugin.backup is None or not isinstance(section, dict):
            continue
        with access.scope(access.Policy.for_plugin(plugin)), write_transaction() as db:
            counts[name] = plugin.backup.replace(context(name), db, Section(backup, name, section)) or {}
    return counts
