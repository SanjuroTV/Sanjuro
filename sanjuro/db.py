import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime

from flask import current_app, g
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from .config import slow_storage

_WORD = re.compile(r"\w+", re.UNICODE)


def _words(value):
    """Lower-case words without accents: "Pokémon (MST3K)" -> ["pokemon", "mst3k"]."""
    plain = unicodedata.normalize("NFKD", value or "")
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    return _WORD.findall(plain.casefold())


def words_start(title, description, typed):
    """1 when every typed word starts a word of the title or the description, like `\\bmst` (SQL: `words_start`).

    The same matching as the search box: "mst" finds "MST3K", never "broomsticks".
    """
    wanted = _words(typed)
    if not wanted:
        return 1
    have = _words(title) + _words(description)
    return int(all(any(word.startswith(w) for word in have) for w in wanted))



def _sqlite_datetime(value):
    """A datetime as SQLAlchemy stores `DateTime` columns in SQLite: `2026-11-27 00:13:14.000000`.

    Raw SQL (`text(...)`) hands datetimes to sqlite3 itself. Its default adapter is deprecated since Python 3.12
    and drops the microseconds when they're zero, so its strings wouldn't compare with stored ones.
    """
    return value.strftime("%Y-%m-%d %H:%M:%S.%f")


sqlite3.register_adapter(datetime, _sqlite_datetime)
sqlite3.register_adapter(date, date.isoformat)

def make_engine(url):
    engine = create_engine(url)
    slow = slow_storage()

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, _record):
        # Let SQLAlchemy emit BEGIN itself so writers can ask for BEGIN IMMEDIATE.
        dbapi_conn.isolation_level = None
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        if slow:
            # Don't wait for the storage after each change, which holds up everyone else who writes. A power cut can
            # then lose the last few changes, but doesn't harm the database.
            cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()
        dbapi_conn.create_function("words_start", 3, words_start, deterministic=True)

    @event.listens_for(engine, "begin")
    def _on_begin(conn):
        immediate = conn.get_execution_options().get("sqlite_immediate", False)
        conn.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")

    from .plugin_host import access

    access.install(engine)
    return engine


def init_app(app):
    app.extensions["sanjuro.engine"] = make_engine(app.config["DATABASE_URL"])
    app.teardown_appcontext(_close_db)


def engine():
    return current_app.extensions["sanjuro.engine"]


def get_db():
    """This request's read session. `info["reads"]` lets read-only lookups cache what they find."""
    if "db" not in g:
        g.db = Session(engine(), expire_on_commit=False, info={"reads": {}})
    return g.db


# Per thread: what waits for each open write transaction to commit (`after_commit`), innermost last.
_open = threading.local()


@contextmanager
def write_transaction():
    """A session whose transaction starts with BEGIN IMMEDIATE.

    Taking SQLite's write lock up front means a read-then-write sequence can't
    interleave with another writer, which plain BEGIN doesn't guarantee.
    """
    session = Session(engine().execution_options(sqlite_immediate=True), expire_on_commit=False)
    if not hasattr(_open, "waiting"):
        _open.waiting = []
    waiting = []
    _open.waiting.append(waiting)
    try:
        with session.begin():
            yield session
    finally:
        _open.waiting.pop()
        session.close()
    for fn in waiting:
        try:
            fn()
        except Exception:  # noqa: BLE001  (logged: what was written is saved, so the caller mustn't see a failure)
            current_app.logger.exception("Failed after a commit")


def after_commit(fn):
    """Call `fn()` once this thread's write transaction has committed (never, if it's rolled back), or now when
    none is open. For telling others of rows they couldn't see yet. After a commit, what it raises is logged: the write
    is saved, and the rest are still called."""
    waiting = getattr(_open, "waiting", None)
    if waiting:
        waiting[-1].append(fn)
    else:
        fn()


def _close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()
