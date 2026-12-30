"""Sanjuro's part in being updated (`sanjuro/updating.py`). The launcher's has tests of its own, in its repository."""

import json
import shutil
import socket
import tempfile
import threading
from pathlib import Path

import pytest
from sqlalchemy import event

from sanjuro import outage, outside, runs, start, updating
from sanjuro.db import engine, write_transaction
from sanjuro.models import BackupRun, PluginRun, utcnow
from sanjuro.plugin_host import lifecycle, packages

from .conftest import signup

SHA = "a" * 64
RELEASE = {"version": "0.3.0", "file": {"name": "sanjuro-0.3.0.zip", "size": 1, "sha256": SHA}, "notes": "- Something **new**"}


@pytest.fixture
def app(make_app):
    app = make_app(JOB_RUNNER="inline")
    (Path(app.config["DATA_DIR"]) / "app").mkdir()
    return app


@pytest.fixture
def released(app, monkeypatch):
    """This is 0.2.0, installed by the launcher, and 0.3.0 is out."""
    monkeypatch.setenv("SANJURO_INSTALLED", "0.2.0")
    answers = {"status": 200, "body": json.dumps(RELEASE).encode()}
    monkeypatch.setattr(outside, "get", lambda _url, _timeout: (answers["status"], {}, answers["body"]))
    return answers


def folder(app):
    return Path(app.config["DATA_DIR"]) / "app"


def being_tried(app, outage_too=None):
    """As at the start of a new version, which the launcher has yet to confirm."""
    (folder(app) / "unconfirmed").touch()
    with app.app_context():
        if outage_too:
            with write_transaction() as db:
                outage.switch_on(db, outage_too)
        outage.reload()


def busy(app, model, **more):
    with app.app_context(), write_transaction() as db:
        db.add(model(state="running", active=1, started_at=utcnow(), heartbeat_at=utcnow(), **more))


@pytest.mark.parametrize("path", ["/", "/login", "/setup"])
def test_up_answers_whatever_the_server_is_doing(app, path):
    client = app.test_client()
    assert client.get("/up").status_code == 200  # still to be set up
    signup(client, "alice")
    being_tried(app, "Back tonight.")
    answer = app.test_client().get("/up")
    assert answer.status_code == 200 and answer.data == b"up\n" and answer.headers["Cache-Control"] == "no-store"
    assert client.get(path).status_code == 503


def test_nobody_gets_in_while_a_version_is_tried(app):
    admin = app.test_client()
    signup(admin, "alice")
    being_tried(app)
    page = admin.get("/")
    assert page.status_code == 503 and "making sure that everything works" in page.text and 'http-equiv="refresh"' in page.text
    assert page.headers["X-Sanjuro-Launcher"] == "confirming" and page.headers["Retry-After"] == "5"
    assert admin.post("/login", data={}).status_code == 503 and admin.get("/static/css/auth.css").status_code == 200
    api = admin.get("/api/v1/home")
    assert api.status_code == 503 and api.get_json() == {"error": "updating", "message": "Sanjuro is being updated. Try again shortly."}
    with app.app_context():
        assert outage.current().on

    # It ends by the launcher deleting its file, without a word.
    (folder(app) / "unconfirmed").unlink()
    assert admin.get("/").status_code == 200
    with app.app_context():
        assert not outage.current().on


def test_getting_ready_lets_nothing_more_start(app):
    with app.app_context():
        assert updating.get_ready() and updating.stopping()
        for kind, values in (("export", {"kind": "backup", "steps": []}), ("scan", {"counts": {}})):
            with pytest.raises(runs.Busy, match="being updated"):
                runs.claim(kind, "Busy.", values)
        with pytest.raises(lifecycle.PluginError, match="being updated"):
            lifecycle.install("example")
        with pytest.raises(lifecycle.PluginError, match="being updated"):
            lifecycle.uninstall("example")
        # The launcher takes it back by deleting the file.
        (folder(app) / "stopping").unlink()
        assert runs.claim("scan", "Busy.", {"counts": {}})


@pytest.mark.parametrize(("model", "more"), [(BackupRun, {"kind": "backup", "steps": []}), (BackupRun, {"kind": "restore", "steps": []}), (PluginRun, {"items": []})])
def test_not_ready_while_something_mustn_t_be_cut_off(app, model, more):
    busy(app, model, **more)
    with app.app_context():
        assert not updating.get_ready() and not updating.stopping()


def test_not_ready_while_a_command_installs_a_plugin(app):
    with app.app_context(), packages.lock(app.config["PLUGIN_CODE"]):
        assert not updating.get_ready() and not updating.stopping()


@pytest.mark.parametrize("change", [lifecycle.install, lifecycle.uninstall])
def test_not_ready_while_a_plugin_s_tables_change(app, monkeypatch, change):
    """As `flask plugins install` does it: there's no run to see."""
    with app.app_context():
        if change is lifecycle.uninstall:
            lifecycle.install("example")
        found, real = [], lifecycle.state.refresh
        monkeypatch.setattr(lifecycle.state, "refresh", lambda *args, **more: (found.append(updating.get_ready()), real(*args, **more))[1])
        change("example")
        assert found and not any(found) and not updating.stopping()
        monkeypatch.undo()
        assert updating.get_ready()


def test_getting_ready_scans_no_table(app):
    asked = []
    with app.app_context():
        event.listen(engine(), "before_cursor_execute", lambda _conn, _cursor, sql, args, *_: asked.append((sql, args)))
        updating.get_ready()
        with engine().connect() as conn:
            plans = [str(conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql, args).all()) for sql, args in list(asked) if sql.startswith("SELECT")]
    assert plans and not [plan for plan in plans if "SCAN" in plan]


