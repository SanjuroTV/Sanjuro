"""What the launcher asks of this version (`sanjuro/start.py`), as real processes."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from sanjuro import migrate, start

ROOT = Path(__file__).resolve().parents[1]


def python(data, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("SANJURO_")}
    env |= {"SANJURO_DATA_DIR": str(data), "SANJURO_SECRET_KEY": "x" * 40, "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, *args], env=env, cwd=data, capture_output=True, text=True, timeout=120)


def ask(data, *what):
    return python(data, "-m", "sanjuro.start", *what)


def edit(data, *statements):
    with closing(sqlite3.connect(data / "sanjuro.db")) as db, db:
        for statement in statements:
            db.execute(statement)


def contents(data):
    """Everything in the database, as SQL."""
    with closing(sqlite3.connect(data / "sanjuro.db")) as db:
        return list(db.iterdump())


@pytest.fixture
def newer(tmp_path):
    """A data folder whose database a newer Sanjuro has used: with a permission this one doesn't know, given to a role, and
    another description for one it does. Starting the app would sync these away."""
    done = ask(tmp_path, "prepare")
    assert done.returncode == 0, done.stderr
    edit(
        tmp_path,
        "UPDATE alembic_version SET version_num = '9999'",
        "INSERT INTO permissions (code, description) VALUES ('future.feature', 'Use a feature to come')",
        "INSERT INTO role_permissions (role_id, permission_code) SELECT id, 'future.feature' FROM roles LIMIT 1",
        "UPDATE permissions SET description = 'Said differently' WHERE code = 'video.view'",
    )
    return tmp_path


def refused(done, revision="9999"):
    said = f"doesn't know this database (its revision is {revision}). Nothing was changed. It's most likely from a newer version"
    return done.returncode != 0 and said in done.stderr


def test_prepare_makes_the_database(tmp_path):
    done = ask(tmp_path, "prepare")
    assert done.returncode == 0, done.stderr
    with closing(sqlite3.connect(tmp_path / "sanjuro.db")) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (migrate.newest(),)


def test_a_newer_database_is_refused_and_left_as_it_was(newer):
    before = contents(newer)
    assert any("future.feature" in line and "role_permissions" in line for line in before)
    done = ask(newer, "prepare")
    assert refused(done) and "Traceback" not in done.stderr
    # Nor does anything else that starts the app: background work and any other `flask` command, and the web server (Gunicorn,
    # which only the image has, calls `create_app`).
    assert refused(ask(newer, "background"))
    assert refused(python(newer, "-c", "from sanjuro import create_app; create_app()"))
    assert contents(newer) == before


def test_a_newer_database_this_code_can_t_read_is_refused_the_same_way(newer):
    edit(newer, "ALTER TABLE permissions RENAME COLUMN description TO about")
    before = contents(newer)
    done = ask(newer, "prepare")
    assert refused(done) and "Traceback" not in done.stderr and contents(newer) == before


def test_one_from_before_the_migrations_were_folded_is_refused_too(newer):
    """Its revision isn't one of this code's either, and can't be told from a newer one's: so the message says "most likely"."""
    edit(newer, "UPDATE alembic_version SET version_num = '0062'")
    before = contents(newer)
    assert refused(ask(newer, "prepare"), "0062") and contents(newer) == before


def test_it_says_what_can_be_asked(tmp_path):
    for what in ((), ("nonsense",), ("web", "background")):
        done = ask(tmp_path, *what)
        assert done.returncode == 2 and "prepare|web|background" in done.stderr


def test_the_web_server_has_one_worker_and_as_many_threads_as_asked(monkeypatch):
    monkeypatch.delenv("SANJURO_THREADS", raising=False)
    web = start.commands()["web"]
    assert web[:3] == ["-m", "gunicorn", "sanjuro:create_app()"]
    assert web[web.index("--workers") + 1] == "1" and web[web.index("--threads") + 1] == "8"
    monkeypatch.setenv("SANJURO_THREADS", "3")
    assert "3" == start.commands()["web"][web.index("--threads") + 1]


def test_the_web_server_uses_the_launchers_port(monkeypatch):
    """The launcher's page takes the same port while Sanjuro is away, so they can't differ."""
    monkeypatch.delenv("SANJURO_LAUNCHER_PORT", raising=False)
    web = start.commands()["web"]
    assert web[web.index("--bind") + 1] == "0.0.0.0:8080"
    for given, used in (("80", "80"), ("", "8080")):
        monkeypatch.setenv("SANJURO_LAUNCHER_PORT", given)
        assert start.commands()["web"][web.index("--bind") + 1] == f"0.0.0.0:{used}"
