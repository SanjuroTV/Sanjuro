"""Plugins as files: making one (`flask plugins pack`), checking it, what a file may hold, and installing, replacing and
uninstalling one while other processes run the old code. The trials are real processes."""

import json
import os
import stat
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import text

from sanjuro import background, channel
from sanjuro.db import get_db, write_transaction
from sanjuro.models import BackupRun, ScanRun, utcnow
from sanjuro.plugin_host import checks, installer, lifecycle, packages, registry, reload, state, trial
from sanjuro.plugin_host.manifest import api_of

from .conftest import signup

CODE = '''
from flask import Blueprint
from sqlalchemy import Integer
from sqlalchemy.orm import Mapped, mapped_column
from sanjuro.plugin_api import Plugin
from sanjuro.plugin_api.models import Base


class Thing(Base):
    __tablename__ = "parcel_things"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


def pages():
    bp = Blueprint("parcel", __name__)
    bp.add_url_rule("/", endpoint="home", view_func=lambda: "VERSION")
    return bp


PLUGIN = Plugin(name="parcel", label="Parcel", version="VERSION", description="Comes in a file.", package=__name__,
                tables=("parcel_things",), blueprint=pagesMORE)
'''
MIGRATION = '''
import sqlalchemy as sa
from alembic import op
revision, down_revision = "parcel_NUMBER", BEFORE
branch_labels = depends_on = None
def upgrade():
    UPGRADE
def downgrade():
    DOWNGRADE
'''


def checkout(folder, version="1.0.0", more="", second=None):
    """A plugin's checkout, `folder/sanjuro_parcel/`. `second`: what its second migration does."""
    package = folder / "sanjuro_parcel"
    (package / "migrations").mkdir(parents=True, exist_ok=True)
    (folder / "LICENSE").write_text("Do as you like.")
    (package / "__init__.py").write_text(CODE.replace("VERSION", version).replace("MORE", more))
    steps = [("0001", "None", 'op.create_table("parcel_things", sa.Column("id", sa.Integer, primary_key=True))', 'op.drop_table("parcel_things")')]
    if second:
        steps.append(("0002", '"parcel_0001"', second, "pass"))
    for number, before, up, down in steps:
        body = MIGRATION.replace("NUMBER", number).replace("BEFORE", before).replace("UPGRADE", up).replace("DOWNGRADE", down)
        (package / "migrations" / f"parcel_{number}.py").write_text(body)
    return folder


def said(**given):
    keys = [{"key": "tables", "group": "data", "text": "Keeps its own tables"}]
    return {
        "format": 1, "name": "parcel", "label": "Parcel", "description": "", "version": "1.0.0", "api": "1.0", "license": "",
        "license_url": "", "tables": ["parcel_things"], "access": keys, "access_hash": packages.hash_of(["tables"]), **given,
    }  # fmt: skip


def made(folder, out, **given):
    """Its file, without the trial `flask plugins pack` makes first."""
    return packages.write(folder, said(**given), out)


@pytest.fixture
def server(make_app):
    app = make_app()
    signup(app.test_client(), "alice")
    return app


def _tables(app):
    with app.app_context():
        return set(get_db().execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).scalars())


# Making one


def test_pack_makes_the_same_file_each_time_and_says_what_it_uses(cli, tmp_path):
    folder = checkout(tmp_path / "checkout")
    (folder / "sanjuro_parcel" / "__pycache__").mkdir()
    (folder / "sanjuro_parcel" / "__pycache__" / "x.pyc").write_bytes(b"x")
    (folder / "sanjuro_parcel" / ".DS_Store").write_bytes(b"x")
    first = cli.invoke(args=["plugins", "pack", str(folder), "--out", str(tmp_path / "a"), "--tag", "v1.0.0"])
    assert first.exit_code == 0, first.output
    path = tmp_path / "a" / "parcel-1.0.0.zip"
    assert path.read_bytes() == made(folder, tmp_path / "b", description="Comes in a file.").read_bytes()
    with zipfile.ZipFile(path) as z:
        assert set(z.namelist()) == {
            "plugin.json", "sanjuro_parcel/LICENSE", "sanjuro_parcel/__init__.py", "sanjuro_parcel/migrations/parcel_0001.py",
        }  # fmt: skip
        assert json.loads(z.read("plugin.json")) == said(description="Comes in a file.")
    wrong = cli.invoke(args=["plugins", "pack", str(folder), "--out", str(tmp_path / "c"), "--tag", "v2.0.0"])
    assert wrong.exit_code != 0 and "tag v1.0.0" in wrong.output and not (tmp_path / "c").exists()


