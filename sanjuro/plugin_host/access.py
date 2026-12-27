"""What a plugin's code may touch in the database, enforced by SQLite's authorizer. A guard rail that keeps honest
code within what it said it uses, not a sandbox: a plugin is Python running in the server.

Code runs in a scope: the core's (no authorizer), or a plugin's (`scope(policy)`), held in a context variable. A
plugin's policy allows reading its own tables and the core tables and columns its manifest names, and writing only its
own; nothing else (no `ATTACH`, `PRAGMA` or schema change, except its own tables' while its migrations run).

SQLite asks the authorizer only when it prepares a statement, and the driver keeps prepared statements for reuse,
so a statement prepared in one scope would run unchecked in another. Setting the authorizer again expires them
(checked on 2026-12-08, docs/plans/2026-12-08-19-25-00-plugins.md). So each scope change sets it again on the
connections this thread has checked out, and a connection checked out in another scope than the one it was last
set for is set again.
"""

import sqlite3
import threading
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from sqlalchemy import event

from ..migrate import version_table
from .manifest import NEVER, NEVER_TABLES


class AccessDenied(RuntimeError):
    """A plugin asked for something its manifest doesn't name."""


_scope = ContextVar("plugin_scope", default=None)
_held = threading.local()

ALLOWED = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_TRANSACTION,
    sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_RECURSIVE,
}
WRITES = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}
SCHEMA = {
    sqlite3.SQLITE_CREATE_TABLE: 0,
    sqlite3.SQLITE_DROP_TABLE: 0,
    sqlite3.SQLITE_CREATE_INDEX: 1,
    sqlite3.SQLITE_DROP_INDEX: 1,
    sqlite3.SQLITE_ALTER_TABLE: 1,
}
# The search index's shadow tables (`search_index_data`, `_idx`, …), which full-text search writes at commit.
SEARCH_SHADOW = "search_index_"
# What Alembic reads while a plugin's migrations run. It writes the plugin's own version table.
MIGRATION_READS = {"sqlite_master", "sqlite_schema", "sqlite_temp_master"}
BATCH_TEMP = "_alembic_tmp_"
# The pragmas that only describe a table, which Alembic reads.
LOOKING_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list"}


class Policy:
    """What one plugin may touch: its own tables, and `reads` ({table: set of columns, or None for all})."""

    def __init__(self, name, tables, reads, *, migrations=False, programs=(), media=False, writes=()):
        self.name = name
        self.tables = set(tables)
        self.reads = {t: c for t, c in reads.items() if t not in NEVER_TABLES}
        self.migrations = migrations
        self.programs = set(programs)
        self.media = media
        # What of the library it may change (`Write.what`), through `plugin_api.library` and `plugin_api.subtitles`.
        self.writes = set(writes)
        # The columns its tables' foreign keys point at: SQLite reads them to check a row it writes.
        self.keys = _referenced(self.tables)
        # The last few things refused, for the log and the tests.
        self.refused = deque(maxlen=20)

    @classmethod
    def for_plugin(cls, plugin):
        """Its policy: what its manifest says it uses, all approved when it was installed."""
        reads = {read.table: set(read.columns) if read.columns else None for read in plugin.reads}
        return cls(plugin.name, plugin.tables, reads, programs=plugin.programs, media=bool(plugin.media), writes=[w.what for w in plugin.writes])

    @classmethod
    def for_migrations(cls, plugin):
        return cls(plugin.name, (*plugin.tables, *plugin.dropped), {}, migrations=True)

    def own(self, table):
        return table in self.tables or (self.migrations and (table == version_table(self.name) or table.startswith(BATCH_TEMP)))

    def reads_column(self, table, column):
        if self.own(table) or (self.migrations and table in MIGRATION_READS) or (table, column) in self.keys:
            return True
        if self.migrations and column == "id":
            # The rows a foreign key of a table its earlier versions kept points at (`Plugin.dropped`, which the
            # models no longer describe): SQLite reads them as a migration fills or drops that table.
            return True
        if table not in self.reads or (table, column) in NEVER:
            return False
        columns = self.reads[table]
        return columns is None or not column or column in columns

    def decide(self, action, arg1, arg2, source):
        if action in ALLOWED or source is not None:
            # `source` is a trigger the core's migrations wrote (the search index's), keeping its own tables current.
            return True
        if action == sqlite3.SQLITE_READ:
            return self.reads_column(arg1, arg2)
        if action in WRITES:
            # A schema change writes `sqlite_master` too; the change itself is checked below. The search index
            # (full-text) writes its own shadow tables when a transaction commits, after a core write a plugin
            # asked for (`plugin_api.library`) changed what it indexes.
            return self.own(arg1) or (self.migrations and arg1 in MIGRATION_READS) or arg1.startswith(SEARCH_SHADOW)
        if action == sqlite3.SQLITE_REINDEX:
            return self.migrations
        if action in SCHEMA:
            table = (arg1, arg2)[SCHEMA[action]]
            return self.migrations and self.own(table)
        if action == sqlite3.SQLITE_PRAGMA:
            return self.migrations and arg1 in LOOKING_PRAGMAS and (arg2 is None or self.own(arg2))
        return False

    def __call__(self, action, arg1, arg2, dbname, source):
        if self.decide(action, arg1, arg2, source):
            return sqlite3.SQLITE_OK
        self.refused.append((action, arg1, arg2))
        return sqlite3.SQLITE_DENY


