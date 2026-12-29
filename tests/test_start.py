"""What the launcher asks of this version (`sanjuro/start.py`), as real processes."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from sanjuro import migrate, start

ROOT = Path(__file__).resolve().parents[1]


def ask(data, *what):
    env = {k: v for k, v in os.environ.items() if not k.startswith("SANJURO_")}
    env |= {"SANJURO_DATA_DIR": str(data), "SANJURO_SECRET_KEY": "x" * 40, "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-m", "sanjuro.start", *what], env=env, cwd=data, capture_output=True, text=True, timeout=120)


def test_prepare_makes_the_database_and_refuses_a_newer_one(tmp_path):
    done = ask(tmp_path, "prepare")
    assert done.returncode == 0, done.stderr
    with sqlite3.connect(tmp_path / "sanjuro.db") as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (migrate.newest(),)
        db.execute("UPDATE alembic_version SET version_num = '9999'")
    db.close()
    refused = ask(tmp_path, "prepare")
    assert refused.returncode != 0 and "This database is from a newer Sanjuro. Nothing was changed." in refused.stderr
    assert "Traceback" not in refused.stderr
    with sqlite3.connect(tmp_path / "sanjuro.db") as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("9999",)
    db.close()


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