def test_pack_refuses_a_plugin_that_doesnt_work(cli, tmp_path):
    broken = checkout(tmp_path / "a", second='op.execute("DROP TABLE users")')
    found = cli.invoke(args=["plugins", "pack", str(broken), "--out", str(tmp_path / "out")])
    assert found.exit_code != 0 and "tables couldn’t be made" in found.output
    unread = checkout(tmp_path / "b")
    (unread / "sanjuro_parcel" / "more.py").write_text("import sqlite3")
    found = cli.invoke(args=["plugins", "pack", str(unread), "--out", str(tmp_path / "out")])
    assert found.exit_code != 0 and "more.py: imports sqlite3" in found.output
    assert not (tmp_path / "out").exists()


def test_the_checks(tmp_path):
    folder = checkout(tmp_path) / "sanjuro_parcel"
    files = {
        "a.py": "from sanjuro.models import User",
        "b.py": "from sanjuro_other import thing\nfrom .a import x\nfrom sanjuro.plugin_api.web import saved",
        "c.py": "from flask import render_template",
        "d.py": "def (",
        "program.py": 'import subprocess\nif __name__ == "__main__":\n    pass',
        "templates/parcel/page.html": '<p style="x"><script src="x"></script><img src="https://x.example/a.png">',
        "templates/parcel/fine.html": '<a class="x" href="https://x.example/">more</a>',
        "templates/layout.html": "",
        "static/js/a.js": 'fetch("https://x.example")',
        "static/css/a.css": "p { color: red }",
    }
    for name, body in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(body)
    found = [p.split(";")[0] for p in checks.problems(folder, "sanjuro_parcel", "parcel")]
    assert [p.split(":")[0] for p in found] == [
        "a.py", "a.py", "b.py", "b.py", "c.py", "d.py", "templates/layout.html", *["templates/parcel/page.html"] * 3, "static/js/a.js",
        "static/css/a.css",
    ]  # fmt: skip
    assert "imports sanjuro.models" in found[0] and "imports another plugin, sanjuro_other" in found[2]


@pytest.mark.parametrize(
    ("css", "wrong"),
    [
        (".parcel-a, .library .parcel-a:hover { color: red } @media (min-width: 1px) { .parcel-b { top: 0 } }", 0),
        ("@keyframes parcel-spin { from { top: 0 } 50% { top: 1px } } .parcel-a { fill: url(#x) }", 0),
        ("/* p { } */ .parcel { top: 0 } .parcel-a:is(.x, .y) { top: 0 }", 0),
        (".parcel-a, p { top: 0 }", 1),
        (".parcels { top: 0 }", 1),
        ("@media print { .adm-panel { top: 0 } } .topbar { top: 0 }", 2),
        ("@import 'x.css'; .parcel-a { background: url(/static/x.png) }", 1),
        ("@keyframes spin { from { top: 0 } }", 1),
    ],
)
def test_a_stylesheet_is_about_its_own_classes(css, wrong):
    assert len(checks.style_problems(css, "parcel")) == wrong


@pytest.mark.parametrize(
    ("needs", "fine"),
    [("1.0", True), ("0.9", False), ("2.0", False), ("1.999", False), ("1", False), (1, False), ("1.x", False), ("", False), ("1.0.0", False)],
)
def test_the_plugin_api_a_plugin_needs(needs, fine):
    assert (registry.api_fault(needs) == "") is fine
    assert api_of("1.12") == (1, 12)


# What a file may hold


def _zip(path, files, **manifest):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("plugin.json", json.dumps(said(**manifest)))
        z.writestr("sanjuro_parcel/__init__.py", "")
        for name, body in files:
            z.writestr(name, body)
    return path


def _link():
    entry = zipfile.ZipInfo("sanjuro_parcel/link")
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    return entry


@pytest.mark.parametrize(
    "name",
    [
        "../out.py", "/out.py", "sanjuro_parcel/../../out.py", "sanjuro_parcel\\..\\out.py", "other/x.py", "setup.py", _link(),
        "sanjuro_parcel/__INIT__.py", "sanjuro_parcel/./x.py",
    ],
)  # fmt: skip
def test_a_file_that_would_lead_elsewhere_is_refused(tmp_path, name):
    (tmp_path / "to" / "folder").mkdir(parents=True)
    with pytest.raises(packages.BadPackage):
        packages.unpack(_zip(tmp_path / "p.zip", [(name, "x")]), tmp_path / "to" / "folder")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p.zip", "to"] and [p.name for p in (tmp_path / "to").iterdir()] == ["folder"]


def test_limits_count_whats_written(tmp_path, monkeypatch):
    monkeypatch.setattr(packages, "MAX_BYTES", 5000)
    (tmp_path / "a").mkdir()
    with pytest.raises(packages.BadPackage, match="too large"):
        packages.unpack(_zip(tmp_path / "p.zip", [("sanjuro_parcel/big", b"0" * 6000)]), tmp_path / "a")
    monkeypatch.setattr(packages, "MAX_FILES", 2)
    (tmp_path / "b").mkdir()
    with pytest.raises(packages.BadPackage, match="too many"):
        packages.unpack(_zip(tmp_path / "q.zip", [("sanjuro_parcel/x", b"")]), tmp_path / "b")


