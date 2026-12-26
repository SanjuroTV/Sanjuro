"""Alembic, run from code. The core's migrations are the `core` branch (`migrations/versions/`); each plugin's are a
branch of their own, labelled with its name, in its package (`sanjuro/plugins/<name>/migrations/`). Upgrading
runs the core's; a plugin's run when it's installed (`plugin_host.lifecycle`)."""

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.script.revision import RangeNotAncestorError

ROOT = Path(__file__).resolve().parent.parent
CORE = "core"


def _config():
    from .plugin_host import registry

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    folders = [ROOT / "migrations" / "versions", *(p.migrations for p in registry.available().values() if p.migrations)]
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option("version_locations", os.pathsep.join(str(f) for f in folders))
    return cfg


def _script():
    return ScriptDirectory.from_config(_config())


def upgrade(engine, revision="head"):
    """The core's migrations, to `revision` (its newest by default)."""
    _run(engine, f"{CORE}@head" if revision == "head" else revision, up=True)


def downgrade(engine, revision):
    """The core back to an older revision, as `upgrade` runs."""
    _run(engine, revision, up=False)


def upgrade_branch(engine, name):
    """A plugin's migrations, to its newest."""
    _run_branch(engine, f"{name}@head", up=True)


def upgrade_installed(engine):
    """Each installed plugin's migrations, to its newest (a plugin updated with the code), for those whose code is
    here. `plugins` is read by primary key."""
    from sqlalchemy import text

    from .plugin_host import registry

    names = list(registry.available())
    if not names:
        return
    with engine.connect() as conn:
        try:
            installed = conn.execute(
                text("SELECT name FROM plugins WHERE name IN (" + ", ".join(f":n{i}" for i in range(len(names))) + ")"),
                {f"n{i}": name for i, name in enumerate(names)},
            ).scalars().all()
        except Exception:  # noqa: BLE001  (a database from before plugins has no `plugins` table)
            return
    for name in installed:
        upgrade_branch(engine, name)


def downgrade_branch(engine, name):
    """A plugin's migrations undone: its tables dropped."""
    _run_branch(engine, f"{name}@base", up=False)


def _heads(conn):
    return MigrationContext.configure(conn).get_current_heads()


def _core_of(script, heads):
    """The core's revision among the database's heads (each plugin installed adds one)."""
    for head in heads:
        if CORE in _labels(script, head):
            return head
    return None


def current(engine):
    """The core's revision in the database, or None before the first migration."""
    script = _script()
    with engine.connect() as conn:
        return _core_of(script, _heads(conn))


def branch_head(engine, name):
    """A plugin's revision in the database, or None when its migrations haven't run."""
    script = _script()
    with engine.connect() as conn:
        for head in _heads(conn):
            if name in _labels(script, head):
                return head
    return None


def newest(name):
    """The newest revision of a branch in this code (`core`, or a plugin's name)."""
    return _script().get_revision(f"{name}@head").revision


def _labels(script, revision):
    """The branch labels on the way from `revision` down to its branch's base, along `down_revision` only: a
    plugin's branch depends on a core revision (`depends_on`) without being part of the core's."""
    labels, todo = set(), [revision]
    while todo:
        found = script.get_revision(todo.pop())
        if found is None:
            continue
        labels |= set(found.branch_labels or ())
        down = found.down_revision
        todo.extend(down if isinstance(down, tuple) else [down] if down else [])
    return labels


def known(revision, branch=CORE):
    """Whether `revision` is one of this code's migrations of `branch` (a backup from a newer server names one it
    isn't)."""
    try:
        script = _script()
        return script.get_revision(revision) is not None and branch in _labels(script, revision)
    except Exception:  # noqa: BLE001  (Alembic raises several kinds for a revision it doesn't have)
        return False


def _groups(script, current, revision, up):
    """The revisions to run, as `[(the revision to stop at, foreign keys off)]`: runs of neighbours that agree.

    A migration that rebuilds a table others point at says `FOREIGN_KEYS_OFF = True` (`collections`, say, which
    videos and entries point at): SQLite's procedure for that needs them off, or dropping the old table runs
    their ON DELETE actions. Every other migration runs with them on, as the app does, since one that deletes
    rows may count on their cascades."""
    if up:
        try:
            revisions = list(reversed(list(script.iterate_revisions(revision, current))))
        except RangeNotAncestorError:
            return []  # already past it: nothing to do, as Alembic does
        steps = [(r.revision, getattr(r.module, "FOREIGN_KEYS_OFF", False)) for r in revisions]
    else:
        revisions = list(script.iterate_revisions(current, revision))
        steps = [(r.down_revision or "base", getattr(r.module, "FOREIGN_KEYS_OFF", False)) for r in revisions]
    groups = []
    for target, off in steps:
        if groups and groups[-1][1] == off:
            groups[-1] = (target, off)
        else:
            groups.append((target, off))
    return groups


def _run(engine, revision, *, up):
    cfg = _config()
    script = ScriptDirectory.from_config(cfg)
    if revision != "base" and "@" in revision:
        revision = script.get_revision(revision).revision
    with engine.connect() as conn:
        current = _core_of(script, _heads(conn)) or "base"
        conn.rollback()
        # The pragma is a no-op inside a transaction, so it's set on the driver's connection before SQLAlchemy
        # begins one, and each group of migrations runs in a transaction of its own.
        raw = conn.connection.dbapi_connection
        try:
            for target, off in _groups(script, current, revision, up):
                raw.execute("PRAGMA foreign_keys=" + ("OFF" if off else "ON"))
                with conn.begin():
                    cfg.attributes["connection"] = conn
                    (command.upgrade if up else command.downgrade)(cfg, target)
        finally:
            raw.execute("PRAGMA foreign_keys=ON")


def _run_branch(engine, target, *, up):
    """A plugin's branch, in one transaction, inside its database scope: its migrations may change only its own
    tables (`plugin_host.access`)."""
    from .plugin_host import access, registry

    cfg = _config()
    plugin = registry.available()[target.partition("@")[0]]
    with engine.connect() as conn:
        with access.scope(access.Policy.for_migrations(plugin)):
            with conn.begin():
                cfg.attributes["connection"] = conn
                (command.upgrade if up else command.downgrade)(cfg, target)
