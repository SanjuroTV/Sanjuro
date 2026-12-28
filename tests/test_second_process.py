"""Background work in a process of its own: the socket between the two (`sanjuro/channel.py`, `background.run`) and
the container's supervisor (`docker/supervise.py`), with real processes."""

import logging
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from sanjuro import activity, background, channel, runs
from sanjuro.backup import jobs
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import edits, featured, scanning
from sanjuro.models import BackupRun, EditRun, FeaturedRun, PluginRun, ScanRun, Video, utcnow
from sanjuro.plugin_host import problems
from sanjuro.queues import runner
from sanjuro.settings import get_setting, set_setting

from .conftest import new_client, signup
from .library_helpers import add_video

ROOT = Path(__file__).resolve().parents[1]
SUPERVISE = ROOT / "docker" / "supervise.py"

# The background process, with one service: it counts its turns, and waits an hour between them unless it's woken.
BACKGROUND = """
import sys
from datetime import timedelta
from sanjuro import activity, background, create_app
from sanjuro.db import write_transaction
from sanjuro.models import ScanRun, utcnow
from sanjuro.plugin_host import problems
from sanjuro.settings import set_setting
data, url, sock = sys.argv[1:]
app = create_app({"SECRET_KEY": "x", "TESTING": True, "DATA_DIR": data, "DATABASE_URL": url, "NIGHTLY": True,
                  "BACKGROUND_APART": True, "BACKGROUND_SOCKET": sock})
turns = []
def step(app):
    turns.append(1)
    with write_transaction() as db:
        set_setting(db, "test_turns", str(len(turns)))
        set_setting(db, "test_playing", str(activity.quiet_for() < 5))
    return 3600
background.serve(app, [background.Service("test", step, start_delay_s=0)])
problems.report("lookups", "failed in the background", ValueError())
with app.app_context(), write_transaction() as db:
    db.add(ScanRun(state="running", active=1, trigger="nightly", counts={}, heartbeat_at=utcnow()))
long = background.Service("long", None, label="Long work")
background._turns["long"] = background.Turn(long, utcnow() - timedelta(hours=1))
background.run(app)
"""


