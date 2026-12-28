"""Plugins that are gone or broken: the server starts, the plugin is off and says why on Library → Plugins, its data
stays until it's uninstalled, and nothing else changes."""

import sys
from dataclasses import replace

import pytest
from flask import Blueprint
from sqlalchemy import text

from sanjuro import migrate
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.plugin_host import lifecycle, registry, state
from sanjuro.plugin_host.manifest import Plugin
from sanjuro.queues import store
from sanjuro.settings import set_setting

from .conftest import code_gone, signup
from .test_plugins import _row, site  # noqa: F401  (a fixture)


@pytest.fixture
def found(monkeypatch):
    """Find the plugins again, with one more package: `found("name", PLUGIN or what loading it raises)`."""

    def add(name, plugin):
        path = f"tests.plugins.{name}"

        class Module(type(sys)):
            @property
            def PLUGIN(self):
                if isinstance(plugin, BaseException):
                    raise plugin
                return plugin

        monkeypatch.setitem(sys.modules, path, Module(path))
        monkeypatch.setattr(registry, "EXTRA", [*registry.EXTRA, path])
        registry.reset()

    yield add
    monkeypatch.undo()
    registry.reset()


def _plugin(name, **given):
    return Plugin(**{"name": name, "label": name.capitalize(), "version": "1", "description": "", "package": "tests.plugins.example", **given})


def _record(app, name, tables="[]"):
    """As if it had been installed while it worked."""
    with app.app_context():
        with write_transaction() as db:
            db.execute(
                text("INSERT INTO plugins (name, version, state, changed_at, label, tables) VALUES (:n, '1', 'enabled', '2026-12-25', :l, :t)"),
                {"n": name, "l": name.capitalize(), "t": tables},
            )
            state.bump(db)


def _tables():
    return set(get_db().execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).scalars())


def test_the_plugins_here_all_work(site):  # noqa: F811
    """A broken plugin doesn't stop the server, so nothing else would say that one of these is."""
    assert registry.faults() == {}


def test_a_plugin_whose_code_is_gone(site):  # noqa: F811
    with site.app_context():
        lifecycle.install("example")
        with write_transaction() as db:
            db.execute(text("INSERT INTO example_notes (video_id, text) VALUES (1, 'kept')"))
            store.ensure(db, "example.notes")
            set_setting(db, "plugin.example.color", "red")
    with code_gone("example"):
        with site.app_context():
            assert migrate.upgrade_installed(engine()) == {}  # the server starts
            migrate.upgrade(engine())
            state.refresh()
            assert state.status("example") == state.MISSING and not state.enabled("example") and state.installed("example")
        for path in ("/", "/library", "/admin/plugins", "/admin/backup", "/admin/plugins?uninstall=example"):
            assert site.alice.get(path, follow_redirects=True).status_code == 200, path
        assert site.alice.get("/plugins/example/").status_code == 404
        row = _row(site.alice.get("/admin/plugins").get_data(as_text=True), "example")
        assert "Off: its code isn’t on this server." in row and 'role="switch"' not in row
        assert 'data-open-dialog="uninstall-example"' in row and "Install…" not in row
        assert "only its own code can back it up" in site.alice.get("/admin/backup").get_data(as_text=True)

        site.alice.post("/admin/plugins/example/uninstall", data={"confirm": "1"})
        with site.app_context():
            assert not {"example_notes", "alembic_version_example"} & _tables() and "videos" in _tables()
            db = get_db()
            assert db.scalar(text("SELECT count(*) FROM queue_status WHERE queue LIKE 'example.%'")) == 0
            assert db.scalar(text("SELECT count(*) FROM settings WHERE key LIKE 'plugin.example.%'")) == 0
            assert not state.installed("example")


def test_its_code_comes_back(site):  # noqa: F811
    with site.app_context():
        lifecycle.install("example")
        with write_transaction() as db:
            db.execute(text("INSERT INTO example_notes (video_id, text) VALUES (1, 'kept')"))
        with code_gone("example"):
            assert state.status("example") == state.MISSING
        assert state.enabled("example")
        assert get_db().scalar(text("SELECT text FROM example_notes")) == "kept"


def test_without_its_code_or_a_record_of_its_tables_it_stays(site):  # noqa: F811
    _record(site, "unknown", tables=None)
    page = site.alice.post("/admin/plugins/unknown/uninstall", data={"confirm": "1"}, follow_redirects=True)
    assert "can’t be uninstalled without its code" in page.get_data(as_text=True)
    with site.app_context():
        assert state.installed("unknown")


def test_uninstalling_never_drops_a_core_table(site):  # noqa: F811
    _record(site, "greedy", tables='["videos", "greedy_things"]')
    site.alice.post("/admin/plugins/greedy/uninstall", data={"confirm": "1"})
    with site.app_context():
        assert not state.installed("greedy") and "videos" in _tables()