def test_the_launcher_asks_for_it_by_a_command(app):
    assert start.commands()["ready"][-2:] == ["update", "ready"]
    run = app.test_cli_runner()
    assert run.invoke(args=["update", "ready"]).exit_code == 0 and (folder(app) / "stopping").exists()
    (folder(app) / "stopping").unlink()
    busy(app, BackupRun, kind="backup", steps=[])
    assert run.invoke(args=["update", "ready"]).exit_code == updating.BUSY


# --- The commands -----------------------------------------------------------------------------------------------


def test_a_build_of_ones_own_isn_t_updated(app, monkeypatch):
    monkeypatch.delenv("SANJURO_INSTALLED", raising=False)
    for command in ("check", "install"):
        done = app.test_cli_runner().invoke(args=["update", command])
        assert done.exit_code == 1 and "deploying again" in done.output


def test_check(app, released):
    run = app.test_cli_runner()
    done = run.invoke(args=["update", "check"])
    assert done.exit_code == 0 and "Sanjuro 0.3.0 is available (this is 0.2.0)." in done.output and "Something **new**" in done.output
    with app.app_context():
        assert updating.newest() == RELEASE and updating.offered() == RELEASE
    released["body"] = json.dumps({**RELEASE, "version": "0.2.0"}).encode()
    assert "0.2.0 is the newest release" in run.invoke(args=["update", "check"]).output
    released["body"] = json.dumps({**RELEASE, "version": "0.1.9"}).encode()
    assert "withdrawn" in run.invoke(args=["update", "check"]).output
    with app.app_context():
        assert updating.offered() is None


@pytest.mark.parametrize("answer", [{"status": 404}, {"body": b"<html>"}, {"body": b"[]"}, {"body": b'{"version": "../1"}'}, {"body": b'{"version": "0.4.0"}'}])
def test_an_answer_that_isn_t_a_release(app, released, answer):
    released.update(answer)
    done = app.test_cli_runner().invoke(args=["update", "check"])
    assert done.exit_code == 1 and "couldn’t be read" in done.output and not (folder(app) / "release.json").exists()


def test_without_internet(app, released, monkeypatch):
    monkeypatch.setattr(outside, "get", lambda *_: (_ for _ in ()).throw(OSError("no route")))
    assert "couldn’t be reached" in app.test_cli_runner().invoke(args=["update", "check"]).output


@pytest.fixture
def launcher(app, released):
    """Answers on its socket as the launcher does, then tells `update` how it went."""
    short = Path(tempfile.mkdtemp(prefix="sj-", dir="/tmp"))
    app.config["DATA_DIR"] = short
    (short / "app").mkdir()
    heard, tells = [], {"answer": {"started": True}, "update": {"state": "done"}}
    listening = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listening.bind(str(short / "app" / "launcher.sock"))
    listening.listen()

    def serve():
        while True:
            try:
                asker, _ = listening.accept()
            except OSError:
                return
            with asker:
                line = asker.makefile("rb").readline()
                if not line:  # only looking whether it's there
                    continue
                heard.append(json.loads(line))
                update = {"version": "0.3.0", "step": "", "detail": "", "why": "", "at": 0, **tells["update"]}
                (short / "app" / "state.json").write_text(json.dumps({"current": "0.2.0", "update": update}))
                asker.sendall(json.dumps(tells["answer"]).encode() + b"\n")
            if tells.get("dies"):
                listening.close()
                (short / "app" / "launcher.sock").unlink()
                return

    threading.Thread(target=serve, daemon=True).start()
    tells["heard"] = heard
    yield tells
    listening.close()
    shutil.rmtree(short)


def test_install(app, launcher):
    run = app.test_cli_runner()
    done = run.invoke(args=["update", "install"])
    assert done.exit_code == 0 and "Sanjuro is updated to 0.3.0." in done.output
    assert launcher["heard"] == [{"install": "0.3.0", "sha256": SHA}]
    launcher["update"] = {"state": "failed", "why": "start"}
    done = run.invoke(args=["update", "install"])
    assert done.exit_code == 1 and "went back to the version it had" in done.output
    launcher["update"] = {"state": "failed", "why": "busy"}
    assert "Nothing was changed." in run.invoke(args=["update", "install"]).output
    launcher["answer"] = {"refused": "running"}
    assert "already under way" in run.invoke(args=["update", "install"]).output


def test_install_ends_when_nothing_more_is_heard(app, launcher, monkeypatch):
    launcher["update"] = {"state": "running", "step": "trying"}
    monkeypatch.setattr(updating, "SILENT_S", 1)
    done = app.test_cli_runner().invoke(args=["update", "install"])
    assert done.exit_code == 1 and "Trying the new version…" in done.output and "may still be running" in done.output
    monkeypatch.setattr(updating, "GONE_S", 0.5)
    monkeypatch.setattr(updating, "SILENT_S", 60)
    launcher["dies"] = True
    done = app.test_cli_runner().invoke(args=["update", "install"])
    assert done.exit_code == 1 and "the launcher is gone" in done.output


def test_install_when_there_s_no_launcher(app, released):
    done = app.test_cli_runner().invoke(args=["update", "install"])
    assert done.exit_code == 1 and "its launcher doesn’t answer" in done.output


def test_every_problem_the_launcher_can_tell_of_has_its_words():
    """Its `problems.py` has the same list, and a test for it. A new one goes here first."""
    assert {*updating.NOTHING_CHANGED, *updating.WENT_BACK} >= {
        "internet", "download", "room", "folder", "launcher", "release", "outdated", "trial", "busy", "interrupted", "copy", "migrate", "start",
    }  # fmt: skip
