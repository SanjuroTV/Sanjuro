"""Alembic, run from code. The core's migrations (`migrations/versions/`) and each plugin's (`migrations/` in its
package) are histories of their own, each with its own version table: the core's is `alembic_version`, a plugin's
`alembic_version_<name>`. So a plugin whose code is gone, or whose migrations are broken, never stops the core's or
another plugin's. Upgrading runs the core's; a plugin's run when it's installed (`plugin_host.lifecycle`) and at each
start (`upgrade_installed`)."""

import logging
import secrets
from pathlib import Path

import click
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.script.revision import RangeNotAncestorError

ROOT = Path(__file__).resolve().parent.parent
CORE = "core"
log = logging.getLogger(__name__)


def version_table(name=CORE):
    """Where a history's place is kept: the core's, or a plugin's own."""
    return "alembic_version" if name == CORE else f"alembic_version_{name}"


def _config(name=CORE):
    """Alembic's settings for one history, or None for a plugin without migrations."""
    from .plugin_host import registry

    folder = ROOT / "migrations" / "versions" if name == CORE else registry.available()[name].migrations
    if folder is None:
        return None
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("path_separator", "os")
    # Alembic reads `%` as the start of a setting's name.
    cfg.set_main_option("version_locations", str(folder).replace("%", "%%"))
    cfg.attributes["version_table"] = version_table(name)
    return cfg


def _script(name=CORE):
    cfg = _config(name)
    return ScriptDirectory.from_config(cfg) if cfg is not None else None


def upgrade(engine, revision="head"):
    """The core's migrations, to `revision` (its newest by default)."""
    _run(engine, revision, up=True)


def downgrade(engine, revision):
    """The core back to an older revision, as `upgrade` runs."""
    _run(engine, revision, up=False)


def upgrade_branch(engine, name):
    """A plugin's migrations, to its newest."""
    _run_branch(engine, name, "head", up=True)


def upgrade_installed(engine):
    """Each installed plugin's migrations, to its newest (a plugin updated with the code), for those whose code is
    here, recording its version, name and tables so it can be shown and uninstalled without its code. One whose migrations
    fail is left as it was (they run in one transaction) and marked, so it's off until they work: `{name: error}`.
    Reads all of `plugins`, a row per installed plugin."""
    from sqlalchemy import text

    from .plugin_host import lifecycle, registry

    with engine.connect() as conn:
        installed = {row[0]: tuple(row[1:]) for row in conn.execute(text("SELECT name, version, label, tables, problem FROM plugins ORDER BY name"))}
    wrong = {}
    for name, before in installed.items():
        plugin = registry.available().get(name)
        if plugin is None:
            continue
        try:
            upgrade_branch(engine, name)
        except Exception as error:  # noqa: BLE001  (a plugin's failure never stops the server from starting)
            log.exception("The %s plugin's migrations failed", name)
            wrong[name] = error
        now = (plugin.version, plugin.label, lifecycle.tables_json(plugin), lifecycle.TABLES_FAILED if name in wrong else None)
        if now == before:
            continue
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE plugins SET version = :version, label = :label, tables = :tables, problem = :problem WHERE name = :name"),
                {"name": name, "version": now[0], "label": now[1], "tables": now[2], "problem": now[3]},
            )
            # As `state.bump`, which needs the app: whoever has read what's installed reads it again.
            conn.execute(text("UPDATE settings SET value = :v WHERE key = 'plugins_version'"), {"v": secrets.token_hex(8)})
    return wrong


def downgrade_branch(engine, name):
    """A plugin's migrations undone: its tables dropped, and its version table with them."""
    _run_branch(engine, name, "base", up=False)


def drop_tables(engine, name, tables):
    """A plugin's tables dropped by name, for one whose migrations can't be run (its code is gone). Never one of the
    core's."""
    from .plugin_host import registry

    quote = engine.dialect.identifier_preparer.quote
    with engine.connect() as conn:
        # As in `_run`: a no-op inside a transaction. Off, so tables that point at each other go in any order.
        raw = conn.connection.dbapi_connection
        raw.execute("PRAGMA foreign_keys=OFF")
        try:
            with conn.begin():
                for table in [*(t for t in tables if t not in registry.CORE_TABLES), version_table(name)]:
                    conn.exec_driver_sql(f"DROP TABLE IF EXISTS {quote(table)}")
        finally:
            raw.execute("PRAGMA foreign_keys=ON")


def _current(conn, name=CORE):
    return MigrationContext.configure(conn, opts={"version_table": version_table(name)}).get_current_revision()


def current(engine):
    """The core's revision in the database, or None before the first migration."""
    return branch_head(engine, CORE)


def branch_head(engine, name):
    """A plugin's revision in the database, or None when its migrations haven't run."""
    with engine.connect() as conn:
        return _current(conn, name)


def newest(name=CORE):
    """The newest revision of a history in this code (`core`, or a plugin's name)."""
    return _script(name).get_current_head()


def known(revision, branch=CORE):
    """Whether `revision` is one of this code's migrations of `branch` (a backup from a newer server names one it
    isn't)."""
    try:
        return _script(branch).get_revision(revision) is not None
    except Exception:  # noqa: BLE001  (Alembic raises several kinds for a revision it doesn't have)
        return False


class UnknownDatabase(click.ClickException):
    """The database is at a revision this code doesn't have. `flask` commands show it as their error. Its exit code tells the launcher
    apart from others `prepare` can have (`sanjuro/start.py`)."""

    exit_code = 3


def refuse_unknown(engine):
    """Raise `UnknownDatabase` when the core's revision in the database isn't one of this code's: it's from a newer Sanjuro, or
    from before the first migrations were folded into one, which can't be told apart. Only reads."""
    at = current(engine)
    if at is not None and not known(at):
        raise UnknownDatabase(
            f"This version of Sanjuro doesn't know this database (its revision is {at}). Nothing was changed. "
            "It's most likely from a newer version: run that one, or a newer one."
        )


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
    if revision == "head":
        revision = script.get_current_head()
    with engine.connect() as conn:
        current = _current(conn) or "base"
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


def _run_branch(engine, name, target, *, up):
    """A plugin's migrations, in one transaction, inside its database scope: they may change only its own tables
    (`plugin_host.access`)."""
    from .plugin_host import access, registry

    cfg = _config(name)
    if cfg is None:
        return
    with engine.connect() as conn:
        with access.scope(access.Policy.for_migrations(registry.available()[name])):
            with conn.begin():
                cfg.attributes["connection"] = conn
                (command.upgrade if up else command.downgrade)(cfg, target)
                if target == "base":
                    quote = engine.dialect.identifier_preparer.quote
                    conn.exec_driver_sql(f"DROP TABLE IF EXISTS {quote(version_table(name))}")