@pytest.mark.parametrize(
    ("plugin", "status", "why"),
    [
        (ImportError("no module named gone"), state.FAILED, "ImportError: no module named gone"),
        (SystemExit(3), state.FAILED, "SystemExit: 3"),
        ("not a plugin", state.FAILED, "isn’t a plugin named broken"),
        (_plugin("another"), state.FAILED, "isn’t a plugin named broken"),
        (_plugin("broken", api="99.0"), state.INCOMPATIBLE, "needs plugin API 99.0, and this server has 1.3"),
        (_plugin("broken", tables=("videos",)), state.FAILED, "Its table videos is already Sanjuro’s"),
        (_plugin("broken", tables=("example_notes",)), state.FAILED, "Its table example_notes is already example’s"),
        (_plugin("broken", scripts=("js/none.js",)), state.FAILED, "isn't a .js file"),
        (_plugin("broken", redirects=(("/admin/users", "broken.page"),)), state.FAILED, "that address is already a page"),
    ],
)
def test_a_plugin_that_cant_be_used(make_app, found, plugin, status, why):
    found("broken", plugin)
    app = make_app()
    alice = app.test_client()
    signup(alice, "alice")
    _record(app, "broken")
    assert "broken" not in registry.available() and "example" in registry.available()
    page = alice.get("/admin/plugins").get_data(as_text=True)
    row = _row(page, "broken").replace("&#39;", "'")
    assert why.removeprefix("Its ") in row and "Off: " in row and 'role="switch"' not in row
    with app.app_context():
        assert state.status("broken") == status
        with pytest.raises(lifecycle.PluginError):
            lifecycle.enable("broken")
        lifecycle.uninstall("broken")
        assert not state.installed("broken")


def test_a_plugin_whose_pages_clash_is_off_and_the_core_keeps_its_own(make_app, found):
    pages = Blueprint("admin", __name__)
    pages.add_url_rule("/", endpoint="home", view_func=lambda: "mine")
    found("broken", _plugin("broken", blueprint=lambda: pages))
    app = make_app()
    alice = app.test_client()
    signup(alice, "alice")
    assert "broken" in registry.faults()
    assert alice.get("/admin/plugins").status_code == 200
    assert alice.get("/plugins/broken/").status_code == 404


def test_migrations_that_fail_turn_only_that_plugin_off(site, monkeypatch):  # noqa: F811
    with site.app_context():
        lifecycle.install("example")
        lifecycle.install("sample")
        run = migrate.upgrade_branch

        def broken(engine, name):
            if name == "example":
                raise ValueError("no such column")
            run(engine, name)

        with monkeypatch.context() as patch:
            patch.setattr(migrate, "upgrade_branch", broken)
            answer = site.test_cli_runner().invoke(args=["db", "upgrade"])
        assert answer.exit_code == 0 and "example plugin's migrations failed" in answer.output
        state.stale()
        state.refresh_if_stale()
    row = _row(site.alice.get("/admin/plugins").get_data(as_text=True), "example")
    with site.app_context():
        assert state.status("example") == state.FAILED and state.enabled("sample")
        assert "Off: its tables couldn’t be updated" in row and 'role="switch"' not in row
        with pytest.raises(lifecycle.PluginError, match="can’t be turned on"):
            lifecycle.enable("example")
        assert migrate.upgrade_installed(engine()) == {}  # the next start, with it fixed
        state.stale()
        state.refresh_if_stale()
        assert state.enabled("example")


def test_an_install_whose_migrations_fail_changes_nothing(site, monkeypatch):  # noqa: F811
    def broken(engine, name):
        raise ValueError("no such column")

    monkeypatch.setattr(migrate, "upgrade_branch", broken)
    page = site.alice.post("/admin/plugins/example", data={"action": "install"}, follow_redirects=True).get_data(as_text=True)
    assert "Example couldn’t be installed" in page
    with site.app_context():
        assert not state.installed("example")


def test_each_plugin_keeps_its_own_place(site):  # noqa: F811
    """A plugin's migrations read and write its own version table, never the core's."""
    from sanjuro.plugin_host import access

    with site.app_context():
        lifecycle.install("example")
        rows = {t: get_db().execute(text(f"SELECT version_num FROM {t}")).scalars().all() for t in _tables() if t.startswith("alembic_version")}
        assert rows["alembic_version"] == [migrate.newest()] and rows["alembic_version_example"] == ["example_0001"]
        policy = access.Policy.for_migrations(registry.available()["example"])
        assert policy.own("alembic_version_example") and not policy.own("alembic_version") and not policy.own("alembic_version_sample")


def test_a_plugins_queues_go_by_range(site):  # noqa: F811
    with site.app_context():
        conn = get_db().connection()
        for table in ("queue_jobs", "queue_walks", "queue_status"):
            steps = [row[3] for row in conn.exec_driver_sql(f"EXPLAIN QUERY PLAN DELETE FROM {table} WHERE queue >= 'example.' AND queue < 'example/'")]
            assert steps and all(s.startswith("SEARCH") for s in steps), steps


def test_a_new_version_can_name_other_tables(site):  # noqa: F811
    """What's recorded follows the code at each start."""
    with site.app_context():
        lifecycle.install("example")
        plugin = registry.available()["example"]
        registry.available()["example"] = replace(plugin, label="Notes", dropped=("example_old",))
        try:
            migrate.upgrade_installed(engine())
            state.stale()
            state.refresh_if_stale()
            assert state.recorded("example").tables == ("example_notes", "example_old")
            assert state.recorded("example").label == "Notes"
        finally:
            registry.available()["example"] = plugin