@pytest.mark.parametrize(
    "given",
    [
        {"format": 2}, {"name": "../x"}, {"name": "Parcel"}, {"version": "1.0/../.."}, {"version": "latest"}, {"api": "1"}, {"label": None},
        {"tables": "videos"}, {"access": []}, {"access": [{"key": "x"}]}, {"label": "a\nb"},
    ],
)  # fmt: skip
def test_a_plugin_json_that_cant_be_used_is_refused(tmp_path, given):
    with pytest.raises(packages.BadPackage):
        packages.read(_zip(tmp_path / "p.zip", [], **given))


def test_what_isnt_a_plugins_file_is_refused(tmp_path):
    (tmp_path / "a.zip").write_text("hello")
    with zipfile.ZipFile(tmp_path / "b.zip", "w") as z:
        z.writestr("readme.txt", "")
    for name in ("a.zip", "b.zip", "none.zip"):
        with pytest.raises(packages.BadPackage):
            packages.read(tmp_path / name)


# Installing one


def test_install_replace_and_uninstall(server, tmp_path):
    cli, root = server.test_cli_runner(), Path(server.config["PLUGIN_CODE"])
    path = made(checkout(tmp_path / "one"), tmp_path)
    asked = cli.invoke(args=["plugins", "install", str(path)], input="n\n")
    assert "Keeps its own tables" in asked.output and "anything Sanjuro can" in asked.output and not root.exists()
    done = cli.invoke(args=["plugins", "install", str(path), "--yes"])
    assert done.exit_code == 0, done.output
    assert "Restart Sanjuro to load it." in done.output  # there's no gunicorn in the tests
    first = packages.current(root, "parcel")
    assert first.name.startswith("1.0.0-") and "parcel_things" in _tables(server)
    with server.app_context():
        # This process hasn't its code: it's off here, not missing.
        assert state.status("parcel") == state.RELOADING
        assert state.recorded("parcel").state == "enabled" and state.recorded("parcel").tables == ("parcel_things",)
    # A new process has it, and its page is behind the sign-in like any other.
    assert trial.run("look", "parcel", config=server.config)["plugin"]["version"] == "1.0.0"

    # A newer version, whose second migration works, installed while it's turned off: it stays off.
    with server.app_context(), write_transaction() as db:
        db.execute(text("UPDATE plugins SET state = 'disabled' WHERE name = 'parcel'"))
        db.execute(text("INSERT INTO parcel_things (id) VALUES (7)"))
        state.bump(db)
    newer = checkout(tmp_path / "two", "1.1.0", second='op.add_column("parcel_things", sa.Column("size", sa.Integer))')
    done = cli.invoke(args=["plugins", "install", str(made(newer, tmp_path, version="1.1.0")), "--yes"])
    assert done.exit_code == 0 and "Version 1.0.0 is installed." in done.output, done.output
    second = packages.current(root, "parcel")
    assert second.name.startswith("1.1.0-") and first.is_dir()  # the one before is kept
    with server.app_context():
        row = state.recorded("parcel")
        assert (row.version, row.state, row.problem) == ("1.1.0", "disabled", None)
        assert get_db().execute(text("SELECT id, size FROM parcel_things")).all() == [(7, None)]

    done = cli.invoke(args=["plugins", "uninstall", "parcel", "--yes"])
    assert done.exit_code == 0, done.output
    assert not (root / "parcel").exists() and not {"parcel_things", "alembic_version_parcel"} & _tables(server)


def test_a_version_whose_migrations_fail_leaves_the_one_before(server, tmp_path):
    root = Path(server.config["PLUGIN_CODE"])
    with server.app_context():
        installer.install(made(checkout(tmp_path / "one"), tmp_path))
        before = packages.current(root, "parcel")
        bad = made(checkout(tmp_path / "two", "1.1.0", second='op.execute("DROP TABLE users")'), tmp_path, version="1.1.0")
        with pytest.raises(lifecycle.PluginError, match="nothing was changed"):
            installer.install(bad)
        state.refresh()
        row = state.recorded("parcel")
        assert (row.version, row.state, row.problem) == ("1.0.0", "enabled", None)
        assert packages.current(root, "parcel") == before
        assert [p.name for p in (root / "parcel").iterdir() if p.is_dir()] == [before.name]
        assert get_db().scalar(text("SELECT version_num FROM alembic_version_parcel")) == "parcel_0001"
    assert not [p for p in root.iterdir() if p.name.startswith(".new-")]