def until(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError("it never happened")


@pytest.fixture
def web(make_app):
    """The web process's side. Its socket is in a short folder: a socket's path can't be long."""
    folder = tempfile.mkdtemp(prefix="sj", dir="/tmp")
    yield make_app(NIGHTLY=True, BACKGROUND_APART=True, BACKGROUND_SOCKET=f"{folder}/b.sock")
    shutil.rmtree(folder)


@pytest.fixture
def other(web):
    """The background process, running."""
    command = [sys.executable, "-c", BACKGROUND, str(web.config["DATA_DIR"]), web.config["DATABASE_URL"], web.config["BACKGROUND_SOCKET"]]
    child = subprocess.Popen(command, cwd=ROOT)
    child.again = lambda: subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    try:
        until(lambda: setting(web, "test_turns") == "1" or child.poll() is not None)
        assert child.poll() is None, "it ended as it started"
        yield child
    finally:
        child.kill()
        child.wait()


def setting(app, key):
    with app.app_context():
        return get_setting(get_db(), key, None)


def test_messages_reach_the_other_process(web, other, monkeypatch):
    assert stat.S_IMODE(os.stat(web.config["BACKGROUND_SOCKET"]).st_mode) == 0o600
    monkeypatch.setattr(activity, "_told", 0.0)
    with web.app_context():
        assert setting(web, "test_playing") == "False"
        activity.touch()
        with write_transaction() as db:
            background.wake("test")  # cuts its hour's wait short, after the commit
            set_setting(db, "test_before", setting(web, "test_turns"))
        until(lambda: setting(web, "test_turns") == "2")
        assert setting(web, "test_before") == "1" and setting(web, "test_playing") == "True"
        assert [s.label for s in background.stuck()] == ["Long work"]
        with write_transaction() as db:
            assert db.scalar(select(ScanRun.state)) == "interrupted"  # left by the one before, as far as it knows
        # What went wrong there is shown here, the later of the two, and forgotten in both.
        assert problems.last("lookups").what == "failed in the background"
        problems.report("lookups", "failed on its status line")
        assert problems.last("lookups").what == "failed on its status line"
        problems.clear("lookups")
        until(lambda: problems.last("lookups") is None)


def test_only_one_background_process_runs(web, other):
    second = other.again()
    assert second.returncode != 0 and "AlreadyRunning" in second.stderr
    with web.app_context():
        assert background.stuck()  # the first still answers


def test_it_stops_when_asked_and_pages_work_without_it(web, other):
    signup(web.test_client(), "alice")
    alice = new_client(web, "alice")
    assert "isn’t running right now" not in alice.get("/admin/plugins").data.decode()
    other.send_signal(signal.SIGTERM)
    assert other.wait(10) == 0
    page = alice.get("/admin/plugins").data.decode()
    assert "Background work isn’t running right now" in page
    with web.app_context():
        background.wake("test")  # dropped
        with pytest.raises(channel.Unavailable):
            background.stuck()


def test_the_web_process_starts_no_services(web, monkeypatch):
    started = []
    monkeypatch.setattr(background, "start_thread", lambda app, name, fn: started.append(name))
    web.test_client().get("/login")
    assert started == []


def test_telling_never_waits_for_a_busy_background(web):
    # It listens and never answers, as one in an endless loop could. Its queue of connections fills up, too.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as deaf, web.app_context():
        deaf.bind(web.config["BACKGROUND_SOCKET"])
        deaf.listen(5)
        began = time.monotonic()
        for _ in range(5):
            channel.tell("played")
        assert time.monotonic() - began < 0.1
        began = time.monotonic()
        with pytest.raises(channel.Unavailable):
            channel.ask("stuck")
        assert time.monotonic() - began < channel.LIMIT_S * 2


def test_playing_is_told_at_most_once_a_second(web, monkeypatch):
    told = []
    monkeypatch.setattr(channel, "tell", lambda name, **_: told.append(name))
    monkeypatch.setattr(activity, "_told", 0.0)
    with web.app_context():
        for _ in range(50):
            activity.touch()
    assert told == ["played"]
    assert activity.quiet_for() < 5  # known here too, for the queue pages


def test_background_work_goes_on_listening_after_an_error(web, monkeypatch):
    monkeypatch.setattr(channel, "RETRY_S", 0.01)
    real, failures = channel._answer, [OSError("too many open files"), ValueError("boom")]

    def answer(app, conn, at):
        if failures:
            raise failures.pop()
        real(app, conn, at)

    monkeypatch.setattr(channel, "_answer", answer)
    background.start_thread(web, "channel", channel.listen(web))
    with web.app_context():
        for _ in range(2):
            with pytest.raises(channel.Unavailable):
                background.stuck()
        assert background.stuck() == []


def test_a_slow_message_does_not_hold_up_the_rest(web, monkeypatch):
    monkeypatch.setattr(channel, "LIMIT_S", 0.5)
    ours, theirs = socket.socketpair()
    with ours, theirs:
        stop = time.monotonic() + 3

        def dribble():
            while time.monotonic() < stop:
                try:
                    ours.send(b" ")
                except OSError:
                    return
                time.sleep(0.05)

        background.start_thread(web, "dribble", dribble)
        began = time.monotonic()
        channel._answer(web, theirs)
        assert time.monotonic() - began < 1.5
        stop = 0


def test_manage_asks_once_when_background_work_does_not_answer(web, monkeypatch):
    signup(web.test_client(), "alice")
    alice = new_client(web, "alice")
    asked = []

    def ask(name, **_):
        asked.append(name)
        raise channel.Unavailable

    monkeypatch.setattr(channel, "ask", ask)
    assert alice.get("/admin/plugins").status_code == 200
    assert asked == ["stuck"]


def test_each_process_ends_only_the_runs_its_last_one_left(web):
    def add(kind):
        with write_transaction() as db:
            db.add(ScanRun(state="running", active=1, trigger="manual", counts={}, heartbeat_at=utcnow()))
            db.add(EditRun(state="running", active=1, summary="", plan={}, total=1, done=0, changed=0, heartbeat_at=utcnow()))
            db.add(BackupRun(kind=kind, state="running", active=1, steps=[], heartbeat_at=utcnow()))

    def states():
        with write_transaction() as db:
            found = [db.scalar(select(m.state).order_by(m.id.desc()).limit(1)) for m in (ScanRun, EditRun, BackupRun)]
            for model in (ScanRun, EditRun, BackupRun):
                db.execute(delete(model))
            return found

    with web.app_context():
        add("export")
        runs.end_left_over()
        assert states() == ["interrupted"] * 3
        add("restore")
        runs.end_left_over()
        assert states() == ["interrupted", "interrupted", "running"]  # the web process is restoring
        # A web worker that starts again leaves what's going on in the other process alone.
        add("export")
        web.testing = False
        web.test_client().get("/login")
        assert states() == ["running"] * 3


def test_scans_edits_and_backups_run_in_the_other_process(web, other):
    content = Path(web.config["DATA_DIR"]) / "media"
    content.mkdir()
    web.config.update(CONTENT_DIR=str(content), LIBRARY_PROBE=lambda path: {})
    with web.app_context():
        with write_transaction() as db:
            ids = [add_video(db, f"{n}.mp4", f"Film {n}").id for n in range(3)]
        edit = edits.start(web, None, ids, edits.Change(columns={"year": 1954}), "/")
        ended(EditRun, edit)
        with write_transaction() as db:
            assert [db.get(Video, i).year for i in ids] == [1954] * 3
        export = jobs.start_export(web, None, source="here", password="open sesame 42")
        assert ended(BackupRun, export).file
        ended(ScanRun, scanning.start(web, None))
        engine().dispose()
    data = Path(web.config["DATA_DIR"])
    assert not [p for p in data.rglob("*") if p.is_file() and b"open sesame 42" in p.read_bytes()]


def ended(model, run_id, state="finished"):
    def look():
        with Session(engine()) as read:
            run = read.get(model, run_id)
            return run if run.active is None else None

    run = until(look)
    assert (run.state, run.error) == (state, None if state == "finished" else run.error)
    return run


def test_a_run_on_its_way_to_a_starting_process_isnt_ended(web):
    with web.app_context():
        run_id = runs.claim("plugin", "", {"items": [], "step": "download"})
        runs.end_left_over()
        with Session(engine()) as read:
            assert read.get(PluginRun, run_id).state == "running"
        with write_transaction() as db:
            run = db.get(PluginRun, run_id)
            run.started_at = run.heartbeat_at = utcnow() - timedelta(minutes=1)
        runs.end_left_over()
        with Session(engine()) as read:
            assert read.get(PluginRun, run_id).state == "interrupted"


def test_a_run_waits_for_background_work_thats_starting_again(web, monkeypatch):
    """As after a plugin is installed. Only while nothing can have been sent: otherwise it could be done twice."""
    asked = []

    def ask(name, /, **message):
        asked.append(name)
        if len(asked) < 3:
            raise channel.NotRunning
        if len(asked) > 3:
            raise channel.Unavailable

    monkeypatch.setattr(channel, "ask", ask)
    with web.app_context():
        runs._ask_patiently(kind="edit")
        assert len(asked) == 3
        with pytest.raises(channel.Unavailable):
            runs._ask_patiently(kind="edit")
        assert len(asked) == 4


def test_a_run_says_so_when_background_work_is_not_there(web, monkeypatch):
    monkeypatch.setattr(runs, "PATIENCE_S", 0.5)
    done = []
    monkeypatch.setitem(runs._WORK, "edit", lambda app, run_id: done.append(run_id))
    with web.app_context():
        with write_transaction() as db:
            ids = [add_video(db, "a.mp4", "A").id]
        run = ended(EditRun, edits.start(web, None, ids, edits.Change(reviewed=True), "/"), "failed")
        assert run.error == runs.NOT_RUNNING
        # Its message comes late: it has been said to have failed, so it isn't done after all.
        web.config["JOB_RUNNER"] = "inline"  # handled here, to the end
        channel.here("run", kind="edit", run_id=run.id, given={})
        assert done == []
        # The slot is free again.
        again = runs.claim("edit", "busy", {"summary": "", "plan": {}, "total": 1, "done": 0, "changed": 0})
        channel.here("run", kind="edit", run_id=again, given={})
        assert done == [again]


def test_a_run_picked_up_late_is_left_running(web, monkeypatch):
    # Background work takes over a second to answer, but has started on it.
    def slow(name, **message):
        assert runs._pick_up(EditRun, message["run_id"])
        raise channel.Unavailable

    monkeypatch.setattr(channel, "ask", slow)
    with web.app_context():
        with write_transaction() as db:
            ids = [add_video(db, "a.mp4", "A").id]
        run_id = edits.start(web, None, ids, edits.Change(reviewed=True), "/")
        with Session(engine()) as read:
            run = read.get(EditRun, run_id)
            assert (run.state, run.active, run.error) == ("running", 1, None)


def test_a_command_that_waits_for_its_run_does_it_itself(web, monkeypatch):
    # `flask library watch-once` in the container: background work is elsewhere, and here isn't even there.
    content = Path(web.config["DATA_DIR"]) / "media"
    content.mkdir()
    web.config.update(CONTENT_DIR=str(content), LIBRARY_PROBE=lambda path: {})
    said = web.test_cli_runner().invoke(args=["library", "watch-once"])
    assert "ran one" in said.output
    with web.app_context():
        assert get_db().scalar(select(ScanRun.state)) == "finished"


def test_a_run_that_could_not_be_started_says_that_instead(web, monkeypatch, caplog):
    # Background work is there and answers, but starting the run fails.
    def broken(**_):
        raise RuntimeError("can't start new thread")

    monkeypatch.setitem(channel._handlers, (channel.BACKGROUND, "run"), broken)
    background.start_thread(web, "channel", channel.listen(web))
    with web.app_context():
        with write_transaction() as db:
            ids = [add_video(db, "a.mp4", "A").id]
        run = ended(EditRun, edits.start(web, None, ids, edits.Change(reviewed=True), "/"), "failed")
    assert run.error == runs.NOT_STARTED
    assert f"edit-{run.id} wasn't started" in caplog.text and "RuntimeError" in caplog.text


def test_a_run_whose_start_fails_does_not_look_busy(make_app, monkeypatch):
    app = make_app(JOB_RUNNER="inline")

    def locked():
        raise OperationalError("SELECT", {}, Exception("database is locked"))

    monkeypatch.setattr(runs, "_refresh_plugins", locked)
    with app.app_context():
        run_id = runs.claim("featured", "busy", {"day": featured.today(), "counts": {}})
        with pytest.raises(OperationalError):
            runs.launch("featured", run_id, day=featured.today())
        with Session(engine()) as read:
            run = read.get(FeaturedRun, run_id)
            assert (run.state, run.active) == ("failed", None)


def test_background_work_keeps_a_log_of_what_it_did(make_app, monkeypatch):
    app = make_app(JOB_RUNNER="inline")
    handler = background.keep_log(app)
    monkeypatch.setattr(background, "LOGGED_TURN_S", 0.0)
    monkeypatch.setattr(runner, "_decided", {})  # an earlier test may have left this queue "off": then nothing changes

    def step(app):
        runs.launch("featured", runs.claim("featured", "busy", {"day": featured.today(), "counts": {}}), day=featured.today())
        runner.turn(app, "example.notes")
        return 3600

    try:
        loop = background._loop(app, background.Service("test-log", step, start_delay_s=0))
        background.start_thread(app, "test-log", loop)
        log = Path(app.config["DATA_DIR"]) / "logs" / "background.log"
        until(lambda: "test-log: a turn took" in log.read_text())
        said = log.read_text()
        assert "featured-1 started" in said and "featured-1 ended in" in said and ": finished" in said
        assert "queue:example.notes: off" in said
    finally:
        app.logger.setLevel(logging.NOTSET)
        app.logger.removeHandler(handler)
        handler.close()


def test_background_work_goes_on_without_its_log(make_app, caplog):
    app = make_app()
    (Path(app.config["DATA_DIR"]) / "logs").write_text("in the way")
    try:
        assert background.keep_log(app) is None
    finally:
        app.logger.setLevel(logging.NOTSET)
    assert "log can't be kept" in caplog.text


def test_a_line_in_the_log_never_fails_a_run(make_app, monkeypatch):
    app = make_app(JOB_RUNNER="inline")
    with app.app_context():
        run_id = runs.claim("featured", "busy", {"day": featured.today(), "counts": {}})
        with write_transaction() as db:
            runs.end(db.get(FeaturedRun, run_id), "failed", "x" * 500 + "\nsecond line")
        assert runs._how_it_ended("featured", run_id) == f"failed ({'x' * 200})"
        assert runs._how_it_ended("featured", run_id + 1) == "its row is gone"

        def locked():
            raise OperationalError("SELECT", {}, Exception("database is locked"))

        monkeypatch.setattr(runs, "engine", locked)
        assert runs._how_it_ended("featured", run_id) == "its row couldn't be read (OperationalError)"


# The supervisor


def supervise(tmp_path, web, background):
    """Run it on two Python programs. Each is given the folder to leave its notes in."""
    python = [sys.executable, "-c"]
    return subprocess.Popen(
        [sys.executable, str(SUPERVISE), *python, web, str(tmp_path), "--", *python, background, str(tmp_path)],
        stderr=subprocess.PIPE, text=True,
    )  # fmt: skip


NOTE = "import os, pathlib, signal, subprocess, sys, time; d = pathlib.Path(sys.argv[1]); "
WAITS = NOTE + "(d / '{0}').open('a').write(f'{{os.getpid()}}\\n'); time.sleep(60)"


def notes(tmp_path, name):
    path = tmp_path / name
    return [int(line) for line in path.read_text().split()] if path.exists() else []


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_background_work_that_dies_is_started_again_without_its_leftovers(tmp_path):
    # It starts a program of its own (as captions does), which would go on without it.
    starts = NOTE + "c = subprocess.Popen(['sleep', '60']); (d / 'child').open('a').write(f'{c.pid}\\n'); " + WAITS.format("bg")[len(NOTE):]
    main = supervise(tmp_path, WAITS.format("web"), starts)
    try:
        first = until(lambda: notes(tmp_path, "bg"))[0]
        child = notes(tmp_path, "child")[0]
        server = until(lambda: notes(tmp_path, "web"))
        os.kill(first, signal.SIGKILL)
        until(lambda: len(notes(tmp_path, "bg")) == 2)
        until(lambda: not alive(child))
        assert notes(tmp_path, "web") == server and alive(server[0])  # the web server wasn't touched
    finally:
        main.send_signal(signal.SIGTERM)
        _out, said = main.communicate(timeout=15)
    assert main.returncode == 0 and "starting it again in 1 s" in said
    assert not any(alive(pid) for pid in server + notes(tmp_path, "bg") + notes(tmp_path, "child"))


def test_it_ends_with_the_web_server(tmp_path):
    web = NOTE + "\nwhile not (d / 'bg').exists(): time.sleep(0.02)\nsys.exit(3)"
    main = supervise(tmp_path, web, WAITS.format("bg"))
    main.communicate(timeout=15)
    assert main.returncode == 3
    assert not alive(notes(tmp_path, "bg")[0])


def test_background_work_that_keeps_dying_is_started_less_and_less_often(tmp_path):
    main = supervise(tmp_path, WAITS.format("web"), NOTE + "(d / 'bg').open('a').write('1\\n'); sys.exit(1)")
    try:
        until(lambda: len(notes(tmp_path, "bg")) == 3)
    finally:
        main.send_signal(signal.SIGTERM)
        _out, said = main.communicate(timeout=15)
    assert [line.split(" in ")[1] for line in said.splitlines() if "again in" in line][:2] == ["1 s", "2 s"]
