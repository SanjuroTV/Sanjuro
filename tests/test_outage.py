"""Outages (`sanjuro.outage`): an admin's, and a restore's, kept in memory; the server's socket (`channel.serve`), which
`flask` commands reach it through; and what's installed, read again only when it changed."""

import shutil
import tempfile
import time
import zipfile

import pytest
from sqlalchemy import event

from sanjuro import channel, create_app, outage, runs
from sanjuro.backup.export import write_backup
from sanjuro.db import engine, write_transaction
from sanjuro.plugin_host import lifecycle, state
from sanjuro.queues import runner

from .conftest import new_client, signup
from .test_backup import restore

MESSAGE = "Moving the media drive. Back tonight."


@pytest.fixture
def site(make_app):
    app = make_app(JOB_RUNNER="inline")
    signup(app.test_client(), "alice")  # the first account: an admin
    signup(app.test_client(), "bob")
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    return app


def until(check, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError("it never happened")


def test_an_admins_outage_closes_sanjuro_to_everyone_else(site):
    assert site.alice.post("/admin/outage", data={"message": MESSAGE}).status_code == 302
    page = site.bob.get("/")
    assert page.status_code == 503 and '<span class="outage-brand">Sanjuro</span> is resting.' in page.data.decode() and MESSAGE in page.data.decode()
    assert "Admins: sign in" not in page.data.decode()  # bob is signed in
    assert page.headers["Retry-After"]
    api = site.test_client().get("/api/v1/home")
    assert api.status_code == 503 and api.get_json() == {"error": "outage", "message": MESSAGE}
    server = site.test_client().get("/api/v1/server").get_json()
    assert server["outage"]["message"] == MESSAGE and server["outage"]["since"].endswith("Z")
    # Someone not signed in can still reach the sign-in page, and is told admins can.
    anonymous = site.test_client()
    assert anonymous.get("/login").status_code == 200
    assert "Admins: sign in" in anonymous.get("/").data.decode()
    # Admins get everything, with a line saying it's on.
    home = site.alice.get("/")
    assert home.status_code == 200 and "only admins can use Sanjuro" in home.data.decode()
    overview = site.alice.get("/library").data.decode()
    assert "End the outage" in overview and MESSAGE in overview
    # Background work waits.
    with site.app_context():
        assert outage.current().on and not outage.current().restoring

    assert site.alice.post("/admin/outage/end").status_code == 302
    assert site.bob.get("/").status_code == 200
    assert "only admins can use Sanjuro" not in site.alice.get("/").data.decode()
    assert site.test_client().get("/api/v1/server").get_json()["outage"] is None


def test_only_admins_switch_an_outage(site):
    assert site.bob.post("/admin/outage", data={"message": "mine"}).status_code in (302, 403)
    assert site.bob.get("/").status_code == 200


def test_switching_it_on_again_changes_the_message_and_keeps_since_when(site):
    site.alice.post("/admin/outage", data={"message": "first"})
    with site.app_context():
        since = outage.current().admins.since
    site.alice.post("/admin/outage", data={"message": "  second   one "})
    with site.app_context():
        assert outage.current().admins.message == "second one" and outage.current().admins.since == since


def test_queues_wait_during_either_kind(site):
    from sanjuro.db import get_db
    from sanjuro.models import BackupRun
    from sanjuro.queues import registry

    with site.app_context():
        lifecycle.install("example")
        bound = registry.of("example")[0]
        db = get_db()
        state.refresh(db)

        def decided():
            found = runner.decide(db, bound)
            db.rollback()
            return found

        assert decided() not in ("outage", "busy")
        with write_transaction() as w:
            outage.switch_on(w, "")
        assert decided() == "outage"
        run_id = runs.claim("restore", "busy", {"kind": "restore", "steps": []})
        assert decided() == "busy"  # a restore's, while both are on
        with write_transaction() as w:
            runs.end(w.get(BackupRun, run_id), "finished")
            outage.switch_off(w)
        assert decided() not in ("outage", "busy")


def test_an_outage_is_kept_through_a_restore_and_is_in_no_backup(site, make_app, tmp_path):
    other = make_app(JOB_RUNNER="inline")
    signup(other.test_client(), "carol")
    path = tmp_path / "backup.zip"
    with other.app_context():
        write_backup(path, data_dir=other.config["DATA_DIR"])
    with site.app_context(), write_transaction() as db:
        outage.switch_on(db, MESSAGE)
    restore(site, path)
    with site.app_context():
        outage.reload()  # as when the restore's run ends
        assert outage.current().admins.message == MESSAGE
    # And a backup made during one doesn't carry it.
    made = tmp_path / "during.zip"
    with site.app_context():
        write_backup(made, data_dir=site.config["DATA_DIR"])
    with zipfile.ZipFile(made) as zf:
        assert not any(MESSAGE.encode() in zf.read(name) for name in zf.namelist())


def test_a_restores_outage_starts_and_ends_with_its_run(site):
    with site.app_context():
        assert not outage.current().restoring
        run_id = runs.claim("restore", "busy", {"kind": "restore", "steps": []})
        assert outage.current().restoring  # read again after the claim's commit
    assert site.alice.get("/").status_code == 503  # admins too
    with site.app_context(), write_transaction() as db:
        from sanjuro.models import BackupRun

        runs.end(db.get(BackupRun, run_id), "finished")
    assert site.alice.get("/").status_code == 200


def test_requests_read_neither_from_the_database(site):
    site.bob.get("/")  # the first request reads what's kept
    seen = []
    with site.app_context():
        listener = lambda _c, _cur, statement, parameters, *_: seen.append((statement, repr(parameters)))  # noqa: E731
        event.listen(engine(), "before_cursor_execute", listener)
        try:
            assert site.bob.get("/").status_code == 200
        finally:
            event.remove(engine(), "before_cursor_execute", listener)
    assert seen
    assert not [s for s, _ in seen if "backup_runs" in s]
    assert not [p for _, p in seen if "plugins_version" in p or "'outage'" in p]


# The server's socket, and a `flask` command in another process (here: another app on the same database)


@pytest.fixture
def server(site):
    """`site` listening on its socket, as the web server does from its first request. Its path is short."""
    folder = tempfile.mkdtemp(prefix="sj", dir="/tmp")
    site.config["SERVER_SOCKET"] = f"{folder}/s.sock"
    site.testing = False
    try:
        assert site.bob.get("/").status_code == 200
    finally:
        site.testing = True
    assert channel.serving(site)
    yield site
    shutil.rmtree(folder)


@pytest.fixture
def command(server):
    """A `flask` command's app: the same database and data folder, not the server."""
    app = create_app({key: value for key, value in server.config.items() if key.isupper()})
    yield app.test_cli_runner()
    with app.app_context():
        engine().dispose()


def test_flask_outage_reaches_a_running_server(server, command):
    out = command.invoke(args=["outage", "on", MESSAGE]).output
    assert "Outage on since" in out and MESSAGE in out
    until(lambda: server.bob.get("/").status_code == 503)
    assert "No outage" in command.invoke(args=["outage", "off"]).output
    until(lambda: server.bob.get("/").status_code == 200)
    assert "No outage" in command.invoke(args=["outage"]).output


def test_a_plugin_turned_off_by_a_command_is_off_in_the_server(server, command):
    with server.app_context():
        lifecycle.install("example")
    assert server.alice.get("/plugins/example").status_code == 200
    assert "example is off" in command.invoke(args=["plugins", "disable", "example"]).output
    until(lambda: server.alice.get("/plugins/example").status_code == 404)
    with server.app_context():
        assert not state.enabled("example")


def test_the_server_socket_answers_only_its_own_messages(server):
    import json
    import socket as sockets

    started = []
    channel._handlers[(channel.BACKGROUND, "test_only_background")] = lambda: started.append(1)
    try:
        with sockets.socket(sockets.AF_UNIX, sockets.SOCK_STREAM) as sock:
            sock.connect(server.config["SERVER_SOCKET"])
            sock.sendall(json.dumps({"name": "test_only_background", "message": {}, "answer": False}).encode())
        time.sleep(0.2)
        assert started == []
    finally:
        del channel._handlers[(channel.BACKGROUND, "test_only_background")]


def test_without_a_server_a_command_still_works(app):
    out = app.test_cli_runner().invoke(args=["outage", "on"])
    assert out.exit_code == 0 and "Outage on since" in out.output
    with app.app_context():
        assert outage.current().admins is not None


def test_the_outage_pages_picture_follows_the_theme(site):
    site.alice.post("/admin/outage", data={"message": ""})
    anonymous = site.test_client()
    system = anonymous.get("/").data.decode()  # no theme kept: the device's
    assert 'media="(prefers-color-scheme: dark)" srcset="/static/images/outage/resting-night.jpg?v=' in system
    assert 'src="/static/images/outage/resting-day.jpg?v=' in system and "From your admin" not in system
    anonymous.set_cookie("theme", "dark")
    dark = anonymous.get("/").data.decode()
    assert 'src="/static/images/outage/resting-night.jpg?v=' in dark and "prefers-color-scheme" not in dark
    anonymous.set_cookie("theme", "light")
    light = anonymous.get("/").data.decode()
    assert 'src="/static/images/outage/resting-day.jpg?v=' in light and "resting-night" not in light
    for name in ("resting-day.jpg", "resting-night.jpg"):
        assert anonymous.get(f"/static/images/outage/{name}").status_code == 200
