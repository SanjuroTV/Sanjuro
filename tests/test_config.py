import stat

import pytest
from flask import request

from sanjuro.config import SECRET_KEY_FILE, resolve_secret_key
from sanjuro.db import make_engine

from .conftest import signup


def test_explicit_key_wins(tmp_path):
    config = {"SECRET_KEY": "from-env", "DEV": True, "DATA_DIR": tmp_path}
    assert resolve_secret_key(config) == "from-env"
    assert not (tmp_path / SECRET_KEY_FILE).exists()


def test_dev_mode_creates_a_private_key_file_and_reuses_it(tmp_path):
    config = {"SECRET_KEY": None, "DEV": True, "DATA_DIR": tmp_path / "data"}
    key = resolve_secret_key(config)
    path = tmp_path / "data" / SECRET_KEY_FILE
    assert len(key) >= 40
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert resolve_secret_key(config) == key


def test_key_file_is_ignored_outside_dev_mode(tmp_path):
    (tmp_path / SECRET_KEY_FILE).write_text("on-disk\n")
    with pytest.raises(RuntimeError, match="SANJURO_SECRET_KEY"):
        resolve_secret_key({"SECRET_KEY": None, "DEV": False, "DATA_DIR": tmp_path})


def test_empty_key_file_is_an_error(tmp_path):
    (tmp_path / SECRET_KEY_FILE).write_text("")
    with pytest.raises(RuntimeError, match="empty"):
        resolve_secret_key({"SECRET_KEY": None, "DEV": True, "DATA_DIR": tmp_path})


@pytest.mark.parametrize(("proxies", "seen"), [(0, "127.0.0.1"), (1, "203.0.113.9")])
def test_forwarded_address_is_trusted_only_behind_a_proxy(make_app, proxies, seen):
    app = make_app(PROXY_COUNT=proxies)
    app.add_url_rule("/_test/addr", "test_addr", lambda: request.remote_addr)
    signup(app.test_client(), "alice")
    response = app.test_client().get(
        "/_test/addr", headers={"X-Forwarded-For": "203.0.113.9"}, environ_base={"REMOTE_ADDR": "127.0.0.1"}
    )
    assert response.text == seen


def test_raw_sql_compares_datetimes_as_the_orm_stores_them(app):
    """`text()` queries get datetimes in SQLAlchemy's own format, so they find what the ORM stored, even when
    the microseconds are zero (the deprecated default adapter wrote "…:14" there, which matched nothing)."""
    from datetime import datetime

    from sqlalchemy import text

    from sanjuro.db import write_transaction
    from sanjuro.models import ScanRun

    moment = datetime(2026, 11, 27, 0, 13, 14)
    with app.app_context(), write_transaction() as db:
        db.add(ScanRun(started_at=moment, state="finished", counts={}, errors=""))
        db.flush()
        assert db.execute(text("SELECT :when"), {"when": moment}).scalar() == "2026-11-27 00:13:14.000000"
        assert db.execute(text("SELECT count(*) FROM scan_runs WHERE started_at = :when"), {"when": moment}).scalar() == 1


@pytest.mark.parametrize(("given", "synchronous"), [(None, 2), ("", 2), ("0", 2), ("1", 1)])
def test_only_slow_storage_saves_less_often(tmp_path, monkeypatch, given, synchronous):
    """SQLite's own setting, FULL (2), everywhere but where `SANJURO_SLOW_STORAGE` asks for NORMAL (1)."""
    monkeypatch.delenv("SANJURO_SLOW_STORAGE", raising=False)
    if given is not None:
        monkeypatch.setenv("SANJURO_SLOW_STORAGE", given)
    engine = make_engine(f"sqlite:///{tmp_path / 'one.db'}")
    with engine.connect() as db:
        assert db.exec_driver_sql("PRAGMA synchronous").scalar() == synchronous
        assert db.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
    engine.dispose()