def _referenced(tables):
    from ..models import Base

    keys = set()
    for name in tables:
        table = Base.metadata.tables.get(name)
        for key in table.foreign_keys if table is not None else ():
            keys.add((key.column.table.name, key.column.name))
    return keys


def current():
    """The policy of the scope this code runs in, or None for the core's."""
    return _scope.get()


def _records():
    if not hasattr(_held, "records"):
        _held.records = set()
    return _held.records


def _sync(record):
    policy = _scope.get()
    if record.info.get("sanjuro.policy", False) is not policy and record.dbapi_connection is not None:
        record.dbapi_connection.set_authorizer(policy)
        record.info["sanjuro.policy"] = policy


def _sync_held():
    thread = threading.get_ident()
    for record in list(_records()):
        if record.info.get("sanjuro.thread") == thread:
            _sync(record)


def install(engine):
    """Keep each connection's authorizer in step with the scope of the thread using it."""

    @event.listens_for(engine, "checkout")
    def _checkout(_dbapi, record, _proxy):
        record.info["sanjuro.thread"] = threading.get_ident()
        _records().add(record)
        _sync(record)

    @event.listens_for(engine, "checkin")
    def _checkin(_dbapi, record):
        _records().discard(record)


@contextmanager
def scope(policy):
    """Run the block in `policy`'s scope (None: the core's)."""
    token = _scope.set(policy)
    _sync_held()
    try:
        yield policy
    finally:
        _scope.reset(token)
        _sync_held()


def core_api(fn):
    """A core function plugins may call: it runs in the core's scope, whatever scope it's called from."""

    @wraps(fn)
    def run(*args, **kwargs):
        if _scope.get() is None:
            return fn(*args, **kwargs)
        with scope(None):
            return fn(*args, **kwargs)

    run.core_api = True
    return run


def core_write(what):
    """`core_api` for a function that changes the library: a plugin may call it when its manifest says it changes `what`
    (`manifest.WRITES`)."""

    def register(fn):
        as_core = core_api(fn)

        @wraps(fn)
        def run(*args, **kwargs):
            policy = _scope.get()
            if policy is not None and what not in policy.writes:
                raise AccessDenied(f"{policy.name} doesn't say it changes {what} (`Plugin.writes`).")
            return as_core(*args, **kwargs)

        run.core_api = True
        return run

    return register