@pytest.mark.parametrize(
    ("more", "given", "why"),
    [
        ("", {"tables": []}, r"isn’t what its plugin.json says \(tables\)"),
        (', programs=("ffmpeg",)', {}, r"isn’t what its plugin.json says \(access\)"),
        ("", {"version": "9.0.0"}, r"isn’t what its plugin.json says \(version\)"),
        ("", {"api": "1.99"}, "needs plugin API 1.99"),
        ("\n", {}, "couldn’t be started"),
        (', redirects=(("/movies", "parcel.home"),)', {}, "already a page"),
    ],
)
def test_one_that_isnt_right_changes_nothing(server, tmp_path, more, given, why):
    folder = checkout(tmp_path / "one", more=more)
    if more == "\n":
        (folder / "sanjuro_parcel" / "__init__.py").write_text("raise ValueError('no')")
    with server.app_context(), pytest.raises(lifecycle.PluginError, match=why):
        installer.install(made(folder, tmp_path, **given))
    assert "parcel_things" not in _tables(server) and packages.here(server.config["PLUGIN_CODE"]) == {}


def test_not_during_a_restore_or_another_install(server, tmp_path):
    path = made(checkout(tmp_path / "one"), tmp_path)
    with server.app_context():
        with packages.lock(server.config["PLUGIN_CODE"]), pytest.raises(lifecycle.PluginError, match="Another plugin"):
            installer.install(path)
        with write_transaction() as db:
            db.add(BackupRun(kind="restore", state="running", active=1, started_at=utcnow(), heartbeat_at=utcnow()))
        with pytest.raises(lifecycle.PluginError, match="being restored"):
            installer.install(path)


def test_what_a_process_loaded_stays_until_its_replaced(server, tmp_path, monkeypatch):
    """A restore makes a second app in the server's process, with another data folder: the plugins stay the same."""
    before = registry._place
    registry.look_in(server.config["PLUGIN_CODE"], [])
    seen = registry._found()
    home = Path(server.config["PLUGIN_CODE"]) / "parcel" / "1.0.0-000000000000"
    home.mkdir(parents=True)
    packages.use(server.config["PLUGIN_CODE"], "parcel", home)
    registry.look_in(server.config["PLUGIN_CODE"], [])
    assert registry._found() is seen and registry._place == before


def test_a_pointer_that_leads_elsewhere_is_ignored(tmp_path):
    (tmp_path / "parcel").mkdir()
    (tmp_path / "secret").mkdir()
    for pointer in ("../secret", "", "/", "1.0.0", "1.0.0-0123456789ab"):
        (tmp_path / "parcel" / "current").write_text(pointer)
        assert packages.current(tmp_path, "parcel") is None


# Loading it


def test_a_checkout_is_used_before_an_installed_plugin(server, tmp_path):
    folder = checkout(tmp_path / "work", "3.0.0")
    config = {**server.config, "PLUGIN_PATH": [str(folder)]}
    assert trial.run("look", "parcel", config=config)["plugin"]["version"] == "3.0.0"


def test_reloading_waits_for_whats_running(server, monkeypatch):
    monkeypatch.setattr(reload, "POLL_S", 0.02)
    asked = threading.Event()
    monkeypatch.setattr(background, "_stop", asked)
    monkeypatch.setenv("SERVER_SOFTWARE", "gunicorn/23")
    sent = []
    monkeypatch.setattr(os, "kill", lambda pid, number: sent.append(pid))
    server.config["BACKGROUND_APART"] = True
    with server.app_context():
        with write_transaction() as db:
            db.add(ScanRun(state="running", active=1, started_at=utcnow(), heartbeat_at=utcnow()))
        assert channel.here("reload") is True and channel.here("reload", _at=channel.SERVER) is True
        assert not asked.wait(0.3)  # a scan is background work's: it isn't cut off
        assert sent == [os.getppid()]  # the web server has nothing to wait for
        with write_transaction() as db:
            db.execute(text("UPDATE scan_runs SET active = NULL, state = 'finished'"))
        assert asked.wait(5)


def test_a_server_hears_the_message(tmp_path):
    """In a process that has only made the app, as gunicorn's worker: nothing else imports what answers."""
    code = "import sys, sanjuro; from sanjuro import channel; sanjuro.create_app({'SECRET_KEY': 'x', 'DATA_DIR': sys.argv[1]}); print(*channel._handlers)"
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, check=True, cwd=Path(__file__).parents[1]).stdout
    assert "('server', 'reload')" in out and "('background', 'reload')" in out


def test_nothing_reloads_without_gunicorn(server):
    with server.app_context():
        assert channel.here("reload", _at=channel.SERVER) is False and channel.here("reload") is False and reload.reload() is False
