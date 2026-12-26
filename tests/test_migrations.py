"""The migrations: they make the tables the models describe, go down and up again, and move a queue's jobs along."""

import pytest
from sqlalchemy import inspect, text

from sanjuro import migrate
from sanjuro.db import make_engine
from sanjuro.models import Base
from sanjuro.plugin_api.queue import reband
from sanjuro.plugin_host import registry


@pytest.fixture
def engine(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'sanjuro.db'}")
    yield engine
    engine.dispose()


def _names(engine):
    with engine.connect() as conn:
        return {name for (name,) in conn.execute(text("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))}


def test_the_migrations_make_what_the_models_describe(engine):
    """Every table of the core and the plugins, with the models' columns, primary keys, indexes and foreign keys."""
    migrate.upgrade(engine)
    for name in registry.available():
        migrate.upgrade_branch(engine, name)
    found = inspect(engine)
    tables = set(found.get_table_names())
    for table in Base.metadata.sorted_tables:
        assert table.name in tables, table.name
        assert {c["name"] for c in found.get_columns(table.name)} == {c.name for c in table.columns}, table.name
        nullable = {c["name"]: c["nullable"] for c in found.get_columns(table.name) if not c["primary_key"]}
        assert nullable == {c.name: c.nullable for c in table.columns if not c.primary_key}, table.name
        assert found.get_pk_constraint(table.name)["constrained_columns"] == [c.name for c in table.primary_key], table.name
        with engine.connect() as conn:  # SQLAlchemy's own reading misses ON DELETE on a column's inline REFERENCES
            keys = {(k["from"], k["table"], k["on_delete"]) for k in conn.execute(text(f"PRAGMA foreign_key_list({table.name})")).mappings()}
        assert keys == {(k.parent.name, k.column.table.name, k.ondelete or "NO ACTION") for k in table.foreign_keys}, table.name
        indexes = {i["name"] for i in found.get_indexes(table.name)}
        assert {i.name for i in table.indexes} <= indexes, table.name


def test_a_new_server_starts_with_lookups_and_ratings(engine):
    migrate.upgrade(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT name, state FROM plugins ORDER BY name")).all() == [("lookups", "enabled"), ("ratings", "enabled")]
        assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    assert not {"lookup_providers", "video_ratings"} & _names(engine)  # theirs to make
    migrate.upgrade_installed(engine)
    assert {"lookup_providers", "video_ratings"} <= _names(engine)


def test_the_migrations_go_down_and_up(engine):
    migrate.upgrade(engine)
    migrate.upgrade_installed(engine)
    before = _names(engine)
    for name in ("lookups", "ratings"):
        migrate.downgrade_branch(engine, name)
    migrate.downgrade(engine, "base")
    assert _names(engine) == {"alembic_version"}  # and none of a plugin's own
    migrate.upgrade(engine)
    migrate.upgrade_installed(engine)
    assert _names(engine) == before


def test_reband_moves_waiting_jobs_to_their_reasons_bands(engine):
    migrate.upgrade(engine)
    band = 1e10
    rows = (
        (1, "queued", 4 * band + 7, "library"), (2, "held", 5 * band + 8, "other"), (3, "queued", 3 * band + 9, "watched"),
        (4, "queued", 2.0, "moved"), (5, "finished", 4 * band + 1, "library"),
    )  # fmt: skip
    with engine.begin() as conn:
        for sid, state, rank, reason in rows:
            conn.execute(
                text("INSERT INTO queue_jobs (queue, subject_kind, subject_id, state, rank, reason, queued_at)"
                     " VALUES ('lookups.lookups', 'video', :i, :s, :r, :reason, '2026-01-01')"),
                {"i": sid, "s": state, "r": rank, "reason": reason},
            )  # fmt: skip

    def ranks():
        with engine.connect() as conn:
            return dict(conn.execute(text("SELECT subject_id, rank FROM queue_jobs")).all())

    with engine.begin() as conn:
        reband(conn, "lookups", "lookups", ("series", "new", "watched", "fill", "library", "other"))
    assert ranks() == {1: 5 * band + 7, 2: 6 * band + 8, 3: 3 * band + 9, 4: 2.0, 5: 4 * band + 1}
    with engine.begin() as conn:
        reband(conn, "lookups", "lookups", ("series", "new", "watched", "library", "other"))
    assert ranks() == {sid: rank for sid, _s, rank, _r in rows}
